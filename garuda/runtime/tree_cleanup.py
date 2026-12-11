"""Stop the leftover processes of a step (``runtime.tree_cleanup``, #1055).

A cleanup guardrail, not proof and not confinement. When the global
``settings.yaml`` sets ``runtime.tree_cleanup: true``, closing an ACP step
first walks the descendants of the recorded harness root by parent pid, so a
descendant that started its own session (a dev server, a file watcher) is
found even though it left the harness's process group:

1. freeze: SIGSTOP every process found, re-reading the tree a bounded number
   of times until a pass finds nothing new, so nothing new can spawn;
2. kill: SIGKILL each frozen descendant outside the owned process group (the
   group keeps its existing SIGTERM/SIGKILL/verify close path), re-reading its
   identity just before the signal;
3. confirm: poll within a short limit until each killed process is gone.

Every process is identified by pid plus start time
(:func:`garuda.runtime.recovery._process_identity`). A pid whose identity
changed (reused by another process) is never signalled; a process whose
identity cannot be read is never signalled and never counted as gone. Both,
and anything still alive after the confirm limit, are reported.

Checked-flow closure and crash continuation do not rely on this: they still
require the Linux subreaper evidence or quarantine. With the setting off or
absent nothing here runs. Not covered (documented as deferred): a descendant
already reparented away from the tree before the step ended, and processes
inside a Docker-confined step.
"""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SETTINGS_KEY = "runtime"
_KEYS = frozenset({"tree_cleanup"})
PASSES = 3
CONFIRM_TIMEOUT = 2.0
POLL_INTERVAL = 0.05
_PS_CANDIDATES = ("/bin/ps", "/usr/bin/ps")
_SESSION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

Row = tuple[int, int, int, str]  # pid, ppid, pgid, stat


def parse_settings(value: object) -> bool:
    """``runtime.tree_cleanup`` from the ``runtime`` value of the global settings.

    Absent means off. A non-mapping ``runtime``, an unknown key under it, or a
    non-boolean ``tree_cleanup`` raises ``ValueError``.
    """
    if value is None:
        return False
    if not isinstance(value, Mapping):
        raise ValueError("runtime must be a mapping")
    unknown = sorted(str(k) for k in value if k not in _KEYS)
    if unknown:
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; only tree_cleanup is supported")
    flag = value.get("tree_cleanup", False)
    if not isinstance(flag, bool):
        raise ValueError("tree_cleanup must be true or false")
    return flag


def enabled(settings: Mapping[str, Any] | None = None) -> bool:
    """Whether the global settings turn tree cleanup on; an unreadable or
    invalid setting means off (``garuda doctor`` reports ``settings.invalid``)."""
    try:
        if settings is None:
            from garuda.acp.catalog import load_trusted_runtime_settings

            settings = load_trusted_runtime_settings()
        return parse_settings(settings.get(SETTINGS_KEY))
    except Exception:
        return False


# -- process table -------------------------------------------------------------


def process_table() -> list[Row]:
    """One ``ps`` snapshot of every process; raises when it cannot be read."""
    ps = next((path for path in _PS_CANDIDATES if os.path.exists(path)), None)
    if ps is None:
        raise OSError("ps is unavailable")
    result = subprocess.run(
        [ps, "-Ao", "pid=,ppid=,pgid=,stat="],
        capture_output=True, text=True, timeout=2.0,
        env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
    )
    if result.returncode != 0:
        raise OSError(f"ps exited {result.returncode}")
    rows: list[Row] = []
    for line in result.stdout.splitlines():
        fields = line.split(None, 3)
        if not fields:
            continue
        if len(fields) != 4:
            raise ValueError("cannot parse process table")
        rows.append((int(fields[0]), int(fields[1]), int(fields[2]), fields[3]))
    return rows


def descendants(table: Iterable[Row], roots: Iterable[int]) -> set[int]:
    """Live, non-zombie processes reachable from ``roots`` by parent pid.

    The roots themselves are included when live. Garuda's own pid and process
    group, and pids 0 and 1, are never part of the answer.
    """
    rows = list(table)
    children: dict[int, list[int]] = {}
    live: set[int] = set()
    excluded_groups = {os.getpgrp()}
    for pid, ppid, pgid, stat in rows:
        children.setdefault(ppid, []).append(pid)
        if not stat.startswith("Z") and pid > 1 and pid != os.getpid() \
                and pgid not in excluded_groups:
            live.add(pid)
    seen: set[int] = set()
    stack = [pid for pid in roots if pid > 1]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        stack.extend(children.get(pid, ()))
    return seen & live


# -- stop ------------------------------------------------------------------------


def _default_identify(pid: int) -> str | None:
    from garuda.runtime.recovery import _process_identity

    return _process_identity(pid)


def stop_tree(
    root_pid: int,
    root_identity: str,
    process_group: int,
    *,
    identify: Callable[[int], str | None] = _default_identify,
    kill: Callable[[int, int], None] = os.kill,
    table: Callable[[], list[Row]] = process_table,
    passes: int = PASSES,
    confirm_timeout: float = CONFIRM_TIMEOUT,
    poll: float = POLL_INTERVAL,
) -> dict[str, Any]:
    """Freeze, kill and confirm the descendants of one harness root.

    Members of ``process_group`` are frozen but left for the caller's own
    group close path. Never raises: a failure becomes ``error`` in the report.
    """
    from garuda.runtime.recovery import same_process

    report: dict[str, Any] = {
        "version": 1, "root": root_pid, "stopped": [], "survivors": [],
        "unreadable": [], "reused": [], "settled": True, "error": None,
    }
    recorded: dict[int, str] = {}
    groups: dict[int, int] = {}
    unreadable: set[int] = set()
    left: set[int] = set()  # owned-group members whose identity could not be read

    def note_unreadable(pid: int) -> None:
        if pid not in unreadable:
            unreadable.add(pid)
            report["unreadable"].append(pid)
            report["survivors"].append({"pid": pid, "identity": None, "reason": "unreadable"})

    def signal_pid(pid: int, sig: int) -> bool:
        try:
            kill(pid, sig)
        except ProcessLookupError:
            return False
        except OSError as exc:
            logger.debug("tree cleanup could not signal %s: %s", pid, exc)
            return False
        return True

    try:
        # The roots are the recorded leader and its process group, but only
        # while the leader pid still names the recorded process or nothing at
        # all, read on both sides of the table snapshot. A live leader with
        # another identity means the pid (and so possibly the group id) was
        # reused: then nothing is signalled. A gone leader leaves the group id
        # ours while any member lives, since POSIX never reuses a live group id.
        try:
            before = identify(root_pid)
            rows = table()
            after = identify(root_pid)
        except Exception as exc:
            report["error"] = f"harness root unreadable: {type(exc).__name__}: {exc}"
            return report
        for seen in (before, after):
            if seen is not None and not same_process(root_identity, seen):
                report["reused"].append(root_pid)
                report["error"] = "harness root pid names another process; nothing signalled"
                return report
        roots = {pid for pid, _, pgid, stat in rows
                 if pgid == process_group and not stat.startswith("Z")}
        if after is not None:
            roots.add(root_pid)
        # Freeze: re-read the tree until a pass finds nothing new.
        settled = False
        for _ in range(max(1, passes)):
            rows = table()
            group_of = {pid: pgid for pid, _, pgid, _ in rows}
            new = [pid for pid in sorted(descendants(rows, roots))
                   if pid not in recorded and pid not in unreadable and pid not in left]
            if not new:
                settled = True
                break
            for pid in new:
                try:
                    identity = identify(pid)
                except Exception:
                    if group_of.get(pid) == process_group:
                        # Not signalled here; the owned group's own close path
                        # kills it and fails the close if it survives.
                        left.add(pid)
                    else:
                        note_unreadable(pid)
                    continue
                if identity is None:
                    continue  # already gone
                recorded[pid] = identity
                groups[pid] = group_of.get(pid, -1)
                signal_pid(pid, signal.SIGSTOP)
            roots |= set(recorded)
        report["settled"] = settled
        # Kill: only out-of-group descendants, only while still the same process.
        killed: dict[int, str] = {}
        for pid, identity in recorded.items():
            if groups[pid] == process_group:
                continue
            try:
                current = identify(pid)
            except Exception:
                note_unreadable(pid)
                continue
            if current is None:
                report["stopped"].append(pid)
                continue
            if not same_process(identity, current):
                report["reused"].append(pid)
                continue
            signal_pid(pid, signal.SIGKILL)
            killed[pid] = identity
        # Confirm within a short limit; unreadable is never counted as gone.
        deadline = time.monotonic() + max(0.0, confirm_timeout)
        pending = dict(killed)
        while pending:
            for pid, identity in list(pending.items()):
                try:
                    current = identify(pid)
                except Exception:
                    continue
                if current is None or not same_process(identity, current) or _zombie(pid):
                    report["stopped"].append(pid)
                    del pending[pid]
            if not pending or time.monotonic() >= deadline:
                break
            time.sleep(poll)
        for pid, identity in pending.items():
            report["survivors"].append({"pid": pid, "identity": identity, "reason": "alive"})
    except Exception as exc:  # a guardrail never breaks the close path
        report["error"] = f"{type(exc).__name__}: {exc}"
    report["stopped"].sort()
    return report


def _zombie(pid: int) -> bool:
    from garuda.runtime.recovery import _is_zombie

    return _is_zombie(pid)


def notable(report: Mapping[str, Any] | None) -> bool:
    """Whether a report found anything worth recording on the receipt."""
    return bool(report) and bool(
        report.get("stopped") or report.get("survivors") or report.get("reused")
        or not report.get("settled", True) or report.get("error"))


# -- survivor records for `garuda doctor` ----------------------------------------


def records_root() -> Path:
    """Beside the global settings file, like the capacity records."""
    from garuda.config.agent_home import global_settings_path

    return global_settings_path().expanduser().parent / "tree-cleanup"


def _still_there(item: Mapping[str, Any], identify: Callable[[int], str | None]) -> bool:
    """Whether a recorded survivor may still run; unsure means yes."""
    from garuda.runtime.recovery import _process_live, same_process

    pid, recorded = item.get("pid"), item.get("identity")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return False
    try:
        if not recorded:
            return _process_live(pid) is not False
        current = identify(pid)
    except Exception:
        return True
    return current is not None and same_process(recorded, current)


def record_survivors(session_id: str, report: Mapping[str, Any], *,
                     identify: Callable[[int], str | None] = _default_identify) -> None:
    """Keep one owner-only record per session listing its survivors.

    The session's earlier survivors that may still run are kept beside the
    new ones (a session can close its agent more than once); the record is
    removed once none is left.
    """
    if not _SESSION_NAME.match(session_id or ""):
        return
    root = records_root()
    path = root / f"{session_id}.json"
    earlier: list = []
    try:
        old = json.loads(path.read_text())
        if isinstance(old, dict) and isinstance(old.get("survivors"), list):
            earlier = [item for item in old["survivors"] if isinstance(item, dict)]
    except (OSError, ValueError):
        pass
    survivors: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    for item in [*earlier, *(report.get("survivors") or ())]:
        key = (item.get("pid"), item.get("identity"))
        if key in seen or not _still_there(item, identify):
            continue
        seen.add(key)
        survivors.append(dict(item))
    if not survivors:
        path.unlink(missing_ok=True)
        return
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps({"version": 1, "session_id": session_id, "survivors": survivors})
    tmp = root / f".{session_id}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(data)
    os.replace(tmp, path)


def load_survivors() -> tuple[list[dict[str, Any]], list[str]]:
    """Every recorded survivor, each with its ``session_id``, and the names of
    records that could not be read (one bad record never hides the others)."""
    root = records_root()
    if not root.is_dir():
        return [], []
    out: list[dict[str, Any]] = []
    bad: list[str] = []
    for path in sorted(root.glob("*.json")):
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict) or record.get("version") != 1 \
                    or not isinstance(record.get("survivors"), list):
                raise ValueError("unsupported record")
            items = [{**item, "session_id": record.get("session_id", path.stem)}
                     for item in record["survivors"] if isinstance(item, dict)]
        except (OSError, ValueError):
            bad.append(path.name)
            continue
        out += items
    return out, bad
