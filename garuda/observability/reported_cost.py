"""What external harnesses said their sessions cost, counted once (#1271).

A harness's cost is a *running total* of its own session: ACP defines it so, and the
recorded Claude Code turns (``tests/fixtures/usage/claude-0.110.1-turns.json``) show it
growing from turn to turn and carrying on after ``session/load`` in a new process. Adding
snapshots up would therefore count the first turn again with every later one, and adding
two Garuda sessions that continue one harness session would count the first session twice.

So each snapshot counts only for what it adds to the highest figure its harness session
had reported before, whichever Garuda session or adapter version reported that. The parts
of one harness session add up to its highest figure and never to more. A figure that goes
down (the harness started counting again) adds nothing and marks the sum as incomplete:
too low is possible then, too high is not. The same holds for the first figure left of a
session whose earlier reports are gone from the ledger (``lost``): how much of it is old is
unknown, so it counts for nothing and marks the sum as incomplete.

These are the harness's own estimates. Garuda did not meter or price them; they are kept
apart from the ledger's metered cost and are never added to it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import datetime, timezone
from typing import Any

from garuda.observability.ledger import SNAPSHOT

LABEL = "reported by the harness"
NOTE = ("The harnesses' own estimates, counted once per harness session. Not metered or "
        "priced by Garuda, and not part of the metered cost.")
#: Claude Code's documentation: a crashed turn may report its totals as zero.
ZERO_IS_UNKNOWN = frozenset({"claude"})
MAX_SESSIONS = 100


def harness_session(row: dict) -> tuple[str, str]:
    """``(adapter, native session)`` of a snapshot, whatever adapter version sent it."""
    adapter = str(row.get("adapter") or row.get("harness") or "")
    segment = str(row.get("segment") or row.get("source") or "")
    return adapter, segment.removeprefix(f"{adapter}:{row.get('adapter_version')}:")


def cost_of(row: dict) -> float | None:
    """The running total a snapshot reports, or ``None`` when it says nothing usable."""
    cost = row.get("cost_usd")
    if not isinstance(cost, (int, float)) or isinstance(cost, bool) or cost < 0:
        return None
    if cost == 0 and harness_session(row)[0] in ZERO_IS_UNKNOWN:
        return None
    return float(cost)


def readings(records: Iterable[dict], lost: Collection[str] = ()) -> list[dict]:
    """Every snapshot in time order with ``added_usd``, the part of its cost no earlier one had
    (``None`` when it reported no cost), and ``exact``, whether that part is the whole of it.

    ``lost`` names the Garuda or harness sessions whose earlier snapshots are gone
    (:func:`~garuda.observability.reported_baseline.lost_starts`)."""
    rows = [r for r in records if r.get("kind") == SNAPSHOT
            and isinstance(r.get("time"), (int, float))]
    high: dict[tuple, float] = {}
    out = []
    for row in sorted(rows, key=lambda r: r["time"]):
        unit, cost = harness_session(row), cost_of(row)
        before = high.get(unit, 0.0)
        gap = (cost is not None and unit not in high
               and (row.get("session_id") in lost or unit[1] in lost))
        if cost is not None:
            high[unit] = max(before, cost)
        out.append({"row": row, "unit": unit, "session": row.get("session_id") or ":".join(unit),
                    "cost_usd": cost, "added_usd": None if cost is None or gap else max(0.0, cost - before),
                    "dropped": gap or (cost is not None and cost < before),
                    "exact": cost is not None and not row.get("cost_partial")})
    return out


def total(parts: list[dict]) -> dict:
    """The readings' cost and how much of it is known, by session."""
    sessions: dict[str, dict[tuple, bool]] = {}
    restarted = set()
    for part in parts:  # in time order: the last reading says whether the figure is whole
        sessions.setdefault(part["session"], {})[part["unit"]] = part["exact"]
        if part["dropped"]:
            restarted.add(part["session"])
    known = [p["added_usd"] for p in parts if p["added_usd"] is not None]
    unknown = sum(sid in restarted or not all(units.values()) for sid, units in sessions.items())
    state = ("none" if not sessions else "unknown" if not known
             else "partial" if unknown else "known")
    return {"state": state, "known_usd": round(sum(known), 8) if known else None,
            "sessions": len(sessions), "sessions_unknown": unknown}


def _table(parts: list[dict], names: tuple[str, ...], key: Callable[[dict], tuple]) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for part in parts:
        groups.setdefault(key(part["row"]), []).append(part)
    return [{**dict(zip(names, value, strict=True)), **total(group)}
            for value, group in sorted(groups.items(), key=lambda kv: str(kv[0]))]


def _session_row(session: str, parts: list[dict]) -> dict[str, Any]:
    latest = {p["unit"]: p["cost_usd"] for p in parts if p["cost_usd"] is not None}
    last = parts[-1]["row"]
    cost = total(parts)
    return {"session_id": last.get("session_id"), "project_id": last.get("project_id"),
            "harness": last.get("harness") or last.get("adapter") or "unknown",
            "adapter_version": last.get("adapter_version"),
            "models": sorted({p["row"]["model"] for p in parts if p["row"].get("model")}),
            "harness_sessions": len({p["unit"] for p in parts}),
            "last_reported_at": last["time"],
            "state": cost["state"], "known_usd": cost["known_usd"],
            "running_total_usd": round(sum(latest.values()), 8) if latest else None}


def report(records: Iterable[dict], start: float, end: float, *,
           project_aliases: dict[str, str] | None = None,
           lost: Collection[str] = ()) -> dict[str, Any]:
    """The reported cost of ``[start, end)``. ``records`` must hold the highest earlier
    snapshot of a session that goes on inside the range
    (:func:`~garuda.observability.reported_baseline.read`): it is what keeps the cost from
    before the range out of it. ``lost`` is as for :func:`readings`."""
    aliases = project_aliases or {}
    parts = [p for p in readings(records, lost) if start <= p["row"]["time"] < end]
    sessions: dict[str, list[dict]] = {}
    for part in parts:
        sessions.setdefault(part["session"], []).append(part)
    rows = sorted((_session_row(sid, group) for sid, group in sessions.items()),
                  key=lambda r: r["last_reported_at"], reverse=True)

    def harness_model(row: dict) -> tuple:
        return (row.get("harness") or row.get("adapter") or "unknown",
                row.get("model") or "not reported")

    def day(row: dict) -> tuple:
        return (datetime.fromtimestamp(row["time"], timezone.utc).strftime("%Y-%m-%d"),)

    def project(row: dict) -> tuple:
        return (aliases.get(row.get("project_id"), row.get("project_id")) or "unknown",)

    return {"source": "adapter_reported", "label": LABEL, "note": NOTE, **total(parts),
            "harness_model": _table(parts, ("harness", "model"), harness_model),
            "daily": _table(parts, ("date",), day),
            "by_project": _table(parts, ("project_id",), project),
            "by_session": rows[:MAX_SESSIONS], "sessions_omitted": max(0, len(rows) - MAX_SESSIONS)}
