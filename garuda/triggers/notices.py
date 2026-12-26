"""Tell a person about a run that could not start, one that is uncertain, and triggers
that stopped by themselves, through the user's ``notify`` sinks.

A notice is written in the same document as what it is about, then taken out
before it is sent: at most once, like every flow notification. It carries names,
ids and codes only, never the task or an event's text.
"""

from __future__ import annotations

import sys

START_FAILED = "trigger.start_failed"
UNCERTAIN = "trigger.uncertain"
PAUSED = "trigger.paused"
#: The trigger's record cannot be read or written, so nothing of it starts.
HELD = "trigger.held"
SETTINGS_INVALID = "trigger.settings_invalid"


def add(document: dict, event: str, *, code: str | None, row: dict | None = None) -> None:
    row = row or {}
    document["notices"].append({"event": event, "code": code, "id": row.get("id"),
                                "flow": row.get("flow"), "flow_session": row.get("flow_session")})


def send(name: str | None, notice: dict) -> None:
    """Deliver one notice to every sink. Never raises; a failure is one log line."""
    from garuda.flows import notify

    try:
        settings = notify.load_settings()
        if settings is None:
            return
        body = notify.payload(notice["event"], notice.get("flow_session"),
                              flow_name=notice.get("flow"), stop_code=notice.get("code"))
        body.update(trigger=name, trigger_event=notice.get("id"),
                    show=f"garuda triggers history {name}" if name else "garuda triggers list")
        for result in notify.deliver(settings, body):
            if not result["ok"]:
                print(f"[garuda] notify {result['sink']} failed: {result['error']}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - telling someone never changes what happened
        print(f"[garuda] notice not sent: {type(exc).__name__}", file=sys.stderr)


def deliver(store, name: str) -> None:
    """Send what is waiting for ``name``; taken out first, so never sent twice."""
    if not store.read(name)["notices"]:
        return
    with store.edit(name) as document:
        waiting, document["notices"] = document["notices"], []
    for notice in waiting:
        send(name, notice)
