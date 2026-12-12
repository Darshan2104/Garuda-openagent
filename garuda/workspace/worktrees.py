"""Session worktrees and safe integration (plan task B.5, issue #157).

Promotes the A.5 snapshot spike (`snapshot_proto`) into the session-facing
service.

**Isolation.** A session works in one of:

- ``shared`` — the workspace itself, as today; a second editor is refused by
  the workspace lease;
- ``worktree`` — a linked Git worktree on its own ``garuda/<session-id>``
  branch, under ``<global home>/worktrees/``. The branch is created with a
  create-only ref update (one winner) and the worktree is added with hooks and
  filters disabled. Uncommitted changes in the source checkout are **not**
  carried over; the plan records that they existed and a fingerprint of them;
- ``auto`` — ``shared`` when nobody else is editing the workspace, otherwise a
  worktree.

A worktree is a separate place to edit, not confinement.

**Integration** (``garuda sessions merge``) never changes the user's checkout:

1. lock integration for the repository;
2. snapshot the session's worktree (including uncommitted edits) into a commit
   with hook-free, signing-free plumbing;
3. preview the merge into the destination with ``merge-tree --write-tree`` and
   refuse on conflicts;
4. write the merged tree into a scratch directory under the Garuda home (see
   :func:`_check_scratch`) and run each required check
   in Docker with that directory mounted read-only, no network and no Docker
   socket. No check, or no Docker, refuses — a host check is never a
   substitute — and a check that changes the tree voids its evidence;
5. revalidate both refs, then publish only ``refs/garuda/integration/<id>`` by
   compare-and-swap and return the ``git merge --ff-only`` command to apply it.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import tempfile
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from garuda.workspace import snapshot_proto as snap
from garuda.workspace.snapshot_proto import SnapshotRefused, git

ISOLATION_MODES = ("shared", "worktree", "auto")


class WorktreeError(Exception):
    """A worktree or integration request was refused; ``code`` says why."""

    def __init__(self, code: str, message: str, *, check: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        #: The failed check's outcome (``integration.check_failed``): its exit code
        #: and redacted, bounded output tail, so the caller can show why.
        self.check = check

    @classmethod
    def from_snapshot(cls, exc: SnapshotRefused) -> WorktreeError:
        """The same refusal, its code said once (a ``SnapshotRefused`` message leads with it)."""
        return cls(exc.code, str(exc).removeprefix(f"{exc.code}: "))


@dataclass(frozen=True)
class WorkspacePlan:
    path: str
    isolation: str  # shared | worktree
    source_repo: str
    branch: str | None = None
    source_head: str | None = None
    dirty_source: bool = False
    dirty_fingerprint: str | None = None

    def meta(self) -> dict:
        return {
            "isolation": self.isolation,
            "worktree": self.path if self.isolation == "worktree" else None,
            "branch": self.branch,
            "source_repo": self.source_repo,
            "source_head": self.source_head,
            "dirty_source": self.dirty_source,
            "dirty_fingerprint": self.dirty_fingerprint,
        }


def worktrees_root() -> Path:
    from garuda.config.agent_home import global_settings_path

    return global_settings_path().expanduser().parent / "worktrees"


def _repo_key(repo: Path) -> str:
    return hashlib.sha256(str(repo.resolve()).encode()).hexdigest()[:16]


def _someone_is_editing(repo: Path, session_id: str, lease_store) -> bool:
    from garuda.workspace.lease import LeaseStore

    store = lease_store or LeaseStore()
    for holder in store.holders_of(repo):
        if holder.mode != "mutating" or holder.session_id == session_id:
            continue
        if not holder.is_stale() or store._owner_state(holder) is not False:
            return True
    return False


def prepare_workspace(
    workspace: str | Path, session_id: str, isolation: str = "shared", *, lease_store=None
) -> WorkspacePlan:
    """Decide where a session works, creating its worktree when needed."""
    from garuda.core.sessions import validate_session_ref

    if isolation not in ISOLATION_MODES:
        raise WorktreeError("worktree.invalid_mode", f"isolation must be one of {ISOLATION_MODES}")
    repo = Path(workspace).resolve()
    if isolation == "auto":
        isolation = "worktree" if _someone_is_editing(repo, session_id, lease_store) else "shared"
    if isolation == "shared":
        return WorkspacePlan(path=str(repo), isolation="shared", source_repo=str(repo))

    validate_session_ref(session_id)
    try:
        return _create_worktree(repo, session_id)
    except SnapshotRefused as exc:
        raise WorktreeError.from_snapshot(exc) from exc


def _create_worktree(repo: Path, session_id: str) -> WorkspacePlan:
    snap._refuse_unsupported(repo)
    head = git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False)
    if head.returncode != 0:
        raise WorktreeError("worktree.no_commit", "worktree isolation needs at least one commit")
    source_head = head.stdout.decode().strip()
    status = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    branch = f"garuda/{session_id}"
    if not snap.allocate_branch(repo, session_id, source_head):
        raise WorktreeError("worktree.branch_taken", f"branch {branch} already exists")
    from garuda.runtime.strict_store import ensure_private_dir

    root = worktrees_root()
    # Create the store and its ancestors owner-only even under umask 002; the
    # ownership readers treat this store (not the user's home) as the boundary.
    ensure_private_dir(root)
    target = root / _repo_key(repo) / session_id
    ensure_private_dir(target.parent)
    added = git(repo, "worktree", "add", "--quiet", str(target), branch, check=False)
    if added.returncode != 0:
        git(repo, "update-ref", "-d", f"refs/heads/{branch}", source_head, check=False)
        raise WorktreeError("worktree.add_failed", added.stderr.decode(errors="replace").strip())
    return WorkspacePlan(
        path=str(target),
        isolation="worktree",
        source_repo=str(repo),
        branch=branch,
        source_head=source_head,
        dirty_source=bool(status),
        dirty_fingerprint=hashlib.sha256(status).hexdigest() if status else None,
    )


def discard_worktree(plan_meta: dict) -> None:
    """Remove a worktree and branch that were never used (a refused launch)."""
    repo, path, branch = (plan_meta.get(k) for k in ("source_repo", "worktree", "branch"))
    if not repo or not path:
        return
    git(repo, "worktree", "remove", "--force", path, check=False)
    if branch and plan_meta.get("source_head"):
        git(repo, "update-ref", "-d", f"refs/heads/{branch}", plan_meta["source_head"], check=False)


def remove_worktree(plan_meta: dict, *, force: bool = False) -> None:
    """Remove an owned worktree once what it holds is published.

    Safe when the worktree's current contents are exactly the session side of
    ``refs/garuda/integration/<id>``; anything else refuses unless ``force``.
    """
    repo, path = plan_meta.get("source_repo"), plan_meta.get("worktree")
    if not repo or not path:
        return
    if not force:
        session_id = Path(path).name
        published = git(repo, "rev-parse", "--verify", "-q",
                        f"refs/garuda/integration/{session_id}^2^{{tree}}", check=False)
        try:
            current = snap.capture(path).tree if Path(path).is_dir() else None
        except SnapshotRefused:
            current = None
        if published.returncode != 0 or current != published.stdout.decode().strip():
            raise WorktreeError(
                "worktree.unmerged",
                f"{path} holds work that was never published; merge it or pass --force",
            )
    git(repo, "worktree", "remove", "--force", path, check=False)
    if not Path(path).exists():
        from garuda.flows.checkpoints import prune_refs

        prune_refs(repo, Path(path).name)  # a flow's checkpoints go with its worktree


def _published(repo: str | Path, session_id: str) -> tuple[str, str] | None:
    """``(commit, session tree)`` of ``refs/garuda/integration/<id>``, or None when unpublished."""
    found = git(repo, "rev-parse", "--verify", "-q",
                f"refs/garuda/integration/{session_id}^{{commit}}", check=False)
    if found.returncode != 0:
        return None
    commit = found.stdout.decode().strip()
    tree = git(repo, "rev-parse", "--verify", "-q", f"{commit}^2^{{tree}}", check=False)
    return commit, tree.stdout.decode().strip() if tree.returncode == 0 else ""


def holds_unpublished_work(path: str | Path, source_head: str | None) -> bool:
    """Whether a session worktree holds work that `garuda sessions merge` has not published.

    It has none when its contents (as a merge would capture them) are exactly the
    published session side of ``refs/garuda/integration/<id>``, or the commit the
    session started from (``source_head``: nothing was done). A worktree that
    cannot be read counts as holding unpublished work.
    """
    path = Path(path)
    try:
        current = snap.capture(path).tree
        published = _published(path, path.name)
        known = {published[1]} if published is not None else set()
        if source_head:
            base = git(path, "rev-parse", "--verify", "-q", f"{source_head}^{{tree}}", check=False)
            if base.returncode == 0:
                known.add(base.stdout.decode().strip())
    except (SnapshotRefused, OSError):
        return True
    return current not in known


@dataclass
class IntegrationResult:
    commit: str
    destination: str
    apply_command: str
    checks: list[dict] = field(default_factory=list)


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            h.update(f"L {rel} {os.readlink(path)}\n".encode())
        elif path.is_file():
            h.update(f"F {rel} {oct(path.stat().st_mode & 0o777)}\n".encode())
            h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def _materialize(repo: Path, tree: str, dest: Path) -> None:
    """Write ``tree``'s files into ``dest`` without touching the repo's index."""
    with tempfile.TemporaryDirectory(prefix="garuda-integration-index-") as scratch:
        index = Path(scratch) / "index"
        git(repo, "read-tree", tree, index=index)
        git(repo, "--work-tree", str(dest), "checkout-index", "--all", "--force", index=index)


@contextlib.contextmanager
def _check_scratch(prefix: str):
    """A private (0700) scratch directory for a check tree that Docker can mount.

    Under ``<global home>/worktrees/.checks``, not the system temp dir: Docker
    backends that run in a VM share only some host paths with it (Colima shares
    only ``$HOME``; macOS's ``TMPDIR`` is under ``/var/folders``), and a tree
    outside them is mounted as an empty ``/src``, failing a correct patch. The
    leaf is dot-prefixed, so a scan of the worktree store skips a leftover.
    """
    from garuda.runtime.strict_store import StorageError, ensure_private_dir

    root = worktrees_root() / ".checks"
    try:
        ensure_private_dir(root)
    except StorageError as exc:
        raise WorktreeError("integration.check_dir_unavailable", str(exc)) from exc
    with tempfile.TemporaryDirectory(prefix=f".{prefix}", dir=root) as scratch:
        yield Path(scratch)


def _run_check(directory: Path, command: str, image: str, timeout: float,
               session_id: str | None = None) -> dict:
    """Run one integration check in a confined container.

    The container carries :func:`garuda.core.acceptance.check_labels` (``session_id``
    and this process), so one a killed Garuda left is removed by
    ``garuda runtime recover --session SESSION`` once this process is proved gone.
    """
    docker = shutil.which("docker")
    if docker is None:
        raise WorktreeError("integration.no_confined_checker", "Docker is not available")
    from garuda.core.acceptance import _tail, check_labels
    from garuda.workspace.confined_acp import container_user, remove_container

    # As you (65534 only when Garuda runs as root): the tree is materialized
    # under your umask in a 0700 scratch directory that uid 65534 cannot read.
    uid, gid = container_user()
    # Named, so a timed-out check can be removed: killing the `docker run`
    # client does not stop its container, which would go on running the check.
    name = f"garuda-check-{uuid.uuid4().hex}"
    argv = [
        docker, "run", "--rm", "--name", name, *check_labels(session_id),
        "--network", "none", "--read-only",
        "--tmpfs", "/tmp:rw,size=256m", "--user", f"{uid}:{gid}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "-v", f"{directory}:/src:ro", "-w", "/src", image, "sh", "-c", command,
    ]
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        remove_container(docker, name)
        return {"command": _redacted(command), "exit_code": None, "passed": False,
                "timed_out": True}
    return {
        "command": _redacted(command),
        "exit_code": result.returncode,
        "passed": result.returncode == 0,
        "output_tail": _tail((result.stdout + result.stderr).decode(errors="replace")),
    }


def _redacted(command: str) -> str:
    """A check command as it may be shown or recorded: redacted like its output."""
    from garuda.context.redact import redact_text

    return redact_text(command)[0]


def _check_failed(command: str, outcome: dict) -> WorktreeError:
    return WorktreeError("integration.check_failed", f"check failed: {_redacted(command)}",
                         check=outcome)


def check_snapshot_tree(repo: Path, tree: str, *, checks: list[str], image: str,
                        timeout: float = 600, session_id: str | None = None) -> list[dict]:
    """Check an exact candidate tree with the session integration checker
    (``session_id``, the integrating parent session, labels its containers)."""
    if not checks:
        raise WorktreeError("integration.no_trusted_check", "editing integration requires trusted checks")
    outcomes = []
    with _check_scratch("garuda-worker-check-") as directory:
        _materialize(repo, tree, directory)
        before = _tree_digest(directory)
        for command in checks:
            outcome = _run_check(directory, command, image, timeout, session_id)
            outcomes.append(outcome)
            if not outcome["passed"]:
                raise _check_failed(command, outcome)
        if _tree_digest(directory) != before:
            raise WorktreeError("integration.check_changed_tree", "a check changed the candidate tree")
    return outcomes


def apply_snapshot_patch(repo: Path, patch: bytes, base: snap.Snapshot, *,
                         index_digest: str, head_ref: bytes, candidate_tree: str) -> None:
    """Apply without merging or staging, only to the exact captured destination."""
    current = snap.capture(repo)
    index = hashlib.sha256(git(repo, "ls-files", "-s", "-z").stdout).hexdigest()
    ref = git(repo, "symbolic-ref", "-q", "HEAD", check=False).stdout
    head = git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.decode().strip() or None
    if (current.source_head != base.source_head or current.tree != base.tree
            or current.manifest_digest != base.manifest_digest
            or index != index_digest or ref != head_ref or head != base.source_head):
        raise WorktreeError("integration.stale_base", "parent workspace or index changed since admission")
    snapshot_patch_paths(repo, patch, current.tree, candidate_tree)
    if not patch:
        return
    preview = git(repo, "apply", "--check", "--binary", "--whitespace=nowarn",
                  input=patch, check=False)
    if preview.returncode != 0:
        raise WorktreeError("integration.conflicts", "patch does not apply cleanly to the parent")
    git(repo, "apply", "--binary", "--whitespace=nowarn", input=patch)


def snapshot_patch_paths(repo: Path, patch: bytes, base_tree: str, candidate_tree: str) -> list[str]:
    """Prove patch/tree equivalence and enumerate paths using parent Git metadata."""
    with tempfile.TemporaryDirectory(prefix="garuda-worker-index-") as scratch:
        index_path = Path(scratch) / "index"
        git(repo, "read-tree", base_tree, index=index_path)
        if patch:
            applied = git(repo, "apply", "--cached", "--binary", "--whitespace=nowarn",
                          index=index_path, input=patch, check=False)
            if applied.returncode != 0:
                raise WorktreeError("integration.conflicts", "patch does not match its captured base")
        patched_tree = git(repo, "write-tree", index=index_path).stdout.decode().strip()
        if patched_tree != candidate_tree:
            raise WorktreeError("integration.candidate_changed", "patch does not produce the checked tree")
    paths = git(repo, "diff-tree", "-r", "--no-commit-id", "--name-only", "-z", "--no-renames",
                "--no-ext-diff", "--no-textconv", base_tree, candidate_tree, "--").stdout
    return [path for path in paths.decode().split("\0") if path]


class RebaseRefused(WorktreeError):
    """A stale candidate was not rebased; it remains integration.stale_base."""

    def __init__(self, reason: str, message: str):
        super().__init__("integration.stale_base", message)
        self.reason = reason


@dataclass(frozen=True)
class RebasedPatch:
    tree: str
    paths: tuple[str, ...]
    drift_paths: int


def _tree_entries(repo: Path, tree: str) -> dict[str, tuple[str, str]]:
    entries = {}
    for record in git(repo, "ls-tree", "-r", "-z", "--full-tree", tree).stdout.split(b"\0"):
        if not record:
            continue
        metadata, path = record.split(b"\t", 1)
        mode, kind, oid = metadata.decode("ascii").split()
        name = path.decode("utf-8")
        if (name in entries or not name or kind not in {"blob", "commit"}
                or mode not in {"100644", "100755", "120000", "160000"}):
            raise ValueError("ambiguous tree entry")
        entries[name] = (mode, oid)
    return entries


def _path_key(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


def _path_spellings(paths) -> dict[str, set[str]]:
    """Include directories, which Git's recursive file listing omits."""
    spellings: dict[str, set[str]] = {}
    for path in paths:
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            spellings.setdefault(_path_key(prefix), set()).add(prefix)
    return spellings


def rebase_snapshot_patch(repo: Path, patch: bytes, *, worker_repo: Path,
                          base_tree: str, candidate_tree: str, onto_tree: str) -> RebasedPatch:
    """Prove a disjoint patch on a new tree without writing to the worker repo."""
    try:
        base = _tree_entries(worker_repo, base_tree)
        candidate = _tree_entries(worker_repo, candidate_tree)
        onto = _tree_entries(repo, onto_tree)
        paths = {p for p in base.keys() | candidate.keys() if base.get(p) != candidate.get(p)}
        drift = {p for p in base.keys() | onto.keys() if base.get(p) != onto.get(p)}
        if any(_path_key(p.rsplit("/", 1)[-1]) in {".gitignore", ".gitattributes", ".gitmodules"}
               for p in paths | drift):
            raise RebaseRefused("metadata_path", "candidate or parent changed Git metadata")
        if any(entries.get(p, (None,))[0] in {"120000", "160000"}
               for changed, sides in ((paths, (base, candidate)), (drift, (base, onto)))
               for p in changed for entries in sides):
            raise RebaseRefused("link_entry", "candidate or parent changed a symlink or gitlink")
        worker_keys = {_path_key(p) for p in paths}
        drift_keys = {_path_key(p) for p in drift}
        ancestor_overlap = any(
            "/".join(parts[:depth]) in other
            for keys, other in ((worker_keys, drift_keys), (drift_keys, worker_keys))
            for p in keys for parts in [p.split("/")] for depth in range(1, len(parts))
        )
        if paths & drift or worker_keys & drift_keys or ancestor_overlap:
            raise RebaseRefused("overlap", "candidate and parent paths overlap")
        # Disjointness implies that every candidate preimage equals onto's:
        # any differing entry would be in drift and have refused as overlap.
        expected = dict(onto)
        for p in paths:
            if p in candidate:
                expected[p] = candidate[p]
            else:
                expected.pop(p, None)
        onto_spellings = _path_spellings(onto)
        if any(len(names) > 1 and not names <= onto_spellings.get(key, set())
               for key, names in _path_spellings(expected).items()):
            raise RebaseRefused("overlap", "rebased paths introduce ambiguous directory or file spellings")
        with tempfile.TemporaryDirectory(prefix="garuda-rebase-index-") as scratch:
            index = Path(scratch) / "index"
            git(repo, "read-tree", onto_tree, index=index)
            if patch:
                applied = git(repo, "apply", "--cached", "--binary", "--whitespace=nowarn",
                              index=index, input=patch, check=False)
                if applied.returncode != 0:
                    raise RebaseRefused("apply_failed", "candidate patch does not apply to the current tree")
            tree = git(repo, "write-tree", index=index).stdout.decode().strip()
        if _tree_entries(repo, tree) != expected:
            raise RebaseRefused("tree_mismatch", "rebased tree differs from candidate entry substitution")
        try:
            proved_paths = snapshot_patch_paths(repo, patch, onto_tree, tree)
        except WorktreeError as exc:
            raise RebaseRefused("tree_mismatch", "rebased patch/tree proof failed") from exc
        if proved_paths != sorted(paths):
            raise RebaseRefused("tree_mismatch", "rebased patch changed unexpected paths")
        return RebasedPatch(tree, tuple(sorted(paths)), len(drift))
    except (SnapshotRefused, ValueError) as exc:
        raise RebaseRefused("unreadable", "cannot read or prove the rebase trees") from exc


def merge_session(
    session_meta: dict,
    *,
    checks: list[str],
    image: str,
    destination: str | None = None,
    timeout: float = 600,
) -> IntegrationResult:
    """Prepare, check and publish a session's integration commit. See module docstring."""
    from garuda.runtime.strict_store import exclusive_lock

    repo = session_meta.get("source_repo")
    worktree = session_meta.get("worktree")
    session_id = session_meta.get("session_id")
    if not repo or not worktree or not session_id:
        raise WorktreeError("integration.not_a_worktree", "this session did not run in a worktree")
    if not checks:
        raise WorktreeError(
            "integration.no_trusted_check",
            "no check to run against the integration commit; pass --check COMMAND",
        )
    repo_path = Path(repo)
    lock_dir = worktrees_root() / _repo_key(repo_path) / ".integration"
    try:
        with exclusive_lock(lock_dir):
            return _merge_locked(repo_path, worktree, session_id, checks, image, destination, timeout)
    except SnapshotRefused as exc:
        raise WorktreeError.from_snapshot(exc) from exc


def _destination_ref(repo: Path, destination: str | None) -> str:
    if destination is None:
        current = git(repo, "symbolic-ref", "-q", "HEAD", check=False)
        if current.returncode != 0:
            raise WorktreeError("integration.no_destination", "HEAD is detached; pass --into BRANCH")
        return current.stdout.decode().strip()
    valid = git(repo, "check-ref-format", "--branch", destination, check=False)
    if valid.returncode != 0 or destination.startswith("-"):
        raise WorktreeError("integration.no_destination", f"{destination!r} is not a branch name")
    return f"refs/heads/{destination}"


def _merge_locked(repo_path, worktree, session_id, checks, image, destination, timeout):
    """The steps of `merge_session` under its lock. See the module docstring."""
    ref = _destination_ref(repo_path, destination)
    destination = ref.removeprefix("refs/heads/")
    found = git(repo_path, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
    if found.returncode != 0:
        raise WorktreeError("integration.no_destination", f"branch {destination} does not exist")
    dest_commit = found.stdout.decode().strip()
    captured = snap.capture(worktree, message=f"garuda session {session_id}")
    source = captured.commit
    published = _published(repo_path, session_id)
    if published is not None:
        # A session publishes once (compare-and-swap from nothing); say why a second
        # merge cannot, instead of a bare `integration.ref_moved` after the checks.
        ref, (prior, prior_tree) = f"refs/garuda/integration/{session_id}", published
        if prior_tree == captured.tree:
            raise WorktreeError(
                "integration.already_merged",
                f"session {session_id} was already merged: its integration commit {prior} is "
                f"published as {ref}, and the worktree has not changed since. Apply it with "
                f"`git -C {repo_path} merge --ff-only {prior}`, or remove the worktree with "
                f"`garuda sessions remove-worktree {session_id}`",
            )
        raise WorktreeError(
            "integration.ref_moved",
            f"session {session_id} was already merged (its integration commit {prior} is "
            f"published as {ref}) and its worktree changed since; a session is published "
            f"once. Apply the published commit, or delete {ref} with `git update-ref -d` "
            "to publish the current work instead",
        )
    preview = snap.preview_integration(repo_path, dest_commit, source)
    if not preview.clean:
        raise WorktreeError(
            "integration.conflicts",
            "the session conflicts with the destination: " + ", ".join(preview.conflicts),
        )
    commit = git(
        repo_path, "commit-tree", preview.tree, "-p", dest_commit, "-p", source,
        "-m", f"garuda: integrate session {session_id}",
    ).stdout.decode().strip()
    results = []
    with _check_scratch("garuda-integration-") as scratch:
        tree_dir = scratch / "src"
        tree_dir.mkdir()
        _materialize(repo_path, preview.tree, tree_dir)
        before = _tree_digest(tree_dir)
        for command in checks:
            outcome = _run_check(tree_dir, command, image, timeout, session_id)
            results.append(outcome)
            if not outcome["passed"]:
                raise _check_failed(command, outcome)
        if _tree_digest(tree_dir) != before:
            raise WorktreeError("integration.check_changed_tree", "a check changed the tree")
    if git(repo_path, "rev-parse", "--verify", ref).stdout.decode().strip() != dest_commit:
        raise WorktreeError("integration.destination_moved", f"{destination} moved during checks")
    apply = snap.publish_integration(repo_path, session_id, commit)
    return IntegrationResult(
        commit=commit,
        destination=destination,
        apply_command=apply,
        checks=results,
    )
