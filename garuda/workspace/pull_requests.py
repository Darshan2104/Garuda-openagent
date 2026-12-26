"""A pull request's exact commit in a worktree of its own (#1280).

:func:`checkout` fetches one commit by its id into the user's repository and adds a
linked worktree at it, detached, under
``<global home>/worktrees/<repository>/.pulls/``. In the user's repository only
objects and that worktree's entry are new: no branch, tag, remote-tracking ref or
``FETCH_HEAD`` changes, and the user's own checkout is not touched.

Nothing from the pull request runs here: hooks are off, submodules are not fetched,
and the filter commands of the repository's config (Git LFS, for example) are off,
because a file in the pull request (``.gitattributes``) chooses when they run.

Cleanup: each new checkout first removes the older ones of the same repository that
were made more than :data:`KEEP_DAYS` days ago, are not in use and still hold exactly
the pull request's files (what ``.gitignore`` names does not count). One with changes in
it, or with a flow's worktree made from it, is kept until the user removes it.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from garuda.workspace import snapshot_proto as snap
from garuda.workspace.snapshot_proto import git
from garuda.workspace.worktrees import WorktreeError, _repo_key, worktrees_root

KEEP_DAYS = 7
FETCH_TIMEOUT = 900
COMMIT = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"pr[1-9][0-9]*-([0-9a-f]{40})-[0-9a-f]{8}")


def checkout(workspace: str, repo: str, number: int, commit: str, base: str) -> str:
    """The path of a new worktree at ``commit`` of ``repo`` (``owner/name`` on GitHub).

    ``base`` is the commit the pull request is compared with; it is fetched too, so
    ``git diff BASE...HEAD`` works there.
    """
    if not COMMIT.fullmatch(commit) or not COMMIT.fullmatch(base) or type(number) is not int:
        raise WorktreeError("pull.invalid", "the event does not name a pull request's commits")
    root = Path(workspace).resolve()
    _require_clone_of(root, repo)
    with contextlib.suppress(Exception):  # cleaning up never stops a run
        remove_old(root)
    _fetch(root, repo, commit, base)
    from garuda.runtime.strict_store import ensure_private_dir

    folder = _folder(root)
    ensure_private_dir(folder)
    target = folder / f"pr{number}-{commit}-{uuid.uuid4().hex[:8]}"
    added = git(root, *_no_filters(root), "worktree", "add", "--quiet", "--detach",
                str(target), commit, check=False)
    if added.returncode != 0:
        git(root, "worktree", "remove", "--force", str(target), check=False)
        raise WorktreeError("worktree.add_failed", added.stderr.decode(errors="replace").strip())
    head = git(target, "rev-parse", "HEAD").stdout.decode().strip()
    if head != commit:
        raise WorktreeError("pull.wrong_commit", f"{target} is at {head}, not at {commit}")
    return str(target)


def remove_old(root: Path, *, now: float | None = None) -> list[str]:
    """Apply the cleanup rule above to the pull request worktrees of ``root``."""
    from garuda.workspace.lease import LeaseStore

    folder, horizon = _folder(root), (time.time() if now is None else now) - KEEP_DAYS * 86400
    removed = []
    for path in sorted(folder.iterdir()) if folder.is_dir() else ():
        named = _NAME.fullmatch(path.name)
        try:
            # Git writes this file once, when it makes the worktree.
            made = (path / ".git").stat().st_mtime
        except OSError:
            continue
        if (named is None or made > horizon or LeaseStore().holders_of(path)
                or not _untouched(root, path, named[1])):
            continue
        if git(root, "worktree", "remove", "--force", str(path), check=False).returncode == 0:
            removed.append(str(path))
    return removed


def _untouched(root: Path, path: Path, commit: str) -> bool:
    own = worktrees_root() / _repo_key(path)  # worktrees of flows that ran in ``path``
    if own.is_dir() and any(not entry.name.startswith(".") for entry in own.iterdir()):
        return False
    head = git(path, "rev-parse", "HEAD", check=False)
    status = git(path, *_no_filters(root), "status", "--porcelain", "--untracked-files=normal",
                 check=False)
    return (head.returncode == 0 and head.stdout.decode().strip() == commit
            and status.returncode == 0 and not status.stdout)


def _folder(root: Path) -> Path:
    # The dot keeps it out of what `garuda doctor` reads as session worktrees.
    return worktrees_root() / _repo_key(root) / ".pulls"


def _require_clone_of(root: Path, repo: str) -> None:
    from garuda.flows.publish import _repo_of

    top = git(root, "rev-parse", "--show-toplevel", check=False)
    if top.returncode != 0 or Path(top.stdout.decode().strip()).resolve() != root:
        raise WorktreeError("pull.not_a_checkout", f"{root} is not the top folder of a Git checkout")
    urls = git(root, "config", "--get-regexp", r"^remote\..*\.url$", check=False).stdout.decode()
    known = {(_repo_of(line.split(" ", 1)[-1]) or "").split("/", 1)[-1].lower()
             for line in urls.splitlines()}
    if repo.lower() not in known:
        raise WorktreeError("pull.wrong_repository", f"no remote of {root} is {repo}; set "
                            "`workspace` to your clone of that repository")


def _no_filters(root: Path) -> list[str]:
    """``-c`` options that switch off every filter command in the repository's config."""
    found = git(root, "config", "--name-only", "-z", "--get-regexp", r"^filter\..*",
                check=False).stdout.decode()
    names = {key[len("filter."):].rpartition(".")[0] for key in found.split("\0") if key}
    return [option for name in sorted(names) for option in (
        "-c", f"filter.{name}.smudge=", "-c", f"filter.{name}.process=",
        "-c", f"filter.{name}.clean=", "-c", f"filter.{name}.required=false")]


def _fetch(root: Path, repo: str, *commits: str) -> None:
    """Fetch exactly these commits over HTTPS with the user's ``gh`` login.

    ``gh`` hands the login to Git itself; Garuda neither reads nor keeps it.
    """
    gh = shutil.which("gh")
    if gh is None:
        raise WorktreeError("pull.gh_missing", "the GitHub CLI `gh` is not on PATH")
    argv = ["git", *snap.SANITIZED_CONFIG, "-c", "gc.auto=0", "-c", "maintenance.auto=false",
            "-c", "credential.helper=",
            "-c", f"credential.helper=!{shlex.quote(gh)} auth git-credential",
            "-C", str(root), "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
            "--no-recurse-submodules", "--no-prune", f"https://github.com/{repo}.git",
            *dict.fromkeys(commits)]
    # gh and the network need the user's environment; no GIT_* variable may steer Git.
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, **snap._env()}
    try:
        result = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, env=env,
                                timeout=FETCH_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise WorktreeError("pull.fetch_failed", f"fetching {repo} took over "
                            f"{FETCH_TIMEOUT // 60} minutes") from None
    if result.returncode != 0:
        said = " ".join(result.stderr.decode(errors="replace").split())[-500:]
        raise WorktreeError("pull.fetch_failed", f"cannot fetch {repo}: {said}")
