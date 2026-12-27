"""Feeding the usage ledger from native runs (plan task E.1, #168).

:class:`NativeUsageObserver` watches an :class:`~garuda.core.events.EventStore` and writes
one ``native_model_call`` per model call recorded in it, exactly the events
``aggregate_model_metrics`` counts, so a session's ledger totals equal its metrics.
Because a record's key is ``native:<session>:<event index>``, the same call can be
presented again — by a retry of the append, by :func:`reconcile` reading the persisted
log after a crash — and is written once.

Role, origin (``run``, ``subagent``, ``flow``, ``consult``) and the original
``call_purpose`` are stored as separate dimensions; nothing but identities and counts
reaches the ledger.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from garuda.observability import ledger as ledger_module
from garuda.observability.ledger import NATIVE, Ledger

logger = logging.getLogger(__name__)


def _parse_time(stamp: Any) -> float:
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except ValueError:
        return time.time()


def _usage_fields(usage: dict) -> dict:
    def count(*names):
        for name in names:
            value = usage.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    cost = usage.get("cost_usd")
    return {
        "input_tokens": count("prompt_tokens", "input_tokens"),
        "output_tokens": count("completion_tokens", "output_tokens"),
        "total_tokens": count("total_tokens"),
        "cache_tokens": count("cache_read_tokens", "cache_read_input_tokens", "cached_tokens"),
        "cost_usd": float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool)
        and cost >= 0 else None,
    }


def native_records(event: dict, index: int, context: dict) -> list[dict]:
    """The ledger records one event stands for (none for events that are not model calls)."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    session = event.get("session_id")
    when = _parse_time(event.get("timestamp"))
    base = {"kind": NATIVE, "time": when, "session_id": session, **context}
    if event.get("type") in ("model_response", "model_call_failed"):
        if payload.get("truncated") and not payload.get("usage"):
            return []
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        return [{**base, "key": f"native:{session}:{index}", **_usage_fields(usage),
                 "model": payload.get("model"), "binding_role": payload.get("model_binding_role"),
                 "call_purpose": payload.get("call_purpose"),
                 "calls": max(1, int(payload.get("model_calls", 1) or 1)),
                 "duration_ms": payload.get("duration_ms"), "accounting": payload.get("accounting"),
                 **({"outcome": payload["outcome"]} if "outcome" in payload else {}),
                 **({"usage_unknown": payload["usage_unknown"]} if payload.get("usage_unknown") else {})}]
    if event.get("type") == "collection" and isinstance(payload.get("attempt_metrics"), list):
        out = []
        for position, attempt in enumerate(payload["attempt_metrics"]):
            if not isinstance(attempt, dict):
                continue
            out.append({**base, "key": f"native:{session}:{index}:{position}",
                        **_usage_fields(attempt.get("usage") or {}), "model": attempt.get("model"),
                        "binding_role": attempt.get("model_binding_role"),
                        "call_purpose": attempt.get("call_purpose"),
                        "calls": max(1, int(attempt.get("model_calls", 1) or 1)),
                        "duration_ms": attempt.get("elapsed_ms")})
        return out
    return []


def _clean(records: list[dict]) -> list[dict]:
    """Drop fields that do not fit the schema's value rules rather than lose the record
    (a model id with a space, say): unknown stays ``null``."""
    out = []
    for record in records:
        fixed = {}
        for name, value in record.items():
            check = ledger_module.SCHEMA[NATIVE].get(name)
            fixed[name] = value if check is None or check(value) else None
        out.append(fixed)
    return out


def session_context(meta: dict, session_id: str, root_id: str, origin: str = "run") -> dict:
    """Who a session's usage belongs to: its root, origin, project, role and flow step."""
    context = {"root_id": root_id, "origin": origin if session_id == root_id else "subagent",
               "project_id": meta.get("project_id")}
    role = meta.get("role")
    # RolePlan.record() stores the role's name under "name".
    context["role"] = role.get("name") if isinstance(role, dict) else None
    step = meta.get("flow_step")
    if isinstance(step, dict):
        context["flow_step"] = step.get("step")
        context["attempt"] = step.get("attempt")
        if session_id == root_id:
            context["origin"] = "flow"
    if meta.get("origin") == "consult":
        context["origin"] = "consult"
    return context


class NativeUsageObserver:
    """Writes the ledger records for an event store's model calls as they happen."""

    def __init__(self, ledger: Ledger, store, *, root_id: str, origin: str = "run",
                 role_lookup=None):
        self._ledger = ledger
        self._store = store
        self._root_id = root_id
        self._origin = origin
        self._role_lookup = role_lookup
        self._context: dict[str, dict] = {}

    def _context_for(self, session_id: str) -> dict:
        cached = self._context.get(session_id)
        if cached is not None and cached.get("project_id"):
            return cached
        try:
            meta = self._store.load_meta(session_id)
        except Exception:
            meta = {}
        context = {**session_context(meta, session_id, self._root_id, self._origin),
                   "harness": "native"}
        self._context[session_id] = context
        return context

    def __call__(self, event: dict, events) -> None:
        if event.get("type") not in ("model_response", "model_call_failed", "collection"):
            return
        records = native_records(event, events.count() - 1,
                                 {k: v for k, v in self._context_for(event["session_id"]).items()
                                  if v is not None})
        if records:
            self._ledger.append_many(_clean(records))


def attach(events, store, *, ledger: Ledger | None = None, origin: str = "run") -> None:
    """Record ``events``' model calls to the usage ledger. Never raises: accounting must not
    stop a run (a ledger that cannot be written leaves the session marked incomplete)."""
    try:
        events.add_observer(NativeUsageObserver(ledger or Ledger(), store,
                                                root_id=events.session_id, origin=origin))
    except Exception:
        logger.warning("usage ledger unavailable", exc_info=True)


def reconcile(store, session_id: str, *, ledger: Ledger | None = None) -> int:
    """Write any records a session's persisted log implies that the ledger lacks (after a
    crash, or an observer that could not write). Idempotent; returns how many were added.

    The log is read line by line and written in one locked pass. Callers at a session's
    boundaries use :func:`settle`, which never raises."""
    path = Path(store.events_path(session_id))
    if not path.is_file():
        return 0
    observer = NativeUsageObserver(ledger or Ledger(), store, root_id=session_id)
    context = {k: v for k, v in observer._context_for(session_id).items() if v is not None}
    records: list[dict] = []
    with path.open(encoding="utf-8", errors="replace") as log:
        for index, line in enumerate(log):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") in (
                "model_response", "model_call_failed", "collection"
            ):
                records += native_records(event, index, context)
    return observer._ledger.append_many(_clean(records)) if records else 0


def settle(store, session_id: str, *, ledger: Ledger | None = None) -> int | None:
    """:func:`reconcile` at a native session's boundary: when its run ends (an observer
    that could not write lost nothing) and when a resume has recovered it (a crash before
    its end). Never raises, since accounting must not stop or fail a run; returns how
    many records were added, or ``None`` when the ledger could not be reconciled."""
    try:
        return reconcile(store, session_id, ledger=ledger)
    except Exception:
        logger.warning("usage ledger not reconciled for session %s", session_id, exc_info=True)
        return None


def record_fallback_start(store, session_id: str, *, ledger: Ledger | None = None) -> bool:
    """Record, once, that ``session_id`` started on a fallback candidate (C.9's decision,
    recorded on the session's role before it started). Not an inference attempt."""
    try:
        meta = store.load_meta(session_id)
        decision = (meta.get("role") or {}).get("fallback")
        taken = (decision or {}).get("taken") or {}
        if not decision or not taken.get("index"):
            return False
        reasons = [s.get("reason") for s in decision.get("skipped", []) if s.get("reason")]
        return (ledger or Ledger()).append({
            "kind": ledger_module.FALLBACK, "key": f"fallback:{session_id}",
            "time": time.time(), "session_id": session_id, "project_id": meta.get("project_id"),
            "role": (meta.get("role") or {}).get("name"),
            "from_harness": (decision.get("primary") or {}).get("harness"),
            "to_harness": taken.get("harness"), "reason": reasons[0] if reasons else None})
    except Exception:
        logger.warning("fallback_start not recorded", exc_info=True)
        return False


def record_turn_acp_usage(store, session_id: str, events, *, runtime_id: str,
                          adapter_version: str, segment: str,
                          confined: bool = False) -> list[dict]:
    """Record the last usage report among some ACP turns' normalized events, and
    fold all of them into the session's ``usage_summary`` (#832). A proved adapter's
    turns also get their token counts recorded, one record per turn (#1271).

    The CLI and the SDK both account an external turn this way. Never raises. Returns
    the snapshot's records.
    """
    _record_turn_tokens(store, session_id, events, runtime_id=runtime_id,
                        adapter_version=adapter_version, segment=segment, confined=confined)
    reports = [e.payload["usage"] for e in events  # a report with no valid field is none
               if e.kind.value == "message" and isinstance(e.payload.get("usage"), dict)
               and e.payload["usage"]]
    if not reports:
        return []
    usage = reports[-1]
    # The latest account limit snapshot rides with the last report, even when a
    # later report of the turn did not repeat it (#824).
    limits = [report["rate_limit"] for report in reports if isinstance(report.get("rate_limit"), dict)]
    if limits and "rate_limit" not in usage:
        usage = {**usage, "rate_limit": limits[-1]}
    # So does the running cost of a turn that ended before its next one arrived (#1271).
    costs = [report["cost_usd"] for report in reports if "cost_usd" in report]
    if costs and "cost_usd" not in usage:
        usage = {**usage, "cost_usd": costs[-1], "cost_partial": True}
    # Every report of the turn, summarized into the session (#832): the ledger
    # keeps only the last one, and the peak context would be lost.
    record_usage_summary(store, session_id, segment, reports)
    return record_acp_usage(store, session_id, runtime_id=runtime_id,
                            adapter_version=adapter_version, segment=segment, usage=usage,
                            confined=confined)


def _record_turn_tokens(store, session_id: str, events, *, runtime_id: str, adapter_version: str,
                        segment: str, confined: bool) -> None:
    """One ledger delta per prompt among ``events``. A turn's id is the runtime's own random
    segment id plus its turn number, so a turn presented twice is written once and turn 1
    after a ``session/load`` is not mistaken for the first turn 1."""
    from garuda.observability.acp_usage import (
        AcpUsageNormalizer,
        UsageReport,
        policy_for,
        turn_counters,
    )

    try:
        if policy_for(runtime_id, adapter_version) != "per_turn":
            return
        turns: list[dict] = []
        model = None
        for event in events:
            payload = event.payload
            if event.kind.value == "outbound_prompt":
                tenure = (payload.get("agent_segment") or {}).get("id")
                turns.append({"id": f"{tenure}:{event.turn}" if tenure else None, "model": model,
                              "turn": event.turn, "counters": {}})
            elif turns and event.kind.value == "message" and isinstance(payload.get("usage"), dict):
                model = turns[-1]["model"] = payload["usage"].get("model") or model
            elif turns and event.kind.value == "lifecycle" and event.turn == turns[-1]["turn"] \
                    and payload.get("turn_usage"):
                turns[-1]["counters"] = turn_counters(payload["turn_usage"])
        meta = store.load_meta(session_id)
        check = ledger_module.SCHEMA[ledger_module.DELTA]
        context = {k: v for k, v in session_context(meta, session_id, session_id).items()
                   if v is not None and check[k](v)}
        AcpUsageNormalizer(Ledger()).ingest_turns([UsageReport(
            source=f"{runtime_id}:{adapter_version}:{segment}"[:128], adapter=runtime_id,
            adapter_version=adapter_version, kind="per_turn", turn_id=turn["id"],
            counters=turn["counters"], observed_at=time.time(), session_id=session_id,
            project_id=meta.get("project_id"), harness=runtime_id, model=turn["model"],
            confined=confined) for turn in turns], context)
    except Exception:
        logger.warning("acp turn tokens not recorded", exc_info=True)


def record_acp_usage(store, session_id: str, *, runtime_id: str, adapter_version: str,
                     segment: str, usage: dict, ledger: Ledger | None = None,
                     confined: bool = False) -> list[dict]:
    """Record an external harness's last usage report of a turn as a snapshot (or what its
    proved policy allows). Never raises: accounting must not stop a run."""
    from garuda.observability.acp_usage import AcpUsageNormalizer, UsageReport

    try:
        meta = store.load_meta(session_id)
        counters = {"cost_usd": usage["cost_usd"]} if "cost_usd" in usage else {}
        report = UsageReport(
            source=f"{runtime_id}:{adapter_version}:{segment}"[:128], adapter=runtime_id,
            adapter_version=adapter_version, counters=counters,
            context_used=usage.get("context_used"), context_size=usage.get("context_size"),
            observed_at=time.time(), session_id=session_id, project_id=meta.get("project_id"),
            harness=runtime_id, model=usage.get("model"), confined=confined,
            rate_limit=usage.get("rate_limit"), cost_partial=bool(usage.get("cost_partial")))
        return AcpUsageNormalizer(ledger or Ledger()).ingest(report)
    except Exception:
        logger.warning("acp usage not recorded", exc_info=True)
        return []


#: Reporting segments one session's usage summary keeps; the oldest are dropped.
MAX_SUMMARY_SEGMENTS = 16


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _money(value: Any) -> float | None:
    return (float(value) if isinstance(value, (int, float)) and not isinstance(value, bool)
            and value >= 0 else None)


def summarize_reports(reports: list[dict]) -> dict | None:
    """A bounded summary of usage reports in the order they came (#832): how many,
    the first, peak and last ``context_used``, the last ``context_size``, the last
    reported ``cost_usd`` (the harness's cumulative figure) and the last model."""
    if not reports:
        return None
    used = [n for r in reports if (n := _count(r.get("context_used"))) is not None]
    sizes = [n for r in reports if (n := _count(r.get("context_size"))) is not None]
    costs = [c for r in reports if (c := _money(r.get("cost_usd"))) is not None]
    models = [r["model"] for r in reports if isinstance(r.get("model"), str) and r["model"]]
    return {"reports": len(reports),
            "first_context_used": used[0] if used else None,
            "peak_context_used": max(used) if used else None,
            "last_context_used": used[-1] if used else None,
            "context_size": sizes[-1] if sizes else None,
            "cost_usd": costs[-1] if costs else None,
            "model": models[-1][:200] if models else None}


def _merged(old: dict, new: dict) -> dict:
    """``new`` reports after ``old`` ones of the same segment."""
    def later(key):
        return new.get(key) if new.get(key) is not None else old.get(key)

    peaks = [v for v in (old.get("peak_context_used"), new.get("peak_context_used"))
             if _count(v) is not None]
    return {"reports": (_count(old.get("reports")) or 0) + new["reports"],
            "first_context_used": (old.get("first_context_used")
                                   if old.get("first_context_used") is not None
                                   else new.get("first_context_used")),
            "peak_context_used": max(peaks) if peaks else None,
            **{key: later(key) for key in ("last_context_used", "context_size", "cost_usd",
                                           "model")}}


def record_usage_summary(store, session_id: str, segment: str, reports: list[dict]) -> None:
    """Fold a turn's usage reports into the session's ``usage_summary`` (#832).

    Per reporting segment: never the raw reports, at most
    :data:`MAX_SUMMARY_SEGMENTS` segments. Never raises."""
    summary = summarize_reports(reports)
    if summary is None:
        return
    segment = str(segment)[:128]

    def fold(meta: dict) -> dict:
        current = meta.get("usage_summary")
        rows = [dict(row) for row in (current.get("segments") or [])
                if isinstance(row, dict)] if isinstance(current, dict) else []
        for position, row in enumerate(rows):
            if row.get("segment") == segment:
                rows[position] = {"segment": segment, **_merged(row, summary)}
                break
        else:
            rows.append({"segment": segment, **summary})
        return {"usage_summary": {"version": 1, "segments": rows[-MAX_SUMMARY_SEGMENTS:]}}

    try:
        store.mutate_meta(session_id, fold)
    except Exception:
        logger.warning("usage summary not recorded", exc_info=True)


def usage_summary(meta: dict) -> dict | None:
    """A session's summary of every usage report its harness sent, or ``None``
    (none sent, or a session recorded before #832). Segments combine: the first
    segment's first ``context_used``, the largest peak, the last ``context_size``,
    the segments' last costs summed (each is a cumulative figure for its segment).
    The adapter's own figures: not metered or priced by Garuda."""
    raw = meta.get("usage_summary") if isinstance(meta, dict) else None
    rows = [row for row in (raw.get("segments") or []) if isinstance(row, dict)] \
        if isinstance(raw, dict) and isinstance(raw.get("segments"), list) else []
    if not rows:
        return None
    firsts = [n for row in rows if (n := _count(row.get("first_context_used"))) is not None]
    peaks = [n for row in rows if (n := _count(row.get("peak_context_used"))) is not None]
    lasts = [n for row in rows if (n := _count(row.get("last_context_used"))) is not None]
    sizes = [n for row in rows if (n := _count(row.get("context_size"))) is not None]
    costs = [c for row in rows if (c := _money(row.get("cost_usd"))) is not None]
    return {"source": "adapter_reported",
            "reports": sum(_count(row.get("reports")) or 0 for row in rows),
            "first_context_used": firsts[0] if firsts else None,
            "peak_context_used": max(peaks) if peaks else None,
            "last_context_used": lasts[-1] if lasts else None,
            "context_size": sizes[-1] if sizes else None,
            "cost_usd": round(sum(costs), 8) if costs else None,
            "cost_complete": bool(costs) and len(costs) == len(rows),
            "models": sorted({row["model"] for row in rows
                              if isinstance(row.get("model"), str) and row["model"]}),
            "segments": len(rows)}


def reported_usage(session_id: str, *, ledger: Ledger | None = None,
                   records=None) -> dict | None:
    """What an external harness *reported* about a session's usage, or ``None``.

    Read from the session's ``acp_usage_snapshot`` rows: per reporting segment the
    latest report wins (snapshots are running figures, never summed per report), and
    the segments' latest costs add up. This is the adapter's own figure, labelled as
    such: Garuda did not meter or price it, so it never feeds ``usage``/``cost``
    accounting or a spend cap. Never raises: an unreadable ledger reads as ``None``.
    """
    try:
        from garuda.observability.reported_cost import harness_session

        rows = records if records is not None else (ledger or Ledger()).records()
        latest: dict[tuple, dict] = {}
        for row in rows:
            if row.get("kind") != ledger_module.SNAPSHOT or row.get("session_id") != session_id:
                continue
            segment = harness_session(row)
            if segment not in latest or (row.get("time") or 0) >= (latest[segment].get("time") or 0):
                latest[segment] = row
    except Exception:
        logger.debug("reported usage unreadable", exc_info=True)
        return None
    if not latest:
        return None
    reports = sorted(latest.values(), key=lambda r: r.get("time") or 0)
    last = reports[-1]
    costs = [r["cost_usd"] for r in reports if isinstance(r.get("cost_usd"), (int, float))]
    limits = [r for r in reports if r.get("rate_limit_status") or r.get("rate_limit_resets_at")]
    return {
        "source": "adapter_reported",
        "note": "reported by the harness adapter; not metered or priced by Garuda",
        "cost_usd": round(sum(costs), 8) if costs else None,
        "cost_complete": bool(costs) and len(costs) == len(reports)
        and not any(r.get("cost_partial") for r in reports),
        "models": sorted({r["model"] for r in reports if r.get("model")}),
        "harness": last.get("harness"),
        "adapter_version": last.get("adapter_version"),
        "context_used": last.get("context_used"),
        "context_size": last.get("context_size"),
        "confined": any(r.get("confined") for r in reports),
        "segments": len(reports),
        # The harness's latest account limit snapshot (#824), only when it sent one.
        **({"rate_limit": {key: limits[-1].get("rate_limit_" + key)
                           for key in ("status", "resets_at", "type")}} if limits else {}),
    }


def recorded_usage(meta: dict) -> dict | None:
    """:func:`usage_summary` in the shape of :func:`reported_usage`, for a session whose
    reports are not in this ledger; what the summary does not hold is ``None``."""
    told = usage_summary(meta)
    if told is None:
        return None
    return {"source": told["source"],
            "note": "reported by the harness adapter; not metered or priced by Garuda",
            "cost_usd": told["cost_usd"], "cost_complete": told["cost_complete"],
            "models": told["models"], "harness": None, "adapter_version": None,
            "context_used": told["last_context_used"], "context_size": told["context_size"],
            "confined": None, "segments": told["segments"]}


def reported_usage_line(reported: dict | None) -> str:
    """One human line for :func:`reported_usage`."""
    if not reported:
        return "not reported"
    cost = reported["cost_usd"]
    parts = [f"USD {cost}" if cost is not None else "cost not reported"]
    if reported["models"]:
        parts.append("model " + ", ".join(reported["models"]))
    if reported["context_used"] is not None:
        parts.append(f"context {reported['context_used']}/{reported.get('context_size') or '?'}")
    who = f"{reported.get('harness') or '?'} {reported.get('adapter_version') or 'unknown'}"
    parts.append(f"adapter {who}" + (" (confined)" if reported["confined"] else ""))
    return "; ".join(parts) + " — adapter-reported, not metered by Garuda"
