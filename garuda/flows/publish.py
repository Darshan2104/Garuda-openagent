"""Publish an approved worktree flow as a pull request and follow it (#1139).

Two commands a person runs for one flow; neither is ever a flow step:

- ``garuda flow publish FLOW_ID`` commits the flow's approved worktree tree on
  top of the commit the flow started from, pushes it to ``publish.remote`` as
  ``garuda/<flow id>`` (fast-forward only, never forced) and opens a pull
  request with the ``gh`` CLI the user is logged in to. Garuda stores no token.
- ``garuda flow follow FLOW_ID`` polls that pull request. A failing required
  check or a new comment from an allowed author starts a *round*: a new flow of
  the same name, task and checks in the same worktree, whose reviewed step's
  first attempt gets the check names, bounded log tails and comments as fenced,
  redacted data. Only a round that completes with a fresh approval (and fresh
  checks, for a checked flow) is pushed. Rounds are capped and each must change
  the tree; Garuda never merges a pull request.

Off unless the user-level ``settings.yaml`` has ``publish: {enabled: true}``;
it is read from the global settings file only, never from a project file.

**Binding.** Every push goes through :func:`approved_candidate`, which takes a
flow id and derives the tree itself: the flow completed, its review approved
the exact workspace version that is in the worktree now (and its checks
passed, for a checked flow). A push of anything else is refused.

Records live in ``<origin flow session>/publish/`` (``publish.json``,
``follow.json``): ids, commits, digests and stop codes, never log text,
comment bodies or credentials. A push is a guardrail on what Garuda publishes,
not a sandbox: the user's own git hooks and credential helper apply to it.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

SETTINGS_KEYS = ("publish", "follow")
_PUBLISH_FIELDS = ("enabled", "remote", "allowed_commenters")
_FOLLOW_FIELDS = ("max_rounds", "poll_sec")
DEFAULT_REMOTE = "origin"
DEFAULT_MAX_ROUNDS = 3
MAX_ROUNDS = (1, 10)
DEFAULT_POLL_SEC = 60
POLL_SEC = (10, 3600)
#: Bounds of the feedback a round's coder receives, in characters (after redaction).
LOG_TAIL = 4000
COMMENT_LIMIT = 2000
FEEDBACK_LIMIT = 16000
GH_TIMEOUT = 120
_ERROR_LIMIT = 300
#: The stop codes of ``garuda flow follow``: each is persisted, exits 2 and is
#: continued by running ``garuda flow follow`` again.
STOP_CODES = ("follow.max_rounds", "follow.no_change", "follow.round_stopped",
              "follow.head_changed", "follow.workspace_changed")
_REMOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")


class PublishError(Exception):
    """A refused publish or follow; ``code`` is stable."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    remote: str = DEFAULT_REMOTE
    #: GitHub logins whose comments may start a round; None: only the ``gh`` user.
    allowed_commenters: tuple[str, ...] | None = None
    max_rounds: int = DEFAULT_MAX_ROUNDS
    poll_sec: float = DEFAULT_POLL_SEC


def parse_settings(raw_publish, raw_follow) -> Settings:
    """Validate the global ``publish`` and ``follow`` entries; absent means off."""
    publish = {} if raw_publish is None else raw_publish
    follow = {} if raw_follow is None else raw_follow
    for name, value, fields in (("publish", publish, _PUBLISH_FIELDS),
                                ("follow", follow, _FOLLOW_FIELDS)):
        if not isinstance(value, dict):
            raise ValueError(f"{name} must be a mapping")
        unknown = sorted(str(k) for k in value if k not in fields)
        if unknown:
            raise ValueError(f"{name}: unknown key(s) {', '.join(unknown)}; "
                             f"use {', '.join(fields)}")
    enabled = publish.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("publish.enabled must be true or false")
    remote = publish.get("remote", DEFAULT_REMOTE)
    if not isinstance(remote, str) or not _REMOTE_NAME.fullmatch(remote):
        raise ValueError("publish.remote must be a git remote name")
    allowed = publish.get("allowed_commenters")
    if allowed is not None:
        if (not isinstance(allowed, list) or not allowed
                or not all(isinstance(a, str) and _LOGIN.fullmatch(a) for a in allowed)):
            raise ValueError("publish.allowed_commenters must be a non-empty list of "
                             "GitHub logins")
        allowed = tuple(allowed)
    rounds = follow.get("max_rounds", DEFAULT_MAX_ROUNDS)
    if type(rounds) is not int or not MAX_ROUNDS[0] <= rounds <= MAX_ROUNDS[1]:
        raise ValueError(f"follow.max_rounds must be an integer in {list(MAX_ROUNDS)}")
    poll = follow.get("poll_sec", DEFAULT_POLL_SEC)
    if (isinstance(poll, bool) or not isinstance(poll, (int, float))
            or not POLL_SEC[0] <= poll <= POLL_SEC[1]):
        raise ValueError(f"follow.poll_sec must be a number in {list(POLL_SEC)}")
    return Settings(enabled, remote, allowed, rounds, float(poll))


def _read_raw() -> tuple:
    """The global ``publish`` and ``follow`` values; a plain read outside the source capture."""
    import yaml

    from garuda.config.agent_home import global_settings_path

    path = Path(global_settings_path())
    if not path.is_file():
        return None, None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("global settings must be a mapping")
    return data.get("publish"), data.get("follow")


def load_settings() -> Settings:
    """The user's settings; an invalid entry is refused, never read as on."""
    try:
        return parse_settings(*_read_raw())
    except (OSError, ValueError) as exc:
        raise PublishError("publish.invalid_setting", _bounded(exc)) from None
    except Exception as exc:  # a YAML error
        raise PublishError("publish.invalid_setting", _bounded(exc)) from None


def require_enabled() -> Settings:
    """The settings, or ``publish.disabled`` before anything touches git or ``gh``."""
    settings = load_settings()
    if not settings.enabled:
        raise PublishError("publish.disabled",
                           "publishing is off; set `publish: {enabled: true}` in your user "
                           "settings.yaml (a project file cannot turn it on)")
    return settings


def _bounded(error) -> str:
    from garuda.context.redact import redact_text

    return redact_text(" ".join(str(error).split()))[0][:_ERROR_LIMIT]


# -- git and gh ---------------------------------------------------------------------------

def _git(repo, *args: str, check: bool = True) -> str:
    """Git with the user's own environment: their identity and credential helper.

    Only for writing the published commit, pinning it and pushing it; reads of
    the worktree go through the sanitized snapshot plumbing.
    """
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=GH_TIMEOUT,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if check and result.returncode != 0:
        raise PublishError("publish.git_failed",
                           f"git {' '.join(args[:2])}: {_bounded(result.stderr)}")
    return result.stdout.strip()


def _gh_run(args: list[str], *, cwd, timeout: float = GH_TIMEOUT) -> subprocess.CompletedProcess:
    """Run ``gh`` (argv, no shell) in ``cwd``. Garuda never reads its token."""
    executable = shutil.which("gh")
    if executable is None:
        raise PublishError("publish.gh_missing", "the GitHub CLI `gh` is not on PATH; install "
                           "it and run `gh auth login`")
    try:
        return subprocess.run([executable, *args], cwd=str(cwd), capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PublishError("publish.gh_failed", f"gh {' '.join(args[:2])} timed out") from None


def _gh_refused(args: list[str], result) -> PublishError:
    return PublishError("publish.gh_failed", f"gh {' '.join(args[:2])} exited "
                        f"{result.returncode}: {_bounded(result.stderr)}")


def gh(args: list[str], *, cwd, ok_codes=(0,)) -> str:
    """``gh``'s stdout; any other exit code is ``publish.gh_failed``."""
    result = _gh_run(args, cwd=cwd)
    if result.returncode not in ok_codes:
        raise _gh_refused(args, result)
    return result.stdout


def _gh_json(args: list[str], *, cwd, ok_codes=(0,)):
    out = gh(args, cwd=cwd, ok_codes=ok_codes)
    try:
        return json.loads(out or "null")
    except ValueError:
        raise PublishError("publish.gh_failed",
                           f"gh {' '.join(args[:2])} did not answer JSON") from None


_GITHUB_URL = re.compile(r"^(?:https://(?:[^@/]+@)?|ssh://git@|git@)([A-Za-z0-9.-]+)[:/]"
                         r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")


def _repo_of(url: str) -> str | None:
    """``HOST/OWNER/REPO`` of a GitHub-style remote URL; None lets gh infer it."""
    match = _GITHUB_URL.match(url)
    return "/".join(match.groups()) if match else None


def _repo_flag(record: dict) -> list[str]:
    return ["--repo", record["repo"]] if isinstance(record.get("repo"), str) else []


# -- the approved candidate ---------------------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    flow: str
    worktree: str
    source_repo: str
    tree: str
    workspace_version: str
    packet_digest: str
    step: str


def _valid_approval(approval) -> bool:
    from garuda.core.acceptance_request import is_digest

    if not isinstance(approval, dict) or approval.get("status") != "review_approved":
        return False
    digest = approval.get("packet_digest")
    if not isinstance(digest, str) or not digest.startswith("sha256:") or not is_digest(digest[7:]):
        return False
    history = approval.get("history")
    candidate = approval.get("candidate")
    return (isinstance(history, list) and bool(history) and isinstance(history[-1], dict)
            and history[-1].get("approved") is True
            and history[-1].get("packet_digest") == digest
            and isinstance(candidate, dict)
            and isinstance(candidate.get("workspace_version"), str))


def _worktree_of(store, flow_id: str, meta: dict) -> tuple[str, str, dict]:
    """``(worktree, source repo, origin meta)``: the origin's own worktree, or for a
    ``garuda flow follow`` round the origin's worktree it ran in."""
    link = meta.get("flow_follow")
    origin = meta
    if isinstance(link, dict) and isinstance(link.get("origin"), str):
        origin = store.load_meta(link["origin"])
    if origin.get("isolation") != "worktree" or not isinstance(origin.get("worktree"), str):
        raise PublishError("publish.not_worktree",
                           f"flow {flow_id} did not run in its own worktree; run it with "
                           "`--isolation worktree` to publish it")
    path = origin["worktree"]
    execution = origin.get("flow_execution_workspace")
    if origin is not meta and meta.get("workspace") != path:
        raise PublishError("publish.not_worktree", f"round {flow_id} did not run in its "
                           "origin flow's worktree")
    try:
        info = os.stat(path)
    except OSError:
        raise PublishError("publish.not_worktree", f"the flow's worktree {path} is gone") from None
    if (not isinstance(execution, dict)
            or execution.get("identity") != [info.st_dev, info.st_ino]):
        raise PublishError("publish.not_worktree", f"the flow's worktree {path} was replaced")
    return path, str(origin.get("source_repo")), origin


def _tree_and_version(worktree: str) -> tuple[str, str | None]:
    """The worktree's tree as a commit would hold it, and its workspace version."""
    from garuda.core.acceptance import fingerprint
    from garuda.workspace import snapshot_proto as snap

    before = fingerprint(worktree)
    try:
        tree = snap.capture(worktree, message="garuda publish candidate").tree
    except snap.SnapshotRefused as exc:
        raise PublishError("publish.candidate_changed", _bounded(exc)) from None
    if fingerprint(worktree) != before:
        raise PublishError("publish.candidate_changed", "the worktree changed while it was read")
    return tree, before


def approved_candidate(store, flow_id: str) -> Candidate:
    """The tree Garuda may push for ``flow_id``, re-derived from its records and worktree.

    Refused unless the flow completed, its review approved exactly the
    workspace version in the worktree now, and (for a checked flow) its checks
    passed. This is the only way to a tree that :func:`_push` publishes.
    """
    meta = store.load_meta(flow_id)
    if meta.get("kind") != "flow":
        raise PublishError("publish.not_approved", f"{flow_id} is not a flow session")
    worktree, repo, _origin = _worktree_of(store, flow_id, meta)
    if meta.get("flow_state") != "completed":
        raise PublishError("publish.not_approved",
                           f"flow {flow_id} is {meta.get('flow_state')}, not completed")
    policy = meta.get("publication_policy")
    if isinstance(policy, dict) and policy.get("kind") == "flow-verification":
        status = ((meta.get("state") or {}).get("verification") or {}).get("status")
        if status != "passed":
            raise PublishError("publish.unverified",
                               f"this checked flow's checks have not passed (verification: "
                               f"{status or 'unavailable'})")
    approvals = meta.get("review_approvals")
    valid = {step: a for step, a in (approvals or {}).items() if _valid_approval(a)} \
        if isinstance(approvals, dict) else {}
    if not valid:
        raise PublishError("publish.not_approved",
                           f"flow {flow_id} has no review approval; only a reviewed and "
                           "approved candidate is published")
    tree, version = _tree_and_version(worktree)
    match = next(((step, a) for step, a in valid.items()
                  if version is not None and a["candidate"]["workspace_version"] == version), None)
    if match is None:
        raise PublishError("publish.candidate_changed",
                           "the worktree is not the candidate the review approved; it changed "
                           "after the approval")
    step, approval = match
    return Candidate(flow_id, worktree, repo, tree, version, approval["packet_digest"], step)


# -- records ------------------------------------------------------------------------------

def _dir(store, origin: str) -> Path:
    path = Path(store.session_dir(origin)) / "publish"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise PublishError("publish.record_invalid", f"{path.name} is unreadable") from None
    if not isinstance(data, dict):
        raise PublishError("publish.record_invalid", f"{path.name} is not a mapping")
    return data


def _write(path: Path, data: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle, sort_keys=True, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


@contextlib.contextmanager
def _locked(store, origin: str):
    """One publish or follow per flow at a time."""
    handle = open(_dir(store, origin) / ".lock", "a")  # noqa: SIM115 - held for the block
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PublishError("publish.busy", f"another publish or follow of {origin} "
                               "is running") from None
        yield
    finally:
        handle.close()


def _now() -> str:
    import datetime as dt

    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# -- publish ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Plan:
    candidate: Candidate
    remote: str
    remote_url: str
    branch: str
    parent: str
    base: str
    files: list[str]


def plan(store, flow_id: str, settings: Settings, *, base: str | None = None) -> Plan:
    """What ``garuda flow publish`` would push, and where; nothing is written."""
    if _opened(_read(Path(store.session_dir(flow_id)) / "publish" / "publish.json")):
        raise PublishError("publish.already_published",
                           f"flow {flow_id} is already published; `garuda flow follow "
                           f"{flow_id}` follows its pull request")
    meta = store.load_meta(flow_id)
    if isinstance(meta.get("flow_follow"), dict):
        raise PublishError("publish.not_origin", f"{flow_id} is a follow round; `garuda flow "
                           "follow` publishes its rounds")
    candidate = approved_candidate(store, flow_id)
    parent = meta.get("source_head")
    if not isinstance(parent, str):
        raise PublishError("publish.not_worktree", "the flow recorded no starting commit")
    repo = candidate.source_repo
    remote_url = _git(repo, "remote", "get-url", settings.remote, check=False)
    if not remote_url:
        raise PublishError("publish.no_remote", f"the repository has no remote "
                           f"{settings.remote!r} (set publish.remote)")
    if base is None:
        base = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        if not base:
            raise PublishError("publish.no_base", "the checkout is on no branch; pass --base")
    files = _git(repo, "diff-tree", "-r", "--name-status", parent, candidate.tree).splitlines()
    if not files:
        raise PublishError("publish.no_change", "the approved tree is the commit the flow "
                           "started from; there is nothing to publish")
    return Plan(candidate, settings.remote, remote_url, f"garuda/{flow_id}", parent, base, files)


def _opened(record: dict | None) -> bool:
    """A publish record whose pull request was opened (not only pushed)."""
    return record is not None and isinstance(record.get("pr"), dict)


def describe(p: Plan) -> list[str]:
    """What will be pushed and where, line by line."""
    return [f"flow:     {p.candidate.flow} (review {p.candidate.packet_digest})",
            f"remote:   {p.remote} ({p.remote_url})",
            f"branch:   {p.branch} (new; pull request into {p.base})",
            f"parent:   {p.parent}",
            f"tree:     {p.candidate.tree}",
            f"files ({len(p.files)}):", *(f"  {line}" for line in p.files)]


def _commit(repo: str, tree: str, parent: str, flow_id: str, digest: str, round_: int) -> str:
    message = (f"garuda: flow {flow_id}" + (f" round {round_}" if round_ else "")
               + f"\n\ngaruda-flow: {flow_id}\ngaruda-review-packet: {digest}\n")
    result = subprocess.run(["git", "-C", repo, "commit-tree", tree, "-p", parent, "-m", message],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=GH_TIMEOUT, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if result.returncode != 0:
        code = ("publish.no_identity" if "identity" in result.stderr.lower()
                or "user.email" in result.stderr else "publish.git_failed")
        raise PublishError(code, f"git commit-tree: {_bounded(result.stderr)}")
    return result.stdout.strip()


def _push(store, origin: str, flow_id: str, *, expected_tree: str, parent: str,
          remote: str, round_: int) -> tuple[str, Candidate]:
    """Commit ``flow_id``'s approved tree on ``parent`` and push it to ``garuda/<origin>``.

    The tree is derived again here from the flow's own records: a candidate that
    changed since it was shown, or was never approved, is never pushed.
    """
    candidate = approved_candidate(store, flow_id)
    if candidate.tree != expected_tree:
        raise PublishError("publish.candidate_changed",
                           "the worktree changed after it was shown; nothing was pushed")
    commit = _commit(candidate.source_repo, candidate.tree, parent, flow_id,
                     candidate.packet_digest, round_)
    _git(candidate.source_repo, "update-ref", f"refs/garuda/publish/{origin}/{round_}", commit)
    # Fast-forward only: no `--force`, so a branch someone else moved is never overwritten.
    _git(candidate.source_repo, "push", "--quiet", remote,
         f"{commit}:refs/heads/garuda/{origin}")
    return commit, candidate


def publish(store, p: Plan, *, title: str | None = None) -> dict:
    """Push the planned commit and open its pull request; the record written."""
    flow_id = p.candidate.flow
    with _locked(store, flow_id):
        directory = _dir(store, flow_id)
        record = _read(directory / "publish.json")
        if _opened(record):
            raise PublishError("publish.already_published", f"flow {flow_id} is already published")
        repo = _repo_of(p.remote_url)
        repo_flag = _repo_flag({"repo": repo})
        resumed = record is not None
        if not resumed:
            commit, candidate = _push(store, flow_id, flow_id, expected_tree=p.candidate.tree,
                                      parent=p.parent, remote=p.remote, round_=0)
            # Recorded as soon as the branch exists: if gh fails below, the next
            # publish finishes this one instead of building a second commit.
            record = {"version": 1, "flow": flow_id, "remote": p.remote,
                      "remote_branch": p.branch, "base": p.base, "repo": repo, "pr": None,
                      "commit": commit, "tree": candidate.tree,
                      "packet_digest": candidate.packet_digest, "pushed_at": _now()}
            _write(directory / "publish.json", record)
        else:
            # An earlier publish pushed and then failed at gh: the same reviewed
            # commit, still the approved candidate, or nothing.
            candidate = approved_candidate(store, flow_id)
            if candidate.tree != p.candidate.tree or candidate.tree != record.get("tree"):
                raise PublishError("publish.candidate_changed",
                                   f"{p.branch} was pushed with an earlier approved tree and the "
                                   "worktree no longer holds it; nothing more was pushed")
            commit = record["commit"]
            _git(candidate.source_repo, "push", "--quiet", record["remote"],
                 f"{commit}:refs/heads/{record['remote_branch']}")
        view = _pr_of_branch(record, repo_flag, candidate.source_repo) if resumed else None
        if view is None:
            meta = store.load_meta(flow_id)
            name = (meta.get("flow") or {}).get("name") or "flow"
            url = gh(["pr", "create", *repo_flag, "--head", record["remote_branch"],
                      "--base", record["base"],
                      "--title", title or f"garuda: {name} flow {flow_id[:8]}",
                      "--body", (f"Published by `garuda flow publish` from flow `{flow_id}` "
                                 f"after its review approved this candidate "
                                 f"(review packet `{candidate.packet_digest}`).\n\n"
                                 "Garuda never merges this pull request.")],
                     cwd=candidate.source_repo).strip().splitlines()[-1:]
            url = url[0].strip() if url else ""
            view = _gh_json(["pr", "view", url or record["remote_branch"], *repo_flag, "--json",
                             "number,url,state,headRefOid"], cwd=candidate.source_repo)
        if not isinstance(view, dict) or type(view.get("number")) is not int:
            raise PublishError("publish.gh_failed", "gh did not report the pull request; the "
                               f"branch is pushed: run `garuda flow publish {flow_id}` again "
                               "to open it")
        record.update(pr={"number": view["number"], "url": view.get("url") or ""},
                      published_at=_now())
        _write(directory / "publish.json", record)
        _write(directory / "follow.json", {"version": 1, "rounds": [], "handled": [],
                                           "stop": None,
                                           "published": [{"round": 0, "flow": flow_id,
                                                          "commit": commit,
                                                          "tree": candidate.tree,
                                                          "packet_digest":
                                                              candidate.packet_digest}]})
        return record


def _pr_of_branch(record: dict, repo_flag: list[str], cwd) -> dict | None:
    """The open pull request an interrupted publish already opened for its branch."""
    result = _gh_run(["pr", "view", record["remote_branch"], *repo_flag, "--json",
                      "number,url,state,headRefOid"], cwd=cwd)
    if result.returncode != 0:
        return None  # no pull request for the branch yet: open one
    try:
        view = json.loads(result.stdout)
    except ValueError:
        return None
    if (isinstance(view, dict) and str(view.get("state") or "").upper() == "OPEN"
            and view.get("headRefOid") == record["commit"]):
        return view
    return None


# -- follow -------------------------------------------------------------------------------

@dataclass
class Trigger:
    key: str
    text: str


def _tail(text: str, limit: int) -> str:
    from garuda.context.redact import redact_text

    clean = redact_text(text[-limit * 2:])[0]
    return clean[-limit:]


#: What `gh pr checks` (2.105.0) prints on stderr, exiting 1, when a branch has no
#: checks: "no checks reported on the '%s' branch", or with ``--required``
#: "no required checks reported on the '%s' branch". Only that whole line is "no checks".
_NO_CHECKS = re.compile(r"no (?:required )?checks reported on the '[^\n]*' branch")


def _failed_checks(record: dict, head: str, cwd) -> list[Trigger]:
    number = str(record["pr"]["number"])
    args = ["pr", "checks", number, *_repo_flag(record), "--required", "--json",
            "name,state,bucket,link"]
    result = _gh_run(args, cwd=cwd)
    try:
        rows = json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        # `gh pr checks` exits 1 when a check failed and 8 while one is pending, with
        # the JSON list on stdout; with no list, only "no checks" is an answer. An auth
        # or network error is a failure, never read as "nothing failed".
        empty = not result.stdout.strip()
        if empty and (result.returncode == 0 or (
                result.returncode == 1 and _NO_CHECKS.fullmatch(result.stderr.strip()))):
            rows = []
        else:
            raise _gh_refused(args, result)
    found = []
    for row in rows:
        if not isinstance(row, dict) or row.get("bucket") != "fail":
            continue
        name = str(row.get("name") or "check")[:200]
        run = re.search(r"/actions/runs/(\d+)", str(row.get("link") or ""))
        if run:
            try:
                log = gh(["run", "view", run.group(1), *_repo_flag(record), "--log-failed"],
                         cwd=cwd)
            except PublishError as exc:
                log = f"(the log could not be read: {exc.code})"
        else:
            log = "(no log: not a GitHub Actions run)"
        found.append(Trigger(f"check:{head}:{name}",
                             f"Required check failed: {name}\n{_tail(log, LOG_TAIL)}"))
    return found


def _comments(record: dict, allowed: set[str], cwd) -> list[Trigger]:
    """New comments by an allowed author; anyone else's start nothing."""
    number = record["pr"]["number"]
    repo = record.get("repo")
    if isinstance(repo, str):  # HOST/OWNER/REPO: gh api takes the host apart
        host, owner_repo = repo.split("/", 1)
        base, extra = f"repos/{owner_repo}", ["--hostname", host]
    else:  # gh fills the placeholders from the checkout
        base, extra = "repos/{owner}/{repo}", []
    found = []
    for kind, endpoint in (("issue_comment", f"{base}/issues/{number}/comments"),
                           ("review_comment", f"{base}/pulls/{number}/comments"),
                           ("review", f"{base}/pulls/{number}/reviews")):
        # Every page (gh follows the Link headers); --slurp makes it one array of pages.
        pages = _gh_json(["api", *extra, "--paginate", "--slurp", endpoint + "?per_page=100"],
                         cwd=cwd)
        rows = [row for page in (pages if isinstance(pages, list) else [])
                for row in (page if isinstance(page, list) else [])]
        for row in rows:
            if not isinstance(row, dict):
                continue
            login = str(((row.get("user") or {}).get("login")) or "")
            body = row.get("body")
            if login.lower() not in allowed or not isinstance(body, str) or not body.strip():
                continue
            where = (f" on {row['path']}" + (f":{row['line']}" if row.get("line") else "")
                     if isinstance(row.get("path"), str) else "")
            found.append(Trigger(f"{kind}:{row.get('id')}",
                                 f"Comment by {login}{where}:\n{_tail(body, COMMENT_LIMIT)}"))
    return found


def feedback(triggers: list[Trigger]) -> str:
    """The round's feedback text, bounded as a whole (each part already redacted)."""
    text = "\n\n---\n\n".join(t.text for t in triggers)
    return text if len(text) <= FEEDBACK_LIMIT else text[:FEEDBACK_LIMIT] + "\n(cut short)"


class FollowStop(Exception):
    """``garuda flow follow`` stopped; running it again continues from the record."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


def _allowed(settings: Settings, cwd) -> set[str]:
    if settings.allowed_commenters is not None:
        return {a.lower() for a in settings.allowed_commenters}
    user = _gh_json(["api", "user"], cwd=cwd)
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not login:
        raise PublishError("publish.gh_failed", "gh did not report the logged-in user")
    return {login.lower()}


def follow(store, origin: str, settings: Settings, *, once: bool = False, run_round,
           say=print, sleep=time.sleep) -> int:
    """Follow ``origin``'s pull request until it is merged or closed, or a stop.

    ``run_round(name, task, worktree, checks, follow, started)`` runs one round
    flow to its end and calls ``started(flow_session)`` once it is admitted (the
    CLI runs it through the flow service, shared, in the origin's worktree).
    Returns 0 when the pull request is merged or closed (or ``once`` finds
    nothing); raises :class:`FollowStop` for a stop and :class:`PublishError`
    for a refusal.
    """
    with _locked(store, origin):
        directory = _dir(store, origin)
        record = _read(directory / "publish.json")
        if not _opened(record):
            raise PublishError("follow.not_published",
                               f"flow {origin} has no pull request yet; run `garuda flow "
                               f"publish {origin}` first (again, if it stopped after the push)")
        state = _read(directory / "follow.json") or {
            "version": 1, "rounds": [], "handled": [], "stop": None,
            "published": [{"round": 0, "flow": origin, "commit": record["commit"],
                           "tree": record["tree"], "packet_digest": record["packet_digest"]}]}
        meta = store.load_meta(origin)
        worktree, repo, _ = _worktree_of(store, origin, meta)

        def stop(code: str, message: str):
            state["stop"] = {"code": code, "at": _now()}
            _write(directory / "follow.json", state)
            return FollowStop(code, message + f"; `garuda flow follow {origin}` continues")

        def publish_round(entry: dict) -> None:
            last = state["published"][-1]
            try:
                candidate = approved_candidate(store, entry["flow"])
            except PublishError as exc:
                if _resumable(store.load_meta(entry["flow"])):
                    # Stays "started": once resumed to an approval, a later follow pushes it.
                    raise stop("follow.round_stopped",
                               f"round {entry['round']} (flow {entry['flow']}) has no "
                               f"publishable approval ({exc.code}); `garuda flow resume "
                               f"{entry['flow']}`, then follow again to publish it") from None
                # A rejected or otherwise finished round is never pushed. It is set
                # aside (its items stay handled) so the follow can go on.
                entry["status"] = "abandoned"
                raise stop("follow.round_stopped",
                           f"round {entry['round']} (flow {entry['flow']}) ended without a "
                           f"publishable approval ({exc.code}) and cannot be resumed; nothing "
                           f"was pushed. The worktree {worktree} may hold its unapproved "
                           "changes: a new round starts only once it matches the published "
                           f"commit {last['commit'][:12]} again") from None
            if candidate.tree == last["tree"]:
                entry["status"] = "no_change"
                raise stop("follow.no_change", f"round {entry['round']} changed nothing")
            commit, candidate = _push(store, origin, entry["flow"], expected_tree=candidate.tree,
                                      parent=last["commit"], remote=record["remote"],
                                      round_=entry["round"])
            entry.update(status="published", commit=commit)
            state["published"].append({"round": entry["round"], "flow": entry["flow"],
                                       "commit": commit, "tree": candidate.tree,
                                       "packet_digest": candidate.packet_digest})
            _write(directory / "follow.json", state)
            say(f"[garuda] round {entry['round']}: pushed {commit[:12]} to "
                f"{record['remote_branch']} (approved, review {candidate.packet_digest})")

        pending = next((r for r in state["rounds"] if r.get("status") == "started"), None)
        if pending is not None:  # a round from an earlier follow: publish it or stop again
            publish_round(pending)
        state["stop"] = None
        _write(directory / "follow.json", state)
        allowed = _allowed(settings, repo)
        while True:
            view = _gh_json(["pr", "view", str(record["pr"]["number"]), *_repo_flag(record),
                             "--json", "number,url,state,headRefOid"], cwd=repo)
            pr_state = str((view or {}).get("state") or "").upper()
            if pr_state in {"MERGED", "CLOSED"}:
                say(f"[garuda] pull request #{record['pr']['number']} is {pr_state.lower()}; "
                    "nothing left to follow")
                return 0
            last = state["published"][-1]
            head = (view or {}).get("headRefOid")
            if head != last["commit"]:
                raise stop("follow.head_changed",
                           f"the pull request's head {str(head)[:12]} is not the commit Garuda "
                           f"pushed ({last['commit'][:12]}); Garuda pushes only on top of its own")
            handled = set(state["handled"])
            triggers = [t for t in (_failed_checks(record, head, repo)
                                    + _comments(record, allowed, repo))
                        if t.key not in handled]
            if triggers:
                ran = sum(1 for r in state["rounds"] if r.get("flow"))
                if ran >= settings.max_rounds:
                    raise stop("follow.max_rounds",
                               f"{ran} round(s) ran, the cap "
                               f"(follow.max_rounds: {settings.max_rounds}); raise it to continue")
                tree, _version = _tree_and_version(worktree)
                if tree != last["tree"]:
                    raise stop("follow.workspace_changed",
                               f"the worktree {worktree} is no longer the published tree; "
                               "a round starts only from what was published. To restore it: "
                               f"`git -C {worktree} restore --source={last['commit']} --staged "
                               f"--worktree :/` then `git -C {worktree} clean -fd`")
                number = len(state["rounds"]) + 1
                entry = {"round": number, "flow": None, "status": "starting",
                         "triggers": [t.key for t in triggers], "started_at": _now()}
                state["rounds"].append(entry)
                _write(directory / "follow.json", state)

                def started(flow_session: str, entry=entry, triggers=triggers) -> None:
                    # Handled once the round exists and is recorded, not before.
                    entry.update(flow=flow_session, status="started")
                    state["handled"] = sorted(set(state["handled"]) | {t.key for t in triggers})
                    _write(directory / "follow.json", state)

                say(f"[garuda] round {number}: {len(triggers)} new item(s) on pull request "
                    f"#{record['pr']['number']}; starting a round")
                try:
                    run_round(meta["flow"]["name"], meta["task"], worktree,
                              _origin_checks(store, origin, meta),
                              {"origin": origin, "round": number, "feedback": feedback(triggers)},
                              started)
                except Exception as exc:  # noqa: BLE001 - recorded as the round's stop
                    if entry["flow"] is None:
                        entry["status"] = "refused"
                        raise stop("follow.round_stopped",
                                   f"round {number} did not start: {_bounded(exc)}") from None
                if entry["flow"] is None:
                    entry["status"] = "refused"
                    raise stop("follow.round_stopped", f"round {number} did not start")
                publish_round(entry)
                if once:
                    return 0
                continue
            if once:
                say("[garuda] nothing new on the pull request")
                return 0
            sleep(settings.poll_sec)


def _resumable(meta: dict) -> bool:
    """A round flow ``garuda flow resume`` may still bring to an approval.

    A round runs from the CLI, so ``garuda flow resume`` (never the dashboard's
    owned resume) continues it, by the kind of flow (as
    :func:`garuda.flows.engine.owned_resume_check` states the CLI's rules):

    - checked (``flow-verification``): a settled stop with its resume checkpoint
      (the engine records one only for a stop in ``RESUMABLE_CHECKED_STOPS`` or the
      stopped step's settled refusal, before its checks began), a crashed step
      (``flow.owner_lost``) or an interrupted check phase;
    - without checks: a stop in ``RESUMABLE_CHECKED_STOPS``, the stopped step's
      settled refusal, or any interruption (with or without a stop code).

    One still recorded ``running`` stays started for a later follow.
    """
    from garuda.flows.crash import OWNER_LOST
    from garuda.flows.engine import RESUMABLE_CHECKED_STOPS

    state = meta.get("flow_state")
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    if state == "running":
        return True
    policy = meta.get("publication_policy")
    if isinstance(policy, dict) and policy.get("kind") == "flow-verification":
        return ((state == "stopped" and isinstance(meta.get("flow_resume_checkpoint"), dict))
                or (state == "interrupted"
                    and (stop.get("code") == OWNER_LOST
                         or meta.get("flow_verification_phase") is not None)))
    return state == "interrupted" or (state == "stopped" and (
        stop.get("code") in RESUMABLE_CHECKED_STOPS or stop.get("refused") is True))


def _origin_checks(store, origin: str, meta: dict) -> tuple[str, ...] | None:
    """The CLI checks a checked origin flow ran under; None for an unchecked flow."""
    policy = meta.get("publication_policy")
    if not (isinstance(policy, dict) and policy.get("kind") == "flow-verification"):
        return None
    from garuda.flows.verification_records import FlowVerificationRecords

    try:
        request = FlowVerificationRecords(store.session_dir(origin), origin).saved_request(meta)
        return tuple(request["checks"])
    except Exception:
        raise PublishError("follow.checks_unavailable",
                           "the checked flow's original checks cannot be read; a round never "
                           "runs without them") from None
