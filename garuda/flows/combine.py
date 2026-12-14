"""Combine parallel editing workers' work into one result, with no model (#1136).

The Git layer of a ``delegate`` step with ``mode: edit``: a lead splits a task,
each worker edits its own detached copy of the workspace, and Garuda combines
the copies. Nothing here starts a session or reads configuration; the step
calls these functions in this order:

1. :func:`capture_base` snapshots the destination once (tracked edits,
   deletions and untracked non-ignored files; no ref, index or checkout
   changes) into a detached repository Garuda owns, and records the
   destination's index and ``HEAD`` with it.
2. :func:`worker_repository` gives each worker its own detached repository of
   that base (:func:`garuda.workspace.snapshot_proto.clone_detached`: one pack,
   no second capture).
3. :func:`capture_worker` turns a worker's repository into a
   :class:`WorkerResult`: its captured tree, a binary patch against the base and
   its changed paths. The worker's objects go into the base repository, so the
   worker's own repository may be deleted afterwards.
4. :func:`check_scope` refuses a result that changed a path outside its task's
   ``paths``, ``.gitignore``, ``.gitattributes``, ``.gitmodules`` or a symlink.
5. :func:`prove_combination` checks that no two tasks' scopes overlap, checks
   every scope, then chains
   :func:`~garuda.workspace.worktrees.rebase_snapshot_patch` in task order,
   which proves the patches disjoint and builds the final tree, and makes one
   patch from the base to it. It writes nothing outside the base repository.
6. :func:`apply_combination` makes exactly one
   :func:`~garuda.workspace.worktrees.apply_snapshot_patch`: it refuses unless
   the destination's tree, manifest, index and ``HEAD`` still equal the base,
   then writes the working tree only (no commit, branch, ref or index change).

:func:`verify_base` (before each capture and, with ``git fsck``, before the
proof) refuses a base repository a session changed; :func:`restore_worker`
rebuilds a stored result for a resume. :func:`combine` is steps 5 and 6. All or nothing: every refusal is raised before
the single apply writes anything, and a :class:`CombineRefused` always means
nothing was applied. Every refusal is a :class:`CombineRefused` with a short
``code`` and a one-line message; a worker may do anything in its own
repository, and nothing it does there raises anything else. The real
``git apply`` is not atomic (a read-only file or a full disk stops it after
some files are written), so a failure of the apply that is not one of the
checks made before it is followed by a new capture of the destination: when it
still equals the base, the failure is a :class:`CombineRefused`; otherwise, or
when that cannot be told, :class:`CombinePartial` is raised, which is NOT a
``CombineRefused``: the caller must treat the work as possibly applied.

Task scopes (:func:`read_paths`, :func:`check_task_scopes`) compare paths
case-folded and NFC-normalized, ancestors included, as the rebase proof does
(``worktrees._path_key``): ``Src/a`` and ``src/A/b`` overlap.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from garuda.flows import delegate
from garuda.workspace import snapshot_proto as snap
from garuda.workspace.snapshot_proto import SnapshotRefused, git
from garuda.workspace.worktrees import (
    RebaseRefused,
    WorktreeError,
    _path_key,
    _tree_entries,
    apply_snapshot_patch,
    rebase_snapshot_patch,
    snapshot_patch_paths,
)

#: At most this many path prefixes per task.
MAX_TASK_PATHS = 16
#: The longest path prefix, in characters.
PATH_MAX = 256
#: Changed files a worker may never touch (matched on the last path component).
METADATA_NAMES = frozenset({".gitignore", ".gitattributes", ".gitmodules"})
#: Tree entry modes a worker may never change: a symlink and a gitlink.
LINK_MODES = frozenset({"120000", "160000"})

PATHS_INVALID = "combine.paths_invalid"
SCOPES_OVERLAP = "combine.scopes_overlap"
BASE_UNSUPPORTED = "combine.base_unsupported"
BASE_CHANGED = "combine.base_changed"
BASE_TAMPERED = "combine.base_tampered"
WORKER_SETUP_FAILED = "combine.worker_setup_failed"
WORKER_UNREADABLE = "combine.worker_unreadable"
FOREIGN_RESULT = "combine.foreign_result"
METADATA_PATH = "combine.metadata_path"
LINK_ENTRY = "combine.link_entry"
OUT_OF_SCOPE = "combine.out_of_scope"
CONFLICT = "combine.conflict"
STALE_BASE = "combine.stale_base"
DESTINATION_UNREADABLE = "combine.destination_unreadable"
APPLY_FAILED = "combine.apply_failed"
#: A worker's copy, frozen after its session closed, changed after Garuda captured it
#: (``approvals.confined_copies``, #1183): nothing is applied.
COPY_CHANGED = "combine.copy_changed"

#: Flags for every patch made here: binary, full object ids, no renames, no
#: external diff or textconv, fixed prefixes (so repository config cannot change it).
_DIFF = ("diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv",
         "--no-color", "--src-prefix=a/", "--dst-prefix=b/")


class CombineRefused(Exception):
    """Combining was refused; nothing was applied. ``code`` is short, the message one line.

    ``task`` names the task whose input was refused (``None`` for the base or the
    destination); ``reason`` is the rebase proof's reason for :data:`CONFLICT`.
    """

    def __init__(self, code: str, message: str, *, task: str | None = None,
                 reason: str | None = None):
        message = " ".join(str(message).split())
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.task = task
        self.reason = reason


class CombinePartial(Exception):
    """The apply failed after it may have written files: the destination no longer
    equals the base, or that could not be checked. Never a :class:`CombineRefused`,
    so a caller that settles refusals lets it propagate (the flow step then keeps
    its intent without a receipt, which recovery quarantines)."""

    def __init__(self, message: str):
        message = " ".join(str(message).split())
        super().__init__(message)
        self.message = message


#: What :func:`~garuda.workspace.worktrees.apply_snapshot_patch` raises only before
#: its real ``git apply`` runs: the destination check (``integration.stale_base``),
#: the patch proof and the ``git apply --check`` preview (``integration.conflicts``,
#: ``integration.candidate_changed``).
_BEFORE_APPLY = frozenset({"integration.stale_base", "integration.conflicts",
                           "integration.candidate_changed"})


def _show(path: str) -> str:
    """A path as one quoted, bounded line (a worker may name a file anything)."""
    shown = json.dumps(path, ensure_ascii=True)
    return shown if len(shown) <= 120 else shown[:117] + '..."'


def _inside(path: str, prefix: str) -> bool:
    key, scope = _path_key(path), _path_key(prefix)
    return key == scope or key.startswith(scope + "/")


# --- task scopes ---------------------------------------------------------------------------


def read_paths(value: Any) -> tuple[list[str] | None, str | None]:
    """One task's ``paths`` as a list of relative prefixes, or why not (never raises).

    A JSON list of 0 to :data:`MAX_TASK_PATHS` strings, each a relative path of at
    most :data:`PATH_MAX` characters: no absolute path, no ``..`` or ``.`` part,
    no empty part, no backslash or control character, nothing in ``.git``. A
    trailing ``/`` is dropped. An empty list is a task that changes no file.
    """
    if not isinstance(value, list):
        return None, "has paths that are not a JSON list of strings"
    if len(value) > MAX_TASK_PATHS:
        return None, f"has {len(value)} paths; at most {MAX_TASK_PATHS}"
    out = []
    for raw in value:
        if not isinstance(raw, str) or not delegate._encodable(raw):
            return None, "has a paths entry that is not a string of valid Unicode"
        path = raw.rstrip("/")
        if not path or len(raw) > PATH_MAX:
            return None, f"has a paths entry that is empty or longer than {PATH_MAX} characters"
        if raw.startswith("/") or "\\" in raw or any(ord(c) < 32 or ord(c) == 127 for c in raw):
            return None, (f"has the paths entry {_show(raw)}: give a relative path with / "
                          "and no control characters")
        parts = path.split("/")
        if any(part in ("", ".", "..") for part in parts):
            return None, f"has the paths entry {_show(raw)} with an empty, . or .. part"
        if any(_path_key(part) == ".git" for part in parts):
            return None, f"has the paths entry {_show(raw)} inside .git"
        out.append(path)
    return out, None


def validate_paths(value: Any, *, task: str | None = None) -> tuple[str, ...]:
    """:func:`read_paths`, raising :data:`PATHS_INVALID` instead of returning why."""
    paths, why = read_paths(value)
    if why is not None or paths is None:
        name = f"task {task}" if task else "the task"
        raise CombineRefused(PATHS_INVALID, f"{name} {why}", task=task)
    return tuple(paths)


def scope_overlap(tasks: Sequence[Mapping]) -> str | None:
    """Why the tasks' ``paths`` overlap (one task's prefix equals or contains another's), or None.

    ``tasks`` are mappings with ``id`` and validated ``paths``, in task order.
    """
    seen: list[tuple[str, str]] = []
    for number, task in enumerate(tasks, 1):
        name = str(task.get("id") or number)
        mine = list(task.get("paths") or ())
        for path in mine:
            for other_name, other in seen:
                if _inside(path, other) or _inside(other, path):
                    return (f"task {name}'s path {_show(path)} overlaps task {other_name}'s "
                            f"path {_show(other)}; each file may belong to one task only")
        seen += [(name, path) for path in mine]
    return None


def check_task_scopes(tasks: Sequence[Mapping]) -> list[tuple[str, ...]]:
    """Every task's validated ``paths``, in order; refuses an invalid or overlapping scope."""
    scopes = [validate_paths(task.get("paths"), task=str(task.get("id") or number))
              for number, task in enumerate(tasks, 1)]
    why = scope_overlap([{"id": task.get("id") or number, "paths": scope}
                         for number, (task, scope) in enumerate(zip(tasks, scopes, strict=True), 1)])
    if why:
        raise CombineRefused(SCOPES_OVERLAP, why)
    return scopes


#: An editing task: ``paths`` (:func:`read_paths`) in place of the research mode's
#: ``sources``; a list whose scopes overlap is invalid (:func:`scope_overlap`).
EDIT_TASK_FIELDS = ("id", "objective", "output_format", "paths", "boundaries")
EDIT_TASKS = delegate.TaskSchema(
    EDIT_TASK_FIELDS,
    readers={"paths": read_paths},
    check_list=scope_overlap,
    chars_per_task=2 * (32 + delegate.OBJECTIVE_MAX + 2 * delegate.FIELD_MAX
                        + MAX_TASK_PATHS * (PATH_MAX + 4) + 200),
)


# --- base and worker repositories ----------------------------------------------------------


@dataclass(frozen=True)
class Base:
    """The destination as captured once, held in Garuda's detached repository ``repo``."""

    snapshot: snap.Snapshot
    repo: str
    index_digest: str  # sha256 hex of the destination's ``ls-files -s -z``
    head_ref: bytes  # the destination's ``symbolic-ref -q HEAD`` output (empty when detached)
    #: sha256 hex of the base repository's ``.git/config`` as Garuda wrote it
    #: (:func:`verify_base`); empty skips that check.
    config_digest: str = ""

    @property
    def tree(self) -> str:
        return self.snapshot.tree


def _index_and_ref(destination: Path) -> tuple[str, bytes]:
    index = hashlib.sha256(git(destination, "ls-files", "-s", "-z").stdout).hexdigest()
    return index, git(destination, "symbolic-ref", "-q", "HEAD", check=False).stdout


def capture_base(destination: str | Path, base_repo: str | Path, *,
                 limits: snap.Limits = snap.DEFAULT_LIMITS) -> Base:
    """Snapshot ``destination`` into a new detached repository at ``base_repo``.

    Refuses :data:`BASE_UNSUPPORTED` for what a snapshot refuses (not Git,
    submodules, sparse checkout, filter drivers, over the limits, ...) and
    :data:`BASE_CHANGED` when the index or ``HEAD`` moved while it was captured.
    """
    destination = Path(destination).resolve()
    try:
        snap._refuse_unsupported(destination)
        before = _index_and_ref(destination)
        snapshot = snap.detached_repository(destination, base_repo, limits=limits)
        after = _index_and_ref(destination)
        config = _file_digest(Path(snapshot.object_repo) / ".git" / "config")
    except SnapshotRefused as exc:
        raise CombineRefused(BASE_UNSUPPORTED, f"the workspace cannot be captured: {exc}") from exc
    except OSError as exc:
        raise CombineRefused(BASE_UNSUPPORTED, f"the workspace cannot be captured: {exc}") from exc
    except Exception as exc:  # e.g. a name Git prints that is not text: refused, typed
        raise CombineRefused(BASE_UNSUPPORTED, "the workspace cannot be captured "
                             f"({type(exc).__name__})") from exc
    if before != after:
        raise CombineRefused(BASE_CHANGED, "the workspace's index or HEAD changed while it was captured")
    return Base(snapshot, snapshot.object_repo, *before, config_digest=config)


def _file_digest(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


#: Files in the base repository's ``.git`` that would make Git read objects or
#: history from elsewhere; Garuda never writes them.
_FOREIGN_GIT_FILES = ("objects/info/alternates", "objects/info/http-alternates", "info/grafts",
                      "shallow", "commondir")


def verify_base(base: Base, *, objects: bool = False) -> None:
    """Refuse :data:`BASE_TAMPERED` unless the base repository still holds exactly the
    captured base.

    A worker's session runs on the host and could write into the base repository
    (separation, not confinement). Before its work is trusted, the base repository's
    ``.git/config`` must be the one Garuda wrote (checked before Git runs there),
    nothing may point Git at other objects or history (alternates, grafts, a
    shallow file, a ``commondir``, any ``refs/replace``), and
    ``refs/garuda/snapshot`` must still name the captured commit and tree. With
    ``objects``, ``git fsck`` also proves every object matches its id.
    """
    repo = Path(base.repo)
    try:
        dot_git = repo / ".git"
        if repo.is_symlink() or dot_git.is_symlink() or not dot_git.is_dir():
            raise CombineRefused(BASE_TAMPERED, "the base repository's .git was replaced")
        if base.config_digest and _file_digest(dot_git / "config") != base.config_digest:
            raise CombineRefused(BASE_TAMPERED, "the base repository's .git/config changed")
        for name in _FOREIGN_GIT_FILES:
            if os.path.lexists(dot_git / name):
                raise CombineRefused(BASE_TAMPERED, f"the base repository has a .git/{name}")
        if git(repo, "for-each-ref", "--format=%(refname)", "refs/replace/").stdout.strip():
            raise CombineRefused(BASE_TAMPERED, "the base repository has a refs/replace ref")
        commit = git(repo, "rev-parse", "--verify", "-q", "refs/garuda/snapshot^{commit}",
                     check=False).stdout.decode().strip()
        if commit != base.snapshot.commit:
            raise CombineRefused(BASE_TAMPERED, "the base repository's snapshot ref moved")
        tree = git(repo, "rev-parse", "--verify", "-q", f"{commit}^{{tree}}",
                   check=False).stdout.decode().strip()
        if tree != base.tree:
            raise CombineRefused(BASE_TAMPERED, "the base repository's snapshot has another tree")
        if objects:
            checked = git(repo, "fsck", "--no-dangling", "--no-reflogs", "--no-progress",
                          check=False)
            if checked.returncode != 0:
                raise CombineRefused(BASE_TAMPERED, "the base repository's objects do not "
                                     "match their ids (git fsck failed)")
    except CombineRefused:
        raise
    except Exception as exc:
        raise CombineRefused(BASE_TAMPERED, "the base repository cannot be checked "
                             f"({type(exc).__name__})") from exc


def worker_repository(base: Base, dest: str | Path) -> Path:
    """A new detached repository of the base for one worker (``dest`` must not exist)."""
    try:
        snap.clone_detached(base.snapshot, dest)
    except (SnapshotRefused, OSError) as exc:
        raise CombineRefused(WORKER_SETUP_FAILED, f"cannot make a worker repository: {exc}") from exc
    return Path(dest).resolve()


@dataclass(frozen=True)
class WorkerResult:
    """One worker's work: its captured tree, the binary patch from the base, what it changed."""

    base_tree: str
    tree: str
    patch: bytes = field(repr=False)
    paths: tuple[str, ...]
    #: Changed paths that are a symlink or gitlink on either side.
    links: tuple[str, ...] = ()

    @property
    def patch_digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.patch).hexdigest()


def capture_worker(worker_repo: str | Path, base: Base, *,
                   limits: snap.Limits = snap.DEFAULT_LIMITS,
                   task: str | None = None) -> WorkerResult:
    """Capture a worker's repository as a :class:`WorkerResult` against ``base``.

    The worker's files are captured as a snapshot would capture a workspace
    (tracked, deleted and untracked non-ignored files, read from disk; its
    commits, branches and ``HEAD`` do not matter) with every object written to
    the base repository, where the patch is made and proved to produce the
    captured tree. Anything that stops that, whatever the worker did to its
    repository, is :data:`WORKER_UNREADABLE`.
    """
    root = Path(worker_repo)
    try:
        dot_git = root / ".git"
        if root.is_symlink() or not root.is_dir() or dot_git.is_symlink() or not dot_git.is_dir():
            raise CombineRefused(WORKER_UNREADABLE, "the worker's repository has no .git directory "
                                 "of its own", task=task)
        candidate = snap.capture(root, object_repo=base.repo, limits=limits)
        repo = Path(base.repo)
        patch = git(repo, *_DIFF, base.tree, candidate.tree, "--").stdout
        before, after = _tree_entries(repo, base.tree), _tree_entries(repo, candidate.tree)
        changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
        if snapshot_patch_paths(repo, patch, base.tree, candidate.tree) != changed:
            raise CombineRefused(WORKER_UNREADABLE, "the worker's patch does not match its tree",
                                 task=task)
        links = tuple(p for p in changed
                      if before.get(p, ("",))[0] in LINK_MODES or after.get(p, ("",))[0] in LINK_MODES)
        return WorkerResult(base.tree, candidate.tree, patch, tuple(changed), links)
    except CombineRefused:
        raise
    except SnapshotRefused as exc:
        raise CombineRefused(WORKER_UNREADABLE, f"the worker's repository cannot be captured "
                             f"({exc.code})", task=task) from exc
    except WorktreeError as exc:
        raise CombineRefused(WORKER_UNREADABLE, f"the worker's repository cannot be captured "
                             f"({exc.code})", task=task) from exc
    except Exception as exc:  # a worker may leave anything; it never raises past here
        raise CombineRefused(WORKER_UNREADABLE, "the worker's repository cannot be captured "
                             f"({type(exc).__name__})", task=task) from exc


def restore_worker(base: Base, patch: bytes, *, tree: str, paths: Sequence[str],
                   task: str | None = None) -> WorkerResult:
    """A worker's result rebuilt from its stored ``patch`` and proved again against ``base``.

    A resumed attempt captures a new base; a worker of an earlier attempt is reused
    only when its patch, applied to that base's tree in a scratch index of the base
    repository, gives exactly the ``tree`` and changed ``paths`` it was recorded
    with. Anything else is :data:`WORKER_UNREADABLE` (the worker runs again).
    """
    repo = Path(base.repo)
    try:
        with tempfile.TemporaryDirectory(prefix="garuda-restore-index-") as scratch:
            index = Path(scratch) / "index"
            git(repo, "read-tree", base.tree, index=index)
            if patch:
                applied = git(repo, "apply", "--cached", "--binary", "--whitespace=nowarn",
                              index=index, input=patch, check=False)
                if applied.returncode != 0:
                    raise CombineRefused(WORKER_UNREADABLE, "the stored patch does not apply to "
                                         "the base", task=task)
            built = git(repo, "write-tree", index=index).stdout.decode().strip()
        if built != tree:
            raise CombineRefused(WORKER_UNREADABLE, "the stored patch gives another tree",
                                 task=task)
        before, after = _tree_entries(repo, base.tree), _tree_entries(repo, built)
        changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
        if changed != list(paths) or snapshot_patch_paths(repo, patch, base.tree, built) != changed:
            raise CombineRefused(WORKER_UNREADABLE, "the stored patch changes other paths than "
                                 "were recorded", task=task)
        links = tuple(p for p in changed
                      if before.get(p, ("",))[0] in LINK_MODES or after.get(p, ("",))[0] in LINK_MODES)
        return WorkerResult(base.tree, built, patch, tuple(changed), links)
    except CombineRefused:
        raise
    except Exception as exc:  # a stored record is data; it never raises past here
        raise CombineRefused(WORKER_UNREADABLE, "the stored patch cannot be proved again "
                             f"({type(exc).__name__})", task=task) from exc


def check_scope(result: WorkerResult, paths: Any, *, task: str | None = None) -> tuple[str, ...]:
    """Refuse a result that changed Git metadata, a link, or a path outside ``paths``.

    Returns the validated scope. Codes: :data:`PATHS_INVALID`,
    :data:`METADATA_PATH`, :data:`LINK_ENTRY`, :data:`OUT_OF_SCOPE`.
    """
    scope = validate_paths(paths, task=task)
    name = f"task {task}" if task else "the worker"
    metadata = [p for p in result.paths if _path_key(p.rsplit("/", 1)[-1]) in METADATA_NAMES]
    if metadata:
        raise CombineRefused(METADATA_PATH, f"{name} changed {_show(metadata[0])}; a worker may not "
                             "change .gitignore, .gitattributes or .gitmodules", task=task)
    if result.links:
        raise CombineRefused(LINK_ENTRY, f"{name} changed the symlink or submodule "
                             f"{_show(result.links[0])}; a worker may change files only", task=task)
    outside = [p for p in result.paths if not any(_inside(p, prefix) for prefix in scope)]
    if outside:
        more = f" and {len(outside) - 1} more" if len(outside) > 1 else ""
        allowed = ", ".join(_show(p) for p in scope) if scope else "no paths"
        raise CombineRefused(OUT_OF_SCOPE, f"{name} changed {_show(outside[0])}{more} outside its "
                             f"paths ({allowed})", task=task)
    return scope


# --- combining -----------------------------------------------------------------------------


@dataclass(frozen=True)
class DoneWorker:
    """A worker that finished: its task id, its task's ``paths`` and its result."""

    task: str
    paths: Sequence[str]
    result: WorkerResult


@dataclass(frozen=True)
class Combination:
    """The proved combined work: the final tree and one patch from the base to it."""

    base_tree: str
    tree: str
    patch: bytes = field(repr=False)
    paths: tuple[str, ...]
    #: ``(task id, changed paths)`` per worker, in task order.
    workers: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def patch_digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.patch).hexdigest()


def prove_combination(base: Base, workers: Sequence[DoneWorker]) -> Combination:
    """Prove the done workers' results combine, in task order, and build the result.

    Checks the scopes (:func:`check_task_scopes`, :func:`check_scope`), then
    chains the rebase proof from the base tree (:data:`CONFLICT` with the proof's
    ``reason`` when it refuses). Writes objects to the base repository only.
    """
    check_task_scopes([{"id": w.task, "paths": w.paths} for w in workers])
    for worker in workers:
        if worker.result.base_tree != base.tree:
            raise CombineRefused(FOREIGN_RESULT, f"task {worker.task}'s result was captured "
                                 "against another base", task=worker.task)
        check_scope(worker.result, worker.paths, task=worker.task)
    repo = Path(base.repo)
    onto = base.tree
    for worker in workers:
        try:
            rebased = rebase_snapshot_patch(
                repo, worker.result.patch, worker_repo=repo, base_tree=base.tree,
                candidate_tree=worker.result.tree, onto_tree=onto,
            )
        except RebaseRefused as exc:
            raise CombineRefused(CONFLICT, f"task {worker.task}'s work does not combine with the "
                                 f"tasks before it ({exc.reason})", task=worker.task,
                                 reason=exc.reason) from exc
        except Exception as exc:
            raise CombineRefused(CONFLICT, f"task {worker.task}'s work cannot be proved "
                                 f"({type(exc).__name__})", task=worker.task,
                                 reason="unreadable") from exc
        if rebased.paths != worker.result.paths:
            raise CombineRefused(CONFLICT, f"task {worker.task}'s patch changed other paths than "
                                 "its tree", task=worker.task, reason="tree_mismatch")
        onto = rebased.tree
    try:
        patch = git(repo, *_DIFF, base.tree, onto, "--").stdout
        paths = snapshot_patch_paths(repo, patch, base.tree, onto)
    except (SnapshotRefused, WorktreeError, OSError) as exc:
        raise CombineRefused(CONFLICT, f"the combined patch cannot be proved ({exc})",
                             reason="unreadable") from exc
    return Combination(base.tree, onto, patch, tuple(paths),
                       tuple((w.task, w.result.paths) for w in workers))


def apply_combination(destination: str | Path, base: Base, combination: Combination) -> None:
    """Write the combined work into ``destination``'s working tree, once.

    One :func:`~garuda.workspace.worktrees.apply_snapshot_patch`: refuses
    :data:`STALE_BASE` unless the destination's tree, manifest, index and
    ``HEAD`` still equal ``base`` (so a second apply of the same combination is
    refused), and makes no commit, branch, ref or index change.
    """
    if combination.base_tree != base.tree:
        raise CombineRefused(FOREIGN_RESULT, "the combination was proved against another base")
    destination = Path(destination).resolve()
    try:
        apply_snapshot_patch(destination, combination.patch, base.snapshot,
                             index_digest=base.index_digest, head_ref=base.head_ref,
                             candidate_tree=combination.tree)
    except WorktreeError as exc:
        if exc.code == "integration.stale_base":
            raise CombineRefused(STALE_BASE, "the workspace changed since its base was captured "
                                 "(files, index or HEAD); nothing was applied") from exc
        if exc.code in _BEFORE_APPLY:
            raise CombineRefused(APPLY_FAILED, f"the combined patch does not apply ({exc.code}); "
                                 "nothing was applied") from exc
        _refuse_if_untouched(destination, base, exc)
    except BaseException as exc:
        if not isinstance(exc, Exception):
            raise  # a cancellation or exit: the caller quarantines
        _refuse_if_untouched(destination, base, exc)


def _refuse_if_untouched(destination: Path, base: Base, exc: Exception) -> None:
    """After a failed apply: :data:`DESTINATION_UNREADABLE` when a new capture shows
    the destination still equals the base (nothing was written), otherwise
    :class:`CombinePartial`. Always raises."""
    code = getattr(exc, "code", None) or type(exc).__name__
    try:
        current = snap.capture(destination)
        untouched = (current.tree == base.tree
                     and current.manifest_digest == base.snapshot.manifest_digest)
    except Exception as check:
        raise CombinePartial(f"the apply failed ({code}) and the workspace could not be "
                             f"compared with its base ({type(check).__name__}); some of the "
                             "work may have been written") from exc
    if not untouched:
        raise CombinePartial(f"the apply failed ({code}) after writing part of the work into "
                             "the workspace") from exc
    raise CombineRefused(DESTINATION_UNREADABLE, f"the apply failed ({code}); the workspace "
                         "still equals its base, so nothing was applied") from exc


def combine(destination: str | Path, base: Base, workers: Sequence[DoneWorker]) -> Combination:
    """:func:`prove_combination`, then :func:`apply_combination`. All or nothing."""
    combination = prove_combination(base, workers)
    apply_combination(destination, base, combination)
    return combination
