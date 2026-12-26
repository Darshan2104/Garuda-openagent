"""One tick: ask each trigger's source what happened, claim it, start what is due.

The timer runs it every minute; one runs at a time, and a tick that finds another
running leaves at once. Two ticks at the same moment would still be safe (the
claim is what decides); the lock only saves work.

One trigger's trouble (a corrupt record, a source that fails) is recorded and the
others go on. A bad ``triggers:`` block starts nothing at all.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import time
from pathlib import Path

from garuda.runtime import strict_store as ss
from garuda.triggers import dispatch, event_text, notices, timer
from garuda.triggers.settings import TriggerSettingsError, load
from garuda.triggers.store import TriggerStore

HEALTH = "health.json"
#: The tick's own time limit; the timer starts a new one a minute later.
MAX_TICK_SEC = 900
_LOG_LIMIT = 1024 * 1024


def read_health(root: Path) -> dict | None:
    return ss.read_document(Path(root) / HEALTH, versions=(1,))


@contextlib.contextmanager
def _only_one(root: Path):
    """The tick lock without waiting; yields False when another tick holds it."""
    ss.ensure_private_dir(root)
    fd = os.open(root / "tick.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def _bound_log(root: Path) -> None:
    """Keep the tick log and one older file, each about 1 MiB."""
    log = root / timer.LOG
    with contextlib.suppress(OSError):
        if log.stat().st_size > _LOG_LIMIT:
            os.replace(log, log.with_name(log.name + ".1"))


def _one(store: TriggerStore, trigger, clock, start, lines: list[str]) -> None:
    ask, state = dispatch.prepare_poll(store, trigger, clock())
    failed = None
    if ask:
        now = clock()
        try:
            poll = trigger.source.poll(trigger.spec, state, now)
            claims = dispatch.record_poll(store, trigger, state, poll, now)
            lines += [f"{trigger.name}: event {c.id} {c.state}" for c in claims if c.new]
        except ss.StorageError:
            raise
        except Exception as exc:  # noqa: BLE001 - events claimed earlier still start
            failed = exc
    if (event := start(store, trigger, now=clock())) is not None:
        lines.append(f"{trigger.name}: started {event}")
    if failed is not None:
        raise failed


def run_tick(root: Path, *, clock=time.time, start=dispatch.start_next) -> dict:
    """``{outcome, lines, problems}``; outcome is ``busy``, ``disabled``, ``ok`` or ``attention``."""
    root = Path(root)
    if not timer.enabled(root):
        return {"outcome": "disabled", "lines": [], "problems": []}
    with _only_one(root) as alone:
        if not alone:
            return {"outcome": "busy", "lines": [], "problems": []}
        _bound_log(root)
        health = {"version": 1, "started_at": clock(), "finished_at": None, "outcome": None,
                  "problems": [], "told": _told(root)}
        ss.write_document(root / HEALTH, health)
        store = TriggerStore(root)
        lines, problems = [], []

        # What stops work until a person acts; each is told once, not every minute.
        blocked: dict[str, tuple[str | None, str, str]] = {}

        def attempt(name: str, action) -> None:
            try:
                action()
            except Exception as exc:  # noqa: BLE001 - one trigger never stops the others
                problems.append(f"{name}: {event_text.one_line(f'{type(exc).__name__}: {exc}')}")
                if isinstance(exc, ss.StorageError):
                    blocked[f"held:{name}"] = (name, notices.HELD, "triggers.record_unusable")

        try:
            configured, readable = load(), True
        except TriggerSettingsError as exc:
            configured, readable = {}, False
            problems.append(event_text.one_line(f"settings: {exc}"))
            blocked["settings:" + hashlib.sha256(problems[-1].encode()).hexdigest()[:16]] = (
                None, notices.SETTINGS_INVALID, "settings.invalid")
        for name, trigger in configured.items():
            attempt(name, lambda trigger=trigger: _one(store, trigger, clock, start, lines))
        for name in store.names():
            if name not in configured:
                # With bad settings nothing is known to be gone, so only follow what runs.
                attempt(name, lambda name=name: dispatch.abandon(store, name, clock(), gone=readable))
            if f"held:{name}" not in blocked:
                attempt(name, lambda name=name: notices.deliver(store, name))
        previous = health["told"]
        health.update(finished_at=clock(), outcome="attention" if problems else "ok",
                      problems=problems[:20], told=sorted(blocked))
        ss.write_document(root / HEALTH, health)  # before telling, so it is told once
        for key, (name, event, code) in blocked.items():
            if key not in previous:
                notices.send(name, {"event": event, "code": code})
        return {"outcome": health["outcome"], "lines": lines, "problems": problems}


def _told(root: Path) -> list[str]:
    try:
        told = (read_health(root) or {}).get("told")
    except ss.CorruptRecord:
        told = None  # only what the last tick said; this tick writes a new one
    return told if isinstance(told, list) else []
