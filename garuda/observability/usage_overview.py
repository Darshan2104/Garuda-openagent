"""What the Usage page shows at a glance, from ledger records (#1272).

``core/usage_stats.py`` keeps the full tables. This module answers three smaller questions
over the same records, without mixing their units:

* **Which figure may lead?** A token total misleads when most sessions reported no tokens
  (a Codex session, or a Claude Code version whose turns are not metered). So every session
  is asked what is known about it, and tokens lead only when at least half of the sessions'
  tokens are known; otherwise the cost that covers more sessions does; with neither, the
  number of sessions. The metered and the harness-reported cost are never added together.
* **How is it split** by model, and by day (by hour for a 24-hour range, all in UTC)? Every
  row has the same three measures, each with a state: ``none`` (nothing of the kind ran),
  ``unknown``, ``partial`` (the known part is a lower bound) or ``known``.
* **How fast were the latest native calls?**

Pure functions over records: nothing is read, started or written here.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import datetime, timezone
from typing import Any

from garuda.observability import reported_cost
from garuda.observability.ledger import DELTA, NATIVE, SNAPSHOT, cost_is_unknown

HOUR, DAY = 3600, 86400
#: Tokens lead when at least this share of the sessions' token use is known.
TOKENS_LEAD_FROM = 0.5
SPEED_CALLS = 50
_TOKEN_NAMES = frozenset({"prompt_tokens", "completion_tokens", "total_tokens"})


def session_of(record: dict) -> str:
    return str(record.get("session_id") or record.get("segment") or record.get("key") or "")


def harness_of(record: dict) -> str:
    return str(record.get("harness") or record.get("adapter")
               or ("native" if record.get("kind") == NATIVE else "unknown"))


def tokens_of(record: dict) -> tuple[int | None, bool]:
    """``(tokens, whole)``: the recorded count (``None`` when there is none) and whether it is
    all of the call's tokens."""
    total = record.get("total_tokens")
    parts = (record.get("input_tokens"), record.get("output_tokens"))
    whole = not _TOKEN_NAMES.intersection(record.get("usage_unknown") or ())
    if total is not None:
        return total, whole
    if parts == (None, None):
        return None, False
    return (parts[0] or 0) + (parts[1] or 0), whole and None not in parts


def _state(known: bool, missing: bool) -> str:
    return ("partial" if missing else "known") if known else ("unknown" if missing else "none")


def measure(records: list[dict], parts: list[dict], unmetered: set[tuple[str, str]]) -> dict:
    """Sessions, tokens, metered cost and reported cost of one group of records.

    ``parts`` are the group's :func:`reported_cost.readings`; ``unmetered`` the
    ``(session, harness)`` pairs that sent reports but no token count in the whole range."""
    sessions, told, short = set(), set(), set()
    tokens = 0
    priced: list[float] = []
    unpriced = 0
    for record in records:
        session = session_of(record)
        sessions.add(session)
        if record["kind"] == SNAPSHOT:
            if (session, harness_of(record)) in unmetered:
                short.add(session)
            continue
        count, whole = tokens_of(record)
        if count is not None:
            tokens += count
            told.add(session)
        if not whole:
            short.add(session)
        cost = record.get("cost_usd")
        if cost is not None:
            priced.append(cost)
        # A harness turn without a cost is not an unpriced call: its cost is the reported one.
        if cost_is_unknown(record) and (record["kind"] == NATIVE or cost is not None):
            unpriced += 1
    reported = reported_cost.total(parts)
    return {
        "sessions": len(sessions),
        "tokens": {"state": _state(bool(told), bool(short)), "known": tokens if told else None,
                   "sessions_none": len(short - told), "sessions_partial": len(short & told)},
        "metered": {"state": _state(bool(priced), bool(unpriced)),
                    "known_usd": round(sum(priced), 8) if priced else None,
                    "unpriced_records": unpriced},
        "reported": {k: reported[k] for k in ("state", "known_usd", "sessions", "sessions_unknown")},
    }


def _coverage(records: list[dict], parts: list[dict],
              unmetered: set[tuple[str, str]]) -> dict[str, float]:
    """The share of sessions each measure is known for; a partly known one counts half."""
    rows: dict[str, list[dict]] = {}
    costs: dict[str, list[dict]] = {}
    for record in records:
        rows.setdefault(session_of(record), []).append(record)
    for part in parts:
        costs.setdefault(session_of(part["row"]), []).append(part)
    worth = {"known": 1.0, "partial": 0.5}
    sums = {"tokens": 0.0, "metered": 0.0, "reported": 0.0}
    for session, mine in rows.items():
        facts = measure(mine, costs.get(session, []), unmetered)
        for name in sums:
            sums[name] += worth.get(facts[name]["state"], 0.0)
    return {name: round(value / len(rows), 4) if rows else 0.0 for name, value in sums.items()}


def lead_of(coverage: dict[str, float], sessions: int) -> str:
    """The measure the page leads with: ``tokens``, ``reported``, ``metered``, ``sessions``
    or ``none`` for an empty range."""
    if not sessions:
        return "none"
    if coverage["tokens"] >= TOKENS_LEAD_FROM:
        return "tokens"
    cost = max(("reported", "metered"), key=lambda name: coverage[name])
    if coverage[cost] > coverage["tokens"]:
        return cost
    return "tokens" if coverage["tokens"] else "sessions"


def speed(records: Iterable[dict], calls: int = SPEED_CALLS) -> dict | None:
    """Output tokens per second over the latest native calls that recorded both figures,
    the wait for the first token included. ``None`` when no call did."""
    timed = [r for r in records if r.get("kind") == NATIVE and r.get("output_tokens")
             and r.get("duration_ms") and r.get("outcome") != "failed"
             and "completion_tokens" not in (r.get("usage_unknown") or ())]
    latest = sorted(timed, key=lambda r: r["time"])[-calls:]
    if not latest:
        return None
    seconds = sum(r["duration_ms"] for r in latest) / 1000
    return {"tokens_per_second": round(sum(r["output_tokens"] for r in latest) / seconds, 2),
            "records": len(latest), "last_at": latest[-1]["time"]}


def overview(records: Iterable[dict], start: float, end: float, *,
             lost: Collection[str] = ()) -> dict[str, Any]:
    """The glance figures of ``[start, end)``. ``records`` and ``lost`` are as for
    :func:`reported_cost.report`."""
    records = list(records)
    rows = [r for r in records if r.get("kind") in (NATIVE, DELTA, SNAPSHOT)
            and isinstance(r.get("time"), (int, float)) and start <= r["time"] < end]
    parts = [p for p in reported_cost.readings(records, lost) if start <= p["row"]["time"] < end]
    metered = {(session_of(r), harness_of(r)) for r in rows if r["kind"] == DELTA}
    unmetered = {(session_of(r), harness_of(r)) for r in rows if r["kind"] == SNAPSHOT} - metered

    def grouped(key: Callable[[dict], Any]) -> dict[Any, tuple[list[dict], list[dict]]]:
        groups: dict[Any, tuple[list[dict], list[dict]]] = {}
        for record in rows:
            groups.setdefault(key(record), ([], []))[0].append(record)
        for part in parts:
            groups[key(part["row"])][1].append(part)
        return groups

    models = []
    # A record without a model is known by its harness only.
    for (model, _), (mine, costs) in grouped(
            lambda r: (r.get("model"), "" if r.get("model") else harness_of(r))).items():
        models.append({"model": model, "harnesses": sorted({harness_of(r) for r in mine}),
                       **measure(mine, costs, unmetered)})
    models.sort(key=lambda m: (-(m["tokens"]["known"] or 0), str(m["model"] or m["harnesses"])))

    step = HOUR if end - start <= DAY else DAY
    slots = grouped(lambda r: int(r["time"] // step))
    buckets = []
    for slot in range(int(start // step), int(end // step) + 1):
        mine, costs = slots.get(slot, ([], []))
        buckets.append({"start": slot * step,
                        "date": datetime.fromtimestamp(slot * step, timezone.utc).strftime("%Y-%m-%d"),
                        **measure(mine, costs, unmetered)})

    coverage = _coverage(rows, parts, unmetered)
    totals = measure(rows, parts, unmetered)
    return {"lead": lead_of(coverage, totals["sessions"]), "coverage": coverage, **totals,
            "harnesses": sorted({harness_of(r) for r in rows}),
            "native": any(r["kind"] == NATIVE for r in rows),
            "models": models, "bucket_seconds": step, "buckets": buckets, "speed": speed(rows)}
