"""Let a harness refresh its own login, safely: before a session locked to its copy starts
(#1190), and before its login is checked (#1257).

Inside the lock of :mod:`garuda.runtime.copy_confinement` the harness login is
read-only, so a session whose login has expired cannot refresh it and fails. Before
each such session :func:`refresh` runs, outside the lock, the harness's own command
from ``login_refresh.json`` beside this module. Garuda never reads or writes a login:
the harness decides whether it is near expiry, refreshes it under its own lock and
saves it itself.

- ``claude``: ``claude -p /usage``, a local command that asks the usage endpoint and
  no model. Claude Code first refreshes a login that has expired or has under five
  minutes left (nothing is sent to the token endpoint otherwise), under the lock its
  parallel sessions share, and *waits* until the new login is saved. ``claude auth
  status`` is not used: it starts the same refresh but exits after at most about eight
  seconds without waiting, which loses the login when the answer is slower. A Claude
  Code that did not know the command would send it to a model as text, hence the
  minimum version and a model name that does not exist.
- ``codex``: no command. Its refresh is not under a lock other processes share, so two
  can spend the same rotating login; only its save is locked. It stays read-only.

**Never killed.** A login refresh that is stopped between the token endpoint's answer
and the save loses the login. So the command runs in its own session (a Ctrl-C of the
flow does not reach it), and past :data:`TIMEOUT_SEC` Garuda stops waiting but leaves
it running, and starts no second one beside it.

**One at a time.** Sessions that start together share one run, and one that finished
under :data:`REUSE_SEC` ago is not repeated. Other Garuda processes are kept apart by
the harness's own lock.

**Login checks.** ``claude auth status`` is also Garuda's login check, so a check could
lose the login. :func:`before_status` runs the command above first. Its answer already
says whether a subscription login is in use, and then the status command is not run at
all: with 5 minutes and a few seconds left the first command refreshes nothing, and a
status command soon after it would. The status command runs only just after an answer
without such a login (logged out, or an API key: nothing to refresh). When the command
did not finish, failed or is too old, the login state is unknown, never logged out.

Best effort: a refresh that fails never stops a session from starting. If the login
really has expired the session fails at once, and :func:`expired` and :func:`message`
turn that into :data:`EXPIRED`, naming the command to run.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

#: The cause of a locked session that failed because its harness login has expired.
EXPIRED = "harness.login_expired"
#: How long a session waits for the command. The harness bounds its own token request
#: (Claude Code: 30 seconds, after up to about 20 waiting for its lock).
TIMEOUT_SEC = 120.0
#: A finished run is good for this long; well under the harness's own refresh margin.
REUSE_SEC = 60.0
_POLL_SEC = 0.1
_MAX_OUTPUT = 64 * 1024
_REFUSED = re.compile(
    r"authentication required|login required|not logged in|login expired|session expired"
    r"|access token has expired|failed to authenticate", re.IGNORECASE)

#: Per harness (runtime id): the login command to name, and, when it has a safe one,
#: the command that refreshes a login near expiry, with the status command it must run
#: before (``status_argv``) and what its answer says about the login. Shipped data, as in
#: ``garuda/runtime/harness_state.json``.
HARNESSES: dict[str, dict] = json.loads(
    Path(__file__).with_name("login_refresh.json").read_text(encoding="utf-8"))


@dataclass
class _Run:
    started: float
    process: subprocess.Popen | None = None
    directory: str | None = None
    finished: float | None = None
    #: Why the login may not have been refreshed; None when the command answered.
    problem: str | None = None
    #: Whether the answer shows a subscription login; None when it does not say.
    logged_in: bool | None = None
    #: The login changed since it started (:func:`forget`): its answer is not reused.
    stale: bool = False


_RUNS: dict[str, _Run] = {}
_LOCK = threading.Lock()


def _settle(run: _Run, entry: dict) -> bool:
    """Whether ``run`` has finished; reads its answer (never kept) the first time."""
    if run.finished is not None:
        return True
    code = run.process.poll()
    if code is None:
        return False
    try:
        with open(Path(run.directory) / "out", "rb") as handle:
            output = handle.read(_MAX_OUTPUT).decode(errors="replace")
    except OSError:
        output = ""
    if code != 0:
        run.problem = f"`{entry['argv'][0]}` exited {code}"
    elif not re.search(entry["done_pattern"], output):
        run.problem = f"`{entry['argv'][0]}` gave an answer Garuda does not know"
    if run.problem is None:
        run.logged_in = re.search(entry.get("logged_in_pattern") or r"(?!)", output) is not None
    elif re.search(entry.get("no_login_pattern") or r"(?!)", output):
        run.logged_in = False
    shutil.rmtree(run.directory, ignore_errors=True)
    run.finished = time.monotonic()
    return True


def _unusable(entry: dict) -> str | None:
    """Why the harness's command cannot be run here, or None."""
    from garuda.acp import catalog

    name = entry["argv"][0]
    output = catalog._run_probe(tuple(entry["version_argv"]), timeout=catalog.PROBE_TIMEOUT)
    match = re.search(entry["version_pattern"], output) if isinstance(output, str) else None
    if match is None:
        return f"`{name}` did not report its version"
    if [int(part) for part in match.groups()] < entry["min_version"]:
        needed = ".".join(map(str, entry["min_version"]))
        return f"`{name}` is older than {needed}"
    return None


def _begin(runtime_id: str, entry: dict, *, for_status: bool = False) -> _Run:
    """The run to wait for: the one in progress, a recent one, or a new one.

    ``for_status``: a finished run that showed no login is not reused, because the
    status command it allows must follow it at once."""
    from garuda.acp import catalog

    with _LOCK:
        run = _RUNS.get(runtime_id)
        if run is not None and (not _settle(run, entry)
                                or (time.monotonic() - run.finished < REUSE_SEC and not run.stale
                                    and not (for_status and run.logged_in is False))):
            return run
        run = _RUNS[runtime_id] = _Run(time.monotonic())
        run.problem = _unusable(entry)
        if run.problem is None:
            try:
                # An empty directory: no project settings, hooks or MCP servers apply.
                run.directory = tempfile.mkdtemp(prefix="garuda-login-")
                (Path(run.directory) / "cwd").mkdir()
                with open(Path(run.directory) / "out", "wb") as out:
                    run.process = subprocess.Popen(
                        entry["argv"], cwd=Path(run.directory) / "cwd", stdin=subprocess.DEVNULL,
                        stdout=out, stderr=subprocess.DEVNULL, env=catalog._minimal_env(),
                        start_new_session=True)
            except OSError as exc:
                run.problem = f"`{entry['argv'][0]}` could not be started ({type(exc).__name__})"
                if run.directory is not None:
                    shutil.rmtree(run.directory, ignore_errors=True)
        if run.process is None:
            run.finished = time.monotonic()
        return run


def _finished(run: _Run, entry: dict) -> bool:
    with _LOCK:
        return _settle(run, entry)


def _left_running(run: _Run, entry: dict, timeout: float) -> str:
    return (f"`{entry['argv'][0]}` did not finish within {timeout:g} seconds and "
            f"was left running (pid {run.process.pid})")


async def refresh(runtime_id: str | None) -> str | None:
    """Have the harness refresh its login if it is near expiry; None when its command
    answered or it has none, else why the login may not be fresh. Never raises (but
    for a cancellation, which leaves the command running)."""
    entry = HARNESSES.get(str(runtime_id or ""))
    if entry is None or "argv" not in entry:
        return None
    try:
        run = await asyncio.to_thread(_begin, runtime_id, entry)
        while not await asyncio.to_thread(_finished, run, entry):
            if time.monotonic() - run.started > TIMEOUT_SEC:
                return _left_running(run, entry, TIMEOUT_SEC)
            await asyncio.sleep(_POLL_SEC)
        return run.problem
    except Exception as exc:  # noqa: BLE001 - never a reason not to start the session
        return f"it could not be refreshed ({type(exc).__name__})"


@dataclass(frozen=True)
class Before:
    """What :func:`before_status` found: ``logged_in`` None means it cannot tell, and why."""

    logged_in: bool | None
    reason: str | None = None


def _status_entry(argv) -> tuple[str, dict] | None:
    """The run key and entry of the harness whose status command ``argv`` is, or None."""
    argv = list(argv)
    for runtime_id, entry in HARNESSES.items():
        status = entry.get("status_argv")
        if status and argv and os.path.basename(argv[0]) == status[0] \
                and argv[1:len(status)] == status[1:]:
            if argv[0] == status[0]:
                return runtime_id, entry
            # The same copy of the CLI the manifest names.
            return argv[0], {**entry, "argv": [argv[0], *entry["argv"][1:]],
                             "version_argv": [argv[0], *entry["version_argv"][1:]]}
    return None


def can_refresh(argv) -> bool:
    """Whether the status command ``argv`` may start a login refresh it does not wait for."""
    return _status_entry(argv) is not None


def before_status(argv, *, timeout: float) -> Before | None:
    """Finish any login refresh the status command ``argv`` could start. Blocking.

    None: ``argv`` cannot start one, run it. ``logged_in`` True: the harness said so, do
    not run ``argv``. False: nothing to refresh, run ``argv`` now. None: do not run it,
    the login state is unknown. After ``timeout`` it stops waiting and leaves the
    harness's command running; the next check reads its answer. Never raises."""
    found = _status_entry(argv)
    if found is None:
        return None
    key, entry = found
    try:
        while True:
            run = _begin(key, entry, for_status=True)
            while not _finished(run, entry):
                if time.monotonic() - run.started > timeout:
                    return Before(None, _left_running(run, entry, timeout))
                time.sleep(_POLL_SEC)
            if not run.stale:
                return Before(run.logged_in, run.problem if run.logged_in is None else None)
    except Exception as exc:  # noqa: BLE001 - a login check never breaks its caller
        return Before(None, f"it could not be refreshed ({type(exc).__name__})")


def forget(argv) -> None:
    """The login behind the status command ``argv`` may have changed (a login or logout just
    ran, or a person asked again): the next check asks the harness, not a recent answer."""
    found = _status_entry(argv)
    if found is not None:
        with _LOCK:
            if (run := _RUNS.get(found[0])) is not None:
                run.stale = True


def expired(cause: dict | None) -> bool:
    """Whether a failed session's recorded cause is the harness refusing its login."""
    return (isinstance(cause, dict) and cause.get("code") == "AcpRemoteError"
            and isinstance(cause.get("detail"), str)
            and _REFUSED.search(cause["detail"]) is not None)


def message(runtime_id: str | None, problem: str | None) -> str:
    """What happened and what to run."""
    login = (HARNESSES.get(str(runtime_id or "")) or {}).get("login")
    how = f"run `{login}`" if login else "log in with the harness's own command"
    tried = f" (refreshing it before the session: {problem})" if problem else ""
    return (f"the {runtime_id} login has expired or is logged out, and a session locked to its "
            f"copy cannot refresh it{tried}; {how}, then resume")
