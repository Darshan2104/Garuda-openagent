"""What every trigger shares: claim an event once, limit it, start it, settle it.

**At most one start per event.** The order is what makes a crash safe:

1. *Claim.* The event is written as ``queued`` (or ``skipped``) under the
   trigger's lock, together with the source's cursor. Before this write nothing
   happened, and the source finds the event again. After it, the key is known and
   the event is never claimed again.
2. *Intent.* The event becomes ``starting`` with a new token before any process
   is launched. A crash before this write leaves ``queued``: nothing was
   launched, so the next tick starts it.
3. *Take-over.* The launched process (:mod:`garuda.triggers.runner`) turns
   ``starting`` into ``running`` under the same lock, with its token, before it
   touches the flow. So an event still ``starting`` has no flow, whatever
   happened to its process: :func:`settle` may close it as ``start_failed``, and
   a process that comes later finds it closed and exits.
4. *End.* The process writes how the flow ended. If it dies first, its pid *and
   start identity* prove it gone, and the flow's own session says how it ended;
   when that does not say, the event is ``uncertain``. Nothing here ever moves an
   event back, so it is not started again.

The clock is only compared for the time a process may take to take over
(:data:`START_LIMIT_SEC`) and for the daily limit, never to decide whether an
event ran.

This module knows nothing about schedules or any other source.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from garuda.triggers import event_text, notices, timer
from garuda.triggers.settings import Trigger
from garuda.triggers.sources import Event, Poll
from garuda.triggers.store import TriggerStore, active, event_id, find, known

#: How long a launched process may take to take its event over.
START_LIMIT_SEC = 300
#: How long the starter watches for that, so a quick failure is reported at once.
WATCH_SEC = 20
MAX_FAILURES = 3
_DAY = 86400
_FAILED = ("stopped", "start_failed", "uncertain")
_MAX_KEY, _MAX_FACTS = 500, 4000


class Refused(Exception):
    """An event cannot be started now; ``code`` is stable."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Claim:
    id: str
    #: False when this key was seen before: nothing was recorded again.
    new: bool
    state: str


# -- claiming ----------------------------------------------------------------------------

def _row(trigger: Trigger, event: Event, now: float) -> dict:
    if (not isinstance(event.key, str) or not 0 < len(event.key) <= _MAX_KEY
            or len(json.dumps(event.facts)) > _MAX_FACTS):
        raise ValueError(f"source {trigger.source.name} made an event without a usable key or facts")
    return {
        "id": event_id(trigger.name, event.key), "key": event.key, "source": trigger.source.name,
        "summary": event_text.one_line(event.summary), "facts": event.facts,
        "data": event_text.clean(event.data) if event.data else None, "received_at": now,
        "state": "queued", "code": None, "reason": None, "flow": trigger.flow,
        "flow_session": None, "started_at": None, "ended_at": None,
    }


def _end(document: dict, row: dict, state: str, now: float, *, code: str | None = None,
         reason: str | None = None) -> None:
    """Close an event, count a failure and pause the trigger after too many."""
    row.update(state=state, code=code, reason=event_text.one_line(reason) if reason else None,
               ended_at=now)
    for private in ("data", "launch", "token", "owner", "sessions_root"):
        row.pop(private, None)
    if state == "completed":
        document["failures"] = 0
    if state not in _FAILED:
        return
    document["failures"] += 1
    if state == "start_failed":
        notices.add(document, notices.START_FAILED, code=code, row=row)
    elif state == "uncertain":
        notices.add(document, notices.UNCERTAIN, code=code, row=row)
    if document["failures"] >= MAX_FAILURES and document["paused"] is None:
        pause(document, now, by="failures",
              reason=f"{document['failures']} runs in a row failed; the last: {code or state}")
        notices.add(document, notices.PAUSED, code="triggers.failures", row=row)


def skip(document: dict, row: dict, now: float, code: str, reason: str) -> None:
    _end(document, row, "skipped", now, code=code, reason=reason)


def pause(document: dict, now: float, *, by: str, reason: str) -> None:
    document["paused"] = {"at": now, "by": by, "reason": reason}
    for row in active(document, "queued"):
        skip(document, row, now, "paused", "the trigger was paused before this started")


def reset(document: dict, trigger: Trigger | None, now: float, code: str, reason: str) -> None:
    """Start the source from now: what happened before, a queued event too, is not run."""
    for row in active(document, "queued"):
        skip(document, row, now, code, reason)
    document["source_state"] = trigger.source.baseline(trigger.spec, now) if trigger else None
    document["on_digest"] = trigger.on_digest if trigger else None
    document["note"] = None


def _follow_settings(document: dict, trigger: Trigger, now: float) -> None:
    """After an edit of ``on``, an event the old one found means nothing to the new one."""
    if document["on_digest"] != trigger.on_digest:
        reset(document, trigger, now, "changed", "the trigger's `on` changed before this started")


def _claim(document: dict, trigger: Trigger, event: Event, now: float) -> Claim:
    row = _row(trigger, event, now)
    if known(document, row["id"]):
        seen = find(document, row["id"])
        return Claim(row["id"], False, seen["state"] if seen else "seen")
    others = active(document)
    document["events"].append(row)
    document["other_ids"].append(row["id"])
    if event.refused is not None:
        skip(document, row, now, *event.refused)
    elif document["paused"] is not None:
        skip(document, row, now, "paused", "the trigger is paused")
    elif others and trigger.overlap == "skip":
        skip(document, row, now, "overlap", f"run {others[0]['id']} had not ended")
    elif len(others) > 1:  # queue_one: one runs and one waits
        skip(document, row, now, "overlap", "another event is already waiting for its turn")
    return Claim(row["id"], True, row["state"])


def accept(store: TriggerStore, trigger: Trigger, event: Event, *, now: float | None = None) -> Claim:
    """Store one pushed event, once. When this returns it is on disk.

    ``new`` is False for a repeat; ``id`` is then the first event's id. Follow a new
    ``queued`` event with :func:`start_next`; if the caller dies first, the next
    tick starts it.
    """
    now = time.time() if now is None else now
    _require_enabled(store.root)
    with store.edit(trigger.name) as document:
        settle(document, now)
        _follow_settings(document, trigger, now)
        return _claim(document, trigger, event, now)


def prepare_poll(store: TriggerStore, trigger: Trigger, now: float) -> tuple[bool, dict | None]:
    """Settle, note a changed ``on``, and return ``(ask the source, its state)``.

    A paused trigger's source is not asked.
    """
    with store.edit(trigger.name) as document:
        settle(document, now)
        absent = document["absent_since"]
        document["absent_since"] = None
        # A file caught half-saved loses a trigger for a moment; a trigger that was
        # really taken out and put back starts afresh.
        if absent is not None and not 0 <= now - absent <= 600:
            reset(document, trigger, now, "removed", "the trigger was taken out of the settings")
        _follow_settings(document, trigger, now)
        return document["paused"] is None, document["source_state"]


def record_poll(store: TriggerStore, trigger: Trigger, polled_from: dict | None, poll: Poll,
                now: float) -> list[Claim]:
    """Claim a poll's events and move the source's cursor, in one write.

    The poll ran without the lock. If the trigger was paused or its ``on`` changed
    meanwhile the poll is dropped; if another process moved the cursor, the events
    are still claimed (a repeat is no new event) and the newer cursor stays.
    """
    with store.edit(trigger.name) as document:
        settle(document, now)
        if document["on_digest"] != trigger.on_digest or document["paused"] is not None:
            return []
        claims = [_claim(document, trigger, event, now) for event in poll.events]
        if document["source_state"] == polled_from:
            document["source_state"] = poll.state
            document["note"] = event_text.one_line(poll.note) if poll.note else None
        return claims


def claim_manual(store: TriggerStore, trigger: Trigger, *, now: float | None = None) -> Claim:
    """``garuda triggers run``: a person's own event, refused rather than skipped."""
    now = time.time() if now is None else now
    if trigger.source.not_by_hand:
        raise Refused("triggers.needs_event", trigger.source.not_by_hand)
    _require_enabled(store.root)
    with store.edit(trigger.name) as document:
        settle(document, now)
        if document["paused"] is not None:
            raise Refused("triggers.paused", f"{trigger.name} is paused; `garuda triggers resume "
                          f"{trigger.name}` turns it on again")
        if busy := active(document):
            raise Refused("triggers.busy", f"run {busy[0]['id']} of {trigger.name} has not ended")
        _follow_settings(document, trigger, now)
        return _claim(document, trigger,
                      Event(f"manual:{uuid.uuid4()}", "started by hand"), now)


# -- starting ----------------------------------------------------------------------------

def _require_enabled(root: Path) -> None:
    if not timer.enabled(root):
        raise Refused("triggers.disabled", "triggers are off; `garuda triggers enable` turns "
                      "them on")


def _spawn(argv: list[str], log: Path, cwd: Path) -> subprocess.Popen:
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        # Its own session: neither the end of the tick nor of a terminal ends the flow.
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, cwd=cwd,
                                start_new_session=True, close_fds=True)
    finally:
        os.close(fd)


def start_next(store: TriggerStore, trigger: Trigger, *, now: float | None = None, spawn=_spawn,
               watch: float = WATCH_SEC) -> str | None:
    """Start the trigger's oldest queued event when nothing else of it runs.

    Returns the started event's id, or None. What runs is what ``trigger`` says now,
    frozen into the event, so a later edit of the settings cannot change it.
    """
    now = time.time() if now is None else now
    if not timer.enabled(store.root):
        return None
    with store.edit(trigger.name) as document:
        settle(document, now)
        if document["on_digest"] != trigger.on_digest:
            return None  # edited since the claim: the next tick settles it
        queued = active(document, "queued")
        if not queued or document["paused"] or active(document, "starting", "running"):
            return None
        row = queued[0]
        # A start "tomorrow" is from a clock that was wrong; it still counts for a day.
        document["starts"] = [at for at in document["starts"] if abs(now - at) < _DAY]
        if len(document["starts"]) >= trigger.daily_limit:
            skip(document, row, now, "daily_limit",
                 f"{trigger.daily_limit} runs were started in the last 24 hours")
            return None
        token = uuid.uuid4().hex
        row.update(state="starting", token=token, started_at=now, flow=trigger.flow, launch={
            "source": trigger.source.name, "on": trigger.raw, "flow": trigger.flow,
            "task": trigger.task, "workspace": trigger.workspace, "isolation": trigger.isolation})
        document["starts"].append(now)
        document["started_ids"].append(row["id"])
        event = row["id"]
    argv = [sys.executable, "-P", "-m", "garuda.triggers.runner", "--root", str(store.root),
            "--trigger", trigger.name, "--event", event, "--token", token]
    try:
        process = spawn(argv, store.log_path(trigger.name, event), store.directory(trigger.name))
    except OSError as exc:
        _not_taken(store, trigger.name, event, token, f"cannot start a process: {exc}")
        return event
    # Reaped here while this process lives; the tick ends long before most flows do.
    threading.Thread(target=process.wait, daemon=True).start()
    deadline = time.monotonic() + watch
    while time.monotonic() < deadline:
        code = process.poll()
        taken = find(store.read(trigger.name), event)
        if taken is None or taken["state"] != "starting":
            break
        if code is not None:
            _not_taken(store, trigger.name, event, token,
                       f"the flow process exited with {code} before it began")
            break
        time.sleep(0.1)
    return event


def _not_taken(store: TriggerStore, name: str, event: str, token: str, reason: str) -> None:
    """Close an event whose process never took it over. Under the lock it cannot any more."""
    with store.edit(name) as document:
        row = find(document, event)
        if _may_take(row, token):
            _end(document, row, "start_failed", time.time(), code="triggers.not_started",
                 reason=reason)


# -- the flow process's side ---------------------------------------------------------------

def _may_take(row: dict | None, token: str) -> bool:
    return row is not None and row["state"] == "starting" and row.get("token") == token


def take(store: TriggerStore, name: str, event: str, token: str, *,
         sessions_root: str | None = None) -> dict | None:
    """Take a ``starting`` event over for this process, or None: then run nothing.

    The one step that lets a flow begin. It succeeds once per event.
    """
    from garuda.runtime.ownership import current_owner

    owner = current_owner().to_dict()
    with store.edit(name) as document:
        row = find(document, event)
        if not _may_take(row, token):
            return None
        if owner["identity"] == "unknown":
            # Nobody could later tell this process from another with its pid.
            _end(document, row, "start_failed", time.time(), code="triggers.no_identity",
                 reason="the flow process cannot read its own start identity")
            return None
        if document["paused"] is not None or not timer.enabled(store.root):
            skip(document, row, time.time(), "paused", "turned off before this started")
            return None
        row.update(state="running", owner=owner, sessions_root=sessions_root)
        return json.loads(json.dumps(row))


def record_session(store: TriggerStore, name: str, event: str, token: str, session: str) -> None:
    with store.edit(name) as document:
        row = find(document, event)
        if row is not None and row["state"] == "running" and row.get("token") == token:
            row["flow_session"] = session


def finish(store: TriggerStore, name: str, event: str, token: str, *, state: str,
           code: str | None, reason: str | None, session: str | None) -> None:
    with store.edit(name) as document:
        row = find(document, event)
        if row is not None and row["state"] == "running" and row.get("token") == token:
            row["flow_session"] = session or row["flow_session"]
            _end(document, row, state, time.time(), code=code, reason=reason)


# -- settling ------------------------------------------------------------------------------

def settle(document: dict, now: float) -> None:
    """Close what a dead process left behind. Reads only; the caller saves."""
    from garuda.runtime.ownership import owner_liveness

    for row in active(document, "starting", "running"):
        if row["state"] == "starting":
            started = row.get("started_at")
            if not isinstance(started, (int, float)) or abs(now - started) > START_LIMIT_SEC:
                _end(document, row, "start_failed", now, code="triggers.not_started",
                     reason="the flow process did not begin in time")
        elif owner_liveness(row.get("owner") or {}) is False:
            state, code = flow_result(row.get("flow_session"), row.get("sessions_root"))
            _end(document, row, state, now, code=code, reason=(
                "the flow process ended without saying how the flow went"
                if state == "uncertain" else None))


def flow_result(session: str | None, sessions_root: str | None) -> tuple[str, str | None]:
    """How a flow whose process is gone ended, from its own session."""
    from garuda.core.sessions import SessionStore

    if not session or not sessions_root:
        return "uncertain", "triggers.uncertain"
    try:
        meta = SessionStore(sessions_root).load_meta(session)
    except Exception:  # noqa: BLE001 - unreadable proves nothing
        return "uncertain", "triggers.uncertain"
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    code = stop.get("code") if isinstance(stop.get("code"), str) else None
    return ended_as(meta.get("flow_state"), code)


def ended_as(flow_state, code: str | None) -> tuple[str, str | None]:
    from garuda.flows.notify import WAITING_STOPS

    if flow_state == "completed":
        return "completed", None
    if flow_state in ("stopped", "quarantined", "interrupted"):
        return ("waiting" if code in WAITING_STOPS else "stopped"), code or f"flow.{flow_state}"
    return "uncertain", "triggers.uncertain"


def abandon(store: TriggerStore, name: str, now: float, *, gone: bool = True) -> None:
    """A trigger with a record but not in the settings: follow what still runs, start nothing."""
    with store.edit(name) as document:
        settle(document, now)
        if gone and document["absent_since"] is None:
            document["absent_since"] = now
