"""How close each harness is to its limit, for the Usage page (#1272).

Read from what Garuda already recorded and nothing else: the last limit reading
(``observability/limits.py``), the limit status a harness sent with its usage reports, limit
stops in the ledger, and the last login check. No harness is started, not even for its
version; the Providers page and its Refresh do that.

A reading is a fact about the moment it was taken. Each row says when that was, and once a
window's reset time has passed its old figure is dropped, because the window started again.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from garuda.interfaces.web.chat_runtimes import display_name
from garuda.observability.ledger import LIMIT, SNAPSHOT
from garuda.observability.limits import LimitStore
from garuda.runtime.strict_store import StorageError

logger = logging.getLogger(__name__)

#: Claude Code's window and status words (``_claude/rateLimit``); others are shown as sent.
_TYPES = {"five_hour": "5 hours", "seven_day": "7 days", "seven_day_opus": "7 days, Opus",
          "seven_day_sonnet": "7 days, Sonnet", "overage": "extra usage"}
_STATUSES = {"allowed": "available", "allowed_warning": "near", "rejected": "reached"}


def _window_label(name: str, minutes: int | None) -> str:
    bucket = name.rpartition(":")[0]
    if not minutes:
        return name
    size, unit = ((minutes // 1440, "day") if minutes % 1440 == 0 else
                  (minutes // 60, "hour") if minutes % 60 == 0 else (minutes, "minute"))
    return f"{size} {unit}{'' if size == 1 else 's'}" + (f", {bucket}" if bucket else "")


def _reading(harness: str, store: LimitStore, now: float) -> tuple[dict | None, str | None]:
    """The windows of the last recorded limit read, or why there is none."""
    try:
        seen = store.latest(harness)
    except (StorageError, TypeError, ValueError):
        logger.warning("limit reading of %s is unreadable", harness, exc_info=True)
        return None, "the recorded reading cannot be read"
    if seen is None:
        return None, None
    windows = []
    for window in seen.windows:
        used = window.used_fraction
        passed = window.resets_at is not None and window.resets_at <= now
        left = None if used is None or passed else round(min(1.0, max(0.0, 1 - used)), 4)
        windows.append({"label": _window_label(window.name, window.window_minutes),
                        "left_fraction": left, "resets_at": window.resets_at, "passed": passed,
                        "status": None if left is None else "reached" if left == 0 else "available"})
    if seen.reached and not any(w["status"] == "reached" for w in windows) \
            and not (seen.reset_at is not None and seen.reset_at <= now):
        windows.insert(0, {"label": None, "left_fraction": None, "resets_at": seen.reset_at,
                           "passed": False, "status": "reached"})
    return {"windows": windows, "observed_at": seen.observed_at, "source": seen.source}, None


def _statuses(snapshots: list[dict], now: float) -> dict | None:
    """The latest status per window that a harness sent with its usage reports."""
    latest: dict[Any, dict] = {}
    for row in snapshots:
        if row.get("rate_limit_status") or row.get("rate_limit_resets_at"):
            kind = row.get("rate_limit_type")
            if kind not in latest or row["time"] >= latest[kind]["time"]:
                latest[kind] = row
    if not latest:
        return None
    windows = []
    for kind, row in sorted(latest.items(), key=lambda item: -item[1]["time"]):
        resets, status = row.get("rate_limit_resets_at"), row.get("rate_limit_status")
        passed = resets is not None and resets <= now
        windows.append({
            "label": _TYPES.get(kind, kind.replace("_", " ")) if kind else None,
            "left_fraction": None, "resets_at": resets, "passed": passed,
            "status": None if passed or not status else _STATUSES.get(status, status)})
    return {"windows": [w for w in windows if not w["passed"]] or windows[:1],
            "observed_at": max(r["time"] for r in latest.values()), "source": "harness usage report"}


def _stop(events: list[dict], after: float, now: float) -> dict | None:
    """A recorded limit stop newer than the last reading whose reset is still ahead."""
    live = [e for e in events if e["time"] > after and (e.get("reset_at") or 0) > now]
    if not live:
        return None
    last = max(live, key=lambda e: e["time"])
    return {"windows": [{"label": None, "left_fraction": None, "resets_at": last["reset_at"],
                         "passed": False, "status": "reached"}],
            "observed_at": last["time"], "source": "recorded limit stop"}


def limits(records: Iterable[dict], logins: dict[str, dict], *, now: float,
           store: LimitStore | None = None) -> list[dict]:
    """One row per harness that ran in ``records`` or has a recorded limit reading."""
    store = store or LimitStore()
    snapshots: dict[str, list[dict]] = {}
    events: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for record in records:
        harness = record.get("harness")
        if record.get("kind") == "native_model_call":
            harness = harness or "native"
        if not harness:
            continue
        seen.add(harness)
        if record.get("kind") == SNAPSHOT:
            snapshots.setdefault(harness, []).append(record)
        elif record.get("kind") == LIMIT:
            events.setdefault(harness, []).append(record)
    try:
        seen |= {path.stem.removeprefix("harness-") for path in store.root.glob("harness-*.json")}
    except OSError:
        pass
    rows = []
    for harness in sorted(seen - {"unknown"}, key=lambda h: (h == "native", h)):
        native = harness == "native"
        reading, problem = (None, None) if native else _reading(harness, store, now)
        said = _statuses(snapshots.get(harness, []), now)
        # The newer of the two sources: a figure from before it may no longer hold.
        found = max((r for r in (reading, said) if r), key=lambda r: r["observed_at"], default=None)
        found = _stop(events.get(harness, []), found["observed_at"] if found else 0, now) or found
        logged_out = (logins.get(harness) or {}).get("state") == "logged_out"
        reason = None
        if found is None or not any(w["status"] for w in found["windows"]):
            reason = ("your model provider sets its own limits" if native
                      else problem or ("logged out at the last check" if logged_out else None)
                      or ("the window has reset since the last reading"
                          if found and any(w["passed"] for w in found["windows"]) else None)
                      or "this harness has reported no limit")
        rows.append({"harness": harness, "name": "Garuda native" if native else display_name(harness),
                     "windows": found["windows"] if found else [],
                     "observed_at": found["observed_at"] if found else None,
                     "age_seconds": round(max(0.0, now - found["observed_at"]), 1) if found else None,
                     "source": found["source"] if found else None,
                     "reason": reason, "logged_out": logged_out})
    return rows
