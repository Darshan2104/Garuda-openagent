"""What ``garuda triggers`` and ``garuda doctor`` show. Reads only; starts nothing."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from garuda.runtime import strict_store as ss
from garuda.runtime.user_timer import SETTINGS
from garuda.triggers import dispatch, tick, timer
from garuda.triggers.settings import Trigger, TriggerSettingsError, load, project_block
from garuda.triggers.store import ACTIVE, ENDED, TriggerStore, active

#: No tick for this long, while the computer is awake, means the timer is not running.
STALE_SEC = 600
_PUBLIC = ("id", "key", "source", "summary", "state", "code", "reason", "flow", "flow_session",
           "received_at", "started_at", "ended_at")


def event(row: dict) -> dict:
    """One event for people and JSON: never its data, token or process."""
    return {name: row.get(name) for name in _PUBLIC}


def current(store: TriggerStore, name: str, now: float) -> dict:
    """The record with what a dead process left behind settled in this copy only."""
    document = store.read(name)
    dispatch.settle(document, now)
    return document


def history(store: TriggerStore, name: str, now: float) -> list[dict]:
    """Newest first."""
    return [event(row) for row in reversed(current(store, name, now)["events"])]


def _trigger_row(store: TriggerStore, name: str, trigger: Trigger | None, now: float,
                 on: bool) -> dict:
    row = {"name": name, "configured": trigger is not None,
           "when": trigger.source.describe(trigger.spec) if trigger else None,
           "flow": trigger.flow if trigger else None,
           "workspace": trigger.workspace if trigger else None}
    try:
        document = current(store, name, now)
    except ss.StorageError as exc:
        return {**row, "error": str(exc), "paused": None, "failures": None, "note": None,
                "next_run": None, "active": [], "last": None}
    # The last run that ended, else the last event skipped.
    over = [r for r in document["events"] if r["state"] not in ACTIVE]
    last = ([r for r in over if r["state"] in ENDED] or over)[-1:]
    due = (trigger.source.next_run(trigger.spec, document["source_state"], now)
           if trigger and on and document["paused"] is None else None)
    return {**row, "error": None, "paused": document["paused"], "failures": document["failures"],
            "note": document["note"], "next_run": due,
            "active": [event(r) for r in active(document)],
            "last": event(last[0]) if last else None}


def timer_view(root: Path, now: float) -> dict:
    """Whether the timer is on, installed and really ticking."""
    if not (Path(root) / SETTINGS).exists():
        return {"enabled": False, "installed": False, "reason": None, "backend": None, "health": None}
    try:
        status = timer.TIMER.status(Path(root))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, ss.StorageError) as exc:
        return {"enabled": None, "installed": None, "reason": f"cannot be read: {exc}",
                "backend": None, "health": None}
    try:
        health = tick.read_health(root)
    except ss.CorruptRecord:
        health = None
    return {"enabled": status.get("enabled") is True, "installed": status["installed"],
            "reason": status["reason"], "backend": status.get("backend", "cron"), "health": health}


def overview(root: Path, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    store, found = TriggerStore(root), timer_view(root, now)
    try:
        configured, problem = load(), None
    except TriggerSettingsError as exc:
        configured, problem = {}, str(exc)
    rows = [_trigger_row(store, name, configured.get(name), now, found["enabled"] is True)
            for name in [*configured, *(n for n in store.names() if n not in configured)]]
    return {"root": str(root), "timer": found, "settings_error": problem, "triggers": rows}


def diagnostics(workspace, root: Path, now: float | None = None) -> list:
    """The ``garuda doctor`` lines (a bad block is reported with the other settings)."""
    from garuda.diagnostics import diagnostic

    now = time.time() if now is None else now
    out = []
    if (path := project_block(workspace)) is not None:
        out.append(diagnostic("triggers.project_file", f"{path} has a `triggers` block; a project "
                              "file cannot create a trigger, so it is not used", level="error",
                              file=path))
    view = overview(root, now)
    found, health = view["timer"], view["timer"]["health"] or {}
    mine = [row for row in view["triggers"] if row["configured"]]
    if found["enabled"] is None or (found["enabled"] and not found["installed"]):
        out.append(diagnostic("triggers.timer_broken", f"triggers: the timer is not installed as "
                              f"it should be: {found['reason']}", level="error"))
    elif not found["enabled"]:
        out.append(diagnostic("triggers.off", f"triggers: off; {len(mine)} in your settings"
                              if mine else "triggers: none"))
        return out
    else:
        started = health.get("started_at")
        age = now - started if isinstance(started, (int, float)) else None
        if age is None or age > STALE_SEC:
            seen = "no tick has run yet" if age is None else f"the last tick was {int(age // 60)} min ago"
            out.append(diagnostic("triggers.tick_stale", f"triggers: the {found['backend']} timer is "
                                  f"installed, but {seen}", level="warning"))
        else:
            out.append(diagnostic("triggers.ok", f"triggers: on ({found['backend']}), "
                                  f"{len(mine)} in your settings; last tick {int(max(age, 0))} s ago"))
    for problem in health.get("problems") or []:
        out.append(diagnostic("triggers.tick_problem", f"triggers: last tick: {problem}",
                              level="warning"))
    for row in view["triggers"]:
        reason = (row["error"] or (row["paused"] or {}).get("by") == "failures" and
                  f"paused itself: {row['paused']['reason']}"
                  or (row["last"] or {}).get("state") == "uncertain" and
                  f"it cannot be told how run {row['last']['id']} ended")
        if reason:
            out.append(diagnostic("triggers.attention", f"trigger {row['name']}: {reason}",
                                  level="warning", name=row["name"]))
    return out
