"""Today's figures for Home (#1269): what finished, and the tokens and cost recorded.

"Today" is the reader's day, not the server's: the page sends the moment its own day began
(``since``), because the dashboard often runs on another machine in another time zone. The
page prints that zone.

Every figure says what it leaves out, so a partial one cannot pass for the whole:

* a sum with calls that recorded nothing is ``partial`` or ``unknown``, never zero;
* a harness session with no token or cost record is named under ``no_tokens`` or
  ``no_cost``, or counted in ``still_open`` while it runs (a harness's usage is recorded
  only when its session closes);
* the cost a harness reported stays apart from the metered cost and is never added to it
  (:mod:`garuda.observability.reported_cost`).

A pure read over the session list and the usage ledger.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

from garuda.observability.ledger import DELTA, NATIVE, SNAPSHOT

#: The longest day a reader can have started (a 25 hour day, and room for clock skew).
MAX_AGE = 27 * 3600.0
MAX_AHEAD = 600.0
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


def valid_since(text: str | None, now: float) -> float | None:
    """The day's start as epoch seconds, or ``None`` when it is not one of today's."""
    try:
        since = float(text or "")
    except ValueError:
        return None
    return since if math.isfinite(since) and now - MAX_AGE <= since <= now + MAX_AHEAD else None


#: Where a flow keeps the copies its delegates and an orchestrate step's agents work in.
_FLOW_COPY = re.compile(r"/([^/]+)/flow/copies/[^/]")


def flow_of(meta: dict) -> str | None:
    """The flow a session worked inside, or ``None``.

    Its own ``flow_step`` names it. The lead and agents of an orchestrate step and a
    delegate's workers have no such record: their workspace is a copy the flow keeps in its
    own session directory, so its path names the flow."""
    step = meta.get("flow_step")
    if isinstance(step, dict) and isinstance(step.get("flow_session"), str):
        return step["flow_session"]
    workspace = meta.get("workspace")
    found = _FLOW_COPY.search(workspace) if isinstance(workspace, str) else None
    return found.group(1) if found and found.group(1) != meta.get("session_id") else None


def part_of_other(meta: dict) -> bool:
    """A session inside a flow, or a consult's: work of another run, not a run of its own."""
    return flow_of(meta) is not None or meta.get("origin") == "consult"


def _epoch(stamp) -> float | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _harness(meta: dict) -> str | None:
    """The external harness a session runs on, or ``None`` (native, a flow, not recorded)."""
    segments = meta.get("runtime_segments")
    last = segments[-1] if isinstance(segments, list) and segments else None
    found = last.get("runtime_id") if isinstance(last, dict) else None
    return found if isinstance(found, str) and found not in ("native", "flow") else None


def _tokens(measure: dict, blank: dict) -> dict[str, Any]:
    counted = measure["native_calls"] + measure["acp_turns"]
    missing = blank["native_calls"] + blank["acp_turns"]
    state = ("none" if not counted else "unknown" if missing >= counted
             else "partial" if missing else "known")
    return {"state": state, "total": measure["total_tokens"] if state in ("partial", "known") else None,
            "unknown_calls": missing}


def today(metas: list[dict], records: list[dict], since: float, now: float, *,
          earlier: list[dict] | None = None, lost: frozenset[str] = frozenset()) -> dict[str, Any]:
    """``records`` should begin well before ``since``; ``earlier`` and ``lost`` are what
    :mod:`garuda.observability.reported_baseline` found before them. An earlier report of a
    harness session that goes on today is what keeps yesterday's cost out of today's."""
    from garuda.core import usage_stats
    from garuda.core.read_model import flow_pause
    from garuda.observability import reported_cost
    from garuda.runtime.session_state import ACTIVE_WORK, effective_state

    until = max(now, since) + 1
    day = [r for r in records if isinstance(r.get("time"), (int, float)) and since <= r["time"] < until]
    counted = [r for r in day if r.get("kind") in (NATIVE, DELTA)]
    measure = usage_stats.measure(counted)
    blank = usage_stats.measure([r for r in counted if all(r.get(k) is None for k in TOKEN_FIELDS)])
    reported = reported_cost.report((earlier or []) + records, since, until, lost=lost)
    with_tokens = {r.get("session_id") for r in counted
                   if any(r.get(k) is not None for k in TOKEN_FIELDS)}
    with_cost = {r.get("session_id") for r in day if r.get("kind") == SNAPSHOT
                 and r.get("cost_usd")} | {r.get("session_id") for r in counted
                                           if r.get("cost_usd") is not None}

    finished = {"total": 0, "completed": 0, "failed": 0, "other": 0}
    no_tokens: dict[str, int] = {}
    no_cost: dict[str, int] = {}
    still_open = 0
    for meta in metas:
        state = effective_state(meta)
        active = state.get("work") in ACTIVE_WORK
        ended = _epoch(meta.get("updated_at"))
        if not active and (ended is None or ended < since):
            continue
        harness = _harness(meta)
        if harness is not None:
            if active:
                still_open += state.get("process") != "missing"
            else:
                for missing, seen in ((no_tokens, with_tokens), (no_cost, with_cost)):
                    if meta.get("session_id") not in seen:
                        missing[harness] = missing.get(harness, 0) + 1
        if active or part_of_other(meta) or flow_pause(meta) is not None:
            continue
        finished["total"] += 1
        outcome = state.get("outcome")
        finished[outcome if outcome in ("completed", "failed") else "other"] += 1
    return {
        "generated_at": now, "since": since, "finished": finished,
        "tokens": _tokens(measure, blank), "cost": measure["cost"],
        "reported_cost": {key: reported[key] for key in
                          ("state", "known_usd", "sessions", "sessions_unknown", "label")},
        "no_tokens": [{"harness": name, "sessions": n} for name, n in sorted(no_tokens.items())],
        "no_cost": [{"harness": name, "sessions": n} for name, n in sorted(no_cost.items())],
        "still_open": still_open,
    }
