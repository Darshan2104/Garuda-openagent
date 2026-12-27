"""One read model of sessions, the queue, approvals and flows (plan task D.3, #167).

``garuda sessions --json`` and the dashboard's ``/api/sessions`` render these
functions' output and nothing else, so the two cannot disagree about a session's
state, outcome, verification or provenance. Everything here only *reads*: it takes
no lock, writes nothing, starts nothing, and a record it cannot read becomes a
visible ``unknown`` rather than an error or a guess.

The four independent facts of a session (``process``, ``work``, ``outcome`` and
``verification``) are reported as stored, with the process checked against its
recorded owner. ``crashed`` is derived (see ``runtime/session_state.py``). A
**review is not verification**: the flow ``review`` field is its own thing and
never feeds ``verification``. Cost and usage are not computed here (Set E owns
accounting); the row says ``unknown``. Persisted run-tree gate spend is projected
separately, with explicit uncertainty and without rebuilding accounting.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any

from garuda.core.spend import SPEND_OPTIONAL_COUNTERS, SPEND_REQUIRED_FIELDS
from garuda.runtime.session_state import ACTIVE_WORK, effective_state, is_crashed, summary_label

UNKNOWN = "unknown"


def _queue_entries(queue) -> list[dict] | None:
    """The queue's entries, or ``None`` when it cannot be read."""
    try:
        return queue.entries()
    except Exception:
        return None


def _queue_index(queue) -> dict[str, dict]:
    """``{session_id: {state, position, scope}}``; ``{"": {...unknown}}`` marks an unreadable queue."""
    return {} if queue is None else _index_entries(_queue_entries(queue))


def _index_entries(entries: list[dict] | None) -> dict[str, dict]:
    if entries is None:
        return {"": {"state": UNKNOWN}}
    return {e["id"]: {"state": e["state"], "position": e["position"], "scope": e["scope"],
                      "harness": e.get("harness"), "quarantined": e.get("quarantined", False)}
            for e in entries}


def approvals(store, session_id: str, *, requests: list[dict] | None = None) -> list[dict]:
    """Pending approval requests of one session (answered ones are not listed).

    Nor is one whose recorded owner, the process that would act on an answer, is proved
    dead (a SIGKILLed dashboard's step): answering it is refused ``owner_gone``, so it is
    not waiting on anyone. One whose owner cannot be judged stays listed."""
    from garuda.acp.approval_channel import FileApprovalChannel, owner_gone

    try:
        channel = FileApprovalChannel(Path(store.session_dir(session_id)) / "approvals",
                                      session_id)
        from garuda.context.redact import redact_text

        out = []
        for r in channel.pending() if requests is None else requests:
            if owner_gone(r):
                continue
            out.append({"approval_id": r.get("approval_id"),
                        "action": redact_text(str(r.get("action", "")))[0],
                        **{k: r.get(k) for k in ("family", "runtime_id", "expires_at", "ceiling",
                                                 "digest")},
                        **({"requester": {k: redact_text(v)[0] if isinstance(v, str) else v
                                          for k, v in r["requester"].items()}}
                           if isinstance(r.get("requester"), dict) else {}),
                        "expired": time.time() > float(r.get("expires_at") or 0)})
        return out
    except Exception:
        return []


def _ref(ref: dict) -> dict:
    return {k: ref.get(k) for k in ("type", "digest", "producer_step", "producer_session",
                                    "attempt", "size")}


def _ran(role_plan) -> dict:
    """The runtime identity a step attempt's receipt recorded for what ran (#726).

    ``runtime`` is the harness that ran it, ``fallback`` the start-time decision
    when the role has a chain. Receipts written before the plan was recorded, and
    attempts refused before a role resolved, report ``None``. ``model_source`` is
    ``role`` for a configured ``model_id``; a role that leaves the model to the
    harness reports ``None`` here, and the trajectory fills it from the step
    session (#752).
    """
    plan = role_plan if isinstance(role_plan, dict) else {}
    agent = plan.get("agent") if isinstance(plan.get("agent"), dict) else {}
    adapter = plan.get("adapter") if isinstance(plan.get("adapter"), dict) else {}
    fallback = plan.get("fallback") if isinstance(plan.get("fallback"), dict) else None
    return {
        "runtime": plan.get("runtime_id"), "runtime_kind": plan.get("kind"),
        "model": plan.get("model_id"), "model_source": "role" if plan.get("model_id") else None,
        "effort": plan.get("effort"),
        "permissions": plan.get("permissions"), "harness_mode": plan.get("harness_mode"),
        "role_digest": plan.get("digest"),
        "agent": {"name": agent.get("name"), "digest": agent.get("digest")} if agent else None,
        "adapter_version": adapter.get("version"),
        "fallback": {k: fallback.get(k) for k in ("primary", "taken", "skipped")}
        if fallback else None,
    }


def reported_model(meta: dict) -> str | None:
    """The model an ACP agent reported running a session with (#752, #1149), or ``None``.

    The model its last ACP usage update named (:func:`usage_model`), which is the
    one that actually ran; a harness may run a different model than the one asked
    for (Claude Code swaps ``haiku`` for sonnet in plan mode). An agent that sent
    no model in a usage update falls back to :func:`requested_model`.
    """
    return usage_model(meta) or requested_model(meta)


def usage_model(meta: dict) -> str | None:
    """The last model an ACP usage update named, per ``usage_summary`` segment (#1149)."""
    summary = meta.get("usage_summary") if isinstance(meta, dict) else None
    rows = summary.get("segments") if isinstance(summary, dict) else None
    found = None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("model"), str) and row["model"]:
            found = row["model"][:200]
    return found


def _applied_model(meta: dict) -> str | None:
    role = meta.get("role") if isinstance(meta.get("role"), dict) else {}
    for applied in (role.get("acp_options"), meta.get("acp_options")):
        if isinstance(applied, dict) and isinstance(applied.get("model"), str) and applied["model"]:
            return applied["model"][:200]
    return None


def model_mismatch(meta: dict) -> dict | None:
    """``{"requested", "reported"}`` when the harness ran another model than Garuda set (#1149).

    Only a model Garuda set (an applied ``acp_options`` model) is compared, and only
    against a model a usage update named; names are compared with
    :func:`garuda.flows.review.same_model`, so an alias of the model that ran is no
    mismatch. ``None`` otherwise; never raises.
    """
    if not isinstance(meta, dict):
        return None
    try:
        requested, ran = _applied_model(meta), usage_model(meta)
        if not requested or not ran:
            return None
        from garuda.flows.review import same_model

        return None if same_model(requested, ran) else {"requested": requested, "reported": ran}
    except Exception:
        return None


def requested_model(meta: dict) -> str | None:
    """The model a session asked for and the agent confirmed selecting (#752), or ``None``.

    A model Garuda set is the one the agent confirmed selecting (the applied
    ``acp_options``); otherwise the ``model`` option's current value the agent
    offered at ``session/new`` (``acp_session``), i.e. its own choice.
    """
    if not isinstance(meta, dict):
        return None
    if (applied := _applied_model(meta)) is not None:
        return applied
    acp = meta.get("acp_session")
    options = acp.get("config_options") if isinstance(acp, dict) else None
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict) and option.get("id") == "model":
            current = option.get("current")
            return current[:200] if isinstance(current, str) and current else None
    return None


def _timings(receipt: dict) -> dict:
    duration = receipt.get("duration_ms")
    return {"started_at": receipt.get("started_at"), "finished_at": receipt.get("finished_at"),
            "duration_ms": duration if type(duration) is int else None}


def _attempt(receipt: dict) -> dict:
    """One step attempt as a receipt recorded it. ``delta`` is whether the workspace
    version moved during the step; ``None`` when a version was not recorded."""
    before, after = receipt.get("workspace_version_before"), receipt.get("workspace_version_after")
    no_edits = receipt.get("no_edits") or {}
    return {
        "attempt": receipt.get("attempt"), "role": receipt.get("role"),
        **_ran(receipt.get("role_plan")),
        "session_id": receipt.get("session_id") or receipt.get("session"),
        "status": receipt.get("status") or receipt.get("state"),
        "success": receipt.get("success"),
        "recorded_at": receipt.get("recorded_at"),
        **_timings(receipt),
        "inputs": [_ref(r) for r in receipt.get("inputs") or []],
        "outputs": [_ref(r) for r in receipt.get("outputs") or []],
        "members": [{**{k: m.get(k) for k in ("role", "session_id", "success")},
                     **_ran(m.get("role_plan")),
                     **({"readonly_tier": "separated"}
                        if m.get("readonly_tier") == "separated" else {})}
                    for m in receipt.get("members") or []],
        # The opt-in separated read-only tier (#1137): present only when it ran.
        **({"readonly_tier": "separated"}
           if receipt.get("readonly_tier") == "separated" else {}),
        "delta": None if before is None or after is None else before != after,
        "no_edits": no_edits.get("result"),
        "stop": receipt.get("stop"),
        # The pause kind when this attempt stopped on one of the engine's resumable pauses
        # (deadline, silence, no progress, turn budget, refusal); ``None`` otherwise, so a
        # failed step is never drawn as paused.
        "pause": _attempt_pause(receipt),
        "turn_loop": _turn_loop(receipt),
        # What the attempt cost and how much context it used (#832); ``None`` for a
        # receipt written before it.
        "measure": receipt.get("measure") if isinstance(receipt.get("measure"), dict) else None,
        # A delegate step's attempt: its rounds (lead decision, tasks, workers) and final turn.
        **(_delegate_attempt(receipt) if receipt.get("kind") == "delegate" else {}),
        # An orchestrate step's attempt (#1237): its settings, rounds and sessions.
        **(_orchestrate_attempt(receipt) if receipt.get("kind") == "orchestrate" else {}),
        # A check step's attempt (#1138): its measured result, exit code and command.
        **({"check": receipt["check"]} if receipt.get("kind") == "check"
           and isinstance(receipt.get("check"), dict) else {}),
        # A parallel group's combined requirements table (#1174); only when one was built.
        **_requirements(receipt),
    }


def _requirements(receipt: dict) -> dict:
    if not isinstance(receipt.get("requirements"), dict) and not receipt.get("requirements_gate"):
        return {}
    from garuda.flows.requirements import attempt_view

    return {"requirements": attempt_view(receipt)}


def _delegate_attempt(receipt: dict) -> dict:
    """A delegate attempt's own fields: its settings (lead and worker roles, bounds), the
    worker role, its rounds and final lead turn as recorded, and its lead sessions (every
    ``lead-<turn>`` member, a repair session included, with its status and Garuda's stop
    code when it did not settle)."""
    settings = receipt.get("delegate") if isinstance(receipt.get("delegate"), dict) else {}
    worker = receipt.get("worker_role_plan")
    members = receipt.get("members") if isinstance(receipt.get("members"), list) else []
    rounds = receipt.get("rounds") if isinstance(receipt.get("rounds"), list) else []

    def sessions(prefix: str) -> list[dict]:
        return [{"label": m.get("role"), "session_id": m.get("session_id"),
                 "status": m.get("status"), "reason": m.get("reason"),
                 "reused_from": m.get("reused_from")}
                for m in members
                if isinstance(m, dict) and str(m.get("role") or "").startswith(prefix)]

    citation = receipt.get("citation")
    combined = receipt.get("combine")
    return {"kind": "delegate",
            # An editing step (#1136): its mode and what the combine did (applied,
            # refused with Garuda's code, or not applied and why), as recorded.
            "mode": "edit" if settings.get("mode") == "edit" else "research",
            "combine": ({k: combined.get(k) for k in ("status", "reason", "code", "message",
                                                       "paths")}
                        if isinstance(combined, dict) else None),
            "delegate": {k: settings.get(k) for k in ("lead", "worker", "citer", "max_workers",
                                                       "max_rounds")},
            "worker_role": (worker.get("name") if isinstance(worker, dict) else None)
            or settings.get("worker"),
            "rounds": [r for r in rounds if isinstance(r, dict)],
            "final": receipt.get("final") if isinstance(receipt.get("final"), dict) else None,
            "leads": sessions("lead-"),
            # The citation pass (a citer is set): its outcome and sessions.
            "citation": ({k: citation.get(k) for k in ("role", "status", "repaired", "reason",
                                                       "reused_from")}
                         | {"sessions": sessions("citer")}
                         if isinstance(citation, dict) else None)}


def _orchestrate_attempt(receipt: dict) -> dict:
    """An orchestrate attempt's own block: the lead and agents, the rounds with every
    task (who, on what, status, files changed), the lead's last turn, the session
    count, what a resume reused and what was combined, as recorded."""
    settings = receipt.get("orchestrate") if isinstance(receipt.get("orchestrate"), dict) else {}
    agents = settings.get("agents") if isinstance(settings.get("agents"), dict) else {}
    rounds = receipt.get("rounds") if isinstance(receipt.get("rounds"), list) else []

    def block(key: str) -> dict | None:
        return receipt[key] if isinstance(receipt.get(key), dict) else None

    return {"kind": "orchestrate", "orchestrate": {
        "lead": settings.get("lead"),
        "agents": {name: {k: agent.get(k) for k in ("role", "web")}
                   for name, agent in agents.items() if isinstance(agent, dict)},
        "max_rounds": settings.get("max_rounds"), "max_parallel": settings.get("max_parallel"),
        "rounds": [r for r in rounds if isinstance(r, dict)], "final": block("final"),
        "sessions": receipt.get("sessions"), "reused": block("reused"),
        "combine": block("combine"), "warning": block("warning")}}


#: The stop code a usage-limit pause records (``flows.quota_recovery`` and the engine raise
#: it by this literal; neither exports a constant for it).
QUOTA_STOP = "flow.quota_wait"
QUOTA_WAIT = "waiting-for-quota"


def pause_kinds() -> dict[str, str]:
    """``{stop code: pause kind}`` for the stops a flow pauses on, from the engine's own
    constants: its liveness stops, a long step's loop stops and an interrupted step
    (``flow.interrupted``, kind ``interrupted``: SIGTERM or Ctrl-C stopped it after its
    worker and every descendant were proved closed), each kept only while the engine lists
    it in ``RESUMABLE_CHECKED_STOPS`` (so ``flow resume`` runs the step again). An ordinary
    failed step is resumable too, but it is a failure, not a pause."""
    from garuda.flows.engine import (
        INFRA_WAIT_STOP,
        INTERRUPTED_STOP,
        LIVENESS_STOPS,
        RESUMABLE_CHECKED_STOPS,
    )
    from garuda.flows.long_step import LOOP_STOPS

    kinds = {code: kind for kind, code in LIVENESS_STOPS.items()}
    for code in LOOP_STOPS:
        kinds.setdefault(code, code.removeprefix("flow.step_"))
    kinds[INTERRUPTED_STOP] = "interrupted"
    kinds[INFRA_WAIT_STOP] = "infra"
    return {code: kind for code, kind in kinds.items() if code in RESUMABLE_CHECKED_STOPS}


def _attempt_pause(receipt: dict) -> str | None:
    stop = receipt.get("stop")
    code = stop.get("code") if isinstance(stop, dict) else None
    if receipt.get("status") != "stopped" or not isinstance(code, str):
        return None
    return pause_kinds().get(code)


def quota_limit(meta: dict) -> dict:
    """When a usage-limit pause resets, from the quota-recovery record (``reset_at``) or the
    stop's own cause (``cause.limit.resets_at``), with the limit window; ``None`` values
    when neither recorded it."""
    recovery = meta.get("quota_recovery") if isinstance(meta.get("quota_recovery"), dict) else {}
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    cause = stop.get("cause") if isinstance(stop.get("cause"), dict) else {}
    limit = cause.get("limit") if isinstance(cause.get("limit"), dict) else {}

    def stamp(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    reset = stamp(recovery.get("reset_at"))
    if reset is None:
        reset = stamp(limit.get("resets_at"))
    window = recovery.get("rate_limit_type") or limit.get("rate_limit_type")
    return {"reset_at": reset, "rate_limit_type": window if isinstance(window, str) else None,
            "source": recovery.get("quota_source") if isinstance(recovery.get("quota_source"), str)
            else None}


def _limit_failure(meta: dict, stop) -> dict | None:
    """A checked flow's usage-limit stop as Garuda before the checked quota wait recorded
    it: ``flow.step_failed`` whose cause is a harness usage limit (a checked limit stop is
    ``flow.quota_wait`` now). Its validated reset and window (``{}`` when the harness
    reported neither), or ``None`` for any other stop."""
    from garuda.acp.protocol import rate_limit_fields
    from garuda.flows.engine import LIMIT_CAUSE_CODES

    if meta.get("flow_state") != "stopped" or not isinstance(stop, dict) \
            or stop.get("code") != "flow.step_failed":
        return None
    cause = stop.get("cause") if isinstance(stop.get("cause"), dict) else {}
    if cause.get("code") not in LIMIT_CAUSE_CODES:
        return None
    limit = rate_limit_fields(cause.get("limit"), validated=True)
    return {"reset_at": limit.get("resets_at"), "rate_limit_type": limit.get("rate_limit_type")}


def _quota_action(flow: str, reset_at, *, automatic: bool) -> str:
    """What happens next for a usage-limit pause, in one sentence."""
    if automatic:
        return "resumes after the reset"
    when = f"after {_iso(reset_at)}" if type(reset_at) in (int, float) else "after the limit resets"
    return f"run `garuda flow resume {flow}` {when}"


def flow_pause(meta: dict) -> dict | None:
    """Why a stopped flow is paused on a resumable stop, from its recorded fields, or ``None``:
    ``{"kind": "quota", ...}`` (with the reset time and window when recorded) for a
    usage-limit wait, else ``{"kind": <pause kind>}`` for a flow stopped on one of
    :func:`pause_kinds`. The recorded ``outcome`` is left as stored: the run ended without
    completing, and ``garuda flow resume`` continues it.

    A quota pause also says what happens next: ``resume`` is ``automatic`` while quota
    recovery waits for the reset (an unchecked ``flow.quota_wait``) or while the live
    process of a checked flow waits for it itself (its ``flow_quota_wait`` record names a
    live owner, :mod:`garuda.flows.checked_quota`), and ``manual`` otherwise; ``action``
    is the sentence (``resumes after the reset``, or ``run `garuda flow resume FLOW`
    after <reset>``). A checked flow's usage-limit stop recorded as ``flow.step_failed``
    with cause ``harness.limit_reached`` (before the checked quota wait) is a quota pause
    too, with ``resume: manual``."""
    if meta.get("kind") != "flow":
        return None
    recovery = meta.get("quota_recovery")
    stop = meta.get("flow_stop")
    code = stop.get("code") if isinstance(stop, dict) else None
    flow = str(meta.get("session_id") or "FLOW_ID")
    waiting = isinstance(recovery, dict) and recovery.get("state") == QUOTA_WAIT
    if code == QUOTA_STOP and meta.get("flow_state") == "stopped" and not waiting:
        from garuda.flows.checked_quota import live_waiter

        waiting = live_waiter(meta) is not None
    if waiting or code == QUOTA_STOP:
        # The reset time and window only when recorded (a Codex wait records neither).
        found = {k: v for k, v in quota_limit(meta).items() if v is not None}
        return {"kind": "quota", **found, "resume": "automatic" if waiting else "manual",
                "action": _quota_action(flow, found.get("reset_at"), automatic=waiting)}
    limit = _limit_failure(meta, stop)
    if limit is not None:
        return {"kind": "quota", **{k: v for k, v in limit.items() if v is not None},
                "resume": "manual",
                "action": _quota_action(flow, limit["reset_at"], automatic=False)}
    kinds = pause_kinds()
    if meta.get("flow_state") == "stopped" and kinds.get(code) == "infra":
        # A network, provider or harness-crash wait (#1051): automatic while the process
        # that stopped waits to run the step again, else `garuda flow resume`.
        from garuda.flows.infra_wait import live_waiter

        waiter = live_waiter(meta)
        at = (waiter or {}).get("resume_at")
        return {"kind": "infra", "resume": "automatic" if waiter else "manual",
                **({"resume_at": at} if isinstance(at, (int, float)) else {}),
                "action": ("runs the step again after its wait" if waiter
                           else f"run `garuda flow resume {flow}`")}
    if meta.get("flow_state") == "stopped" and code in kinds:
        return {"kind": kinds[code]}
    return None


def _turn_loop(receipt: dict) -> dict | None:
    """A long step's turn-loop facts as its receipt recorded them (#842), or ``None`` when
    it ran one plain turn. A count of the wrong type reads ``None`` (unknown), never 0.

    ``source`` is ``loop`` when the finished loop reported the counts and
    ``progress`` when they were recovered from the attempt's progress records
    because it was interrupted (SIGTERM, or a crash a resume continued); then
    ``last_decision`` and ``last_turn_at`` are the last recorded turn's
    (``None`` for a loop's report)."""
    if not any(key in receipt for key in ("turns", "rotations", "continuations", "repairs")):
        return None

    def count(value):
        return value if type(value) is int and value >= 0 else None

    def text(value, limit):
        return " ".join(value.split())[:limit] if isinstance(value, str) and value else None

    repairs = receipt.get("repairs")
    natives = receipt.get("harness_sessions")
    recovered = receipt.get("turn_loop_source") == "progress"
    return {"turns": count(receipt.get("turns")), "rotations": count(receipt.get("rotations")),
            "continuations": count(receipt.get("continuations")),
            "repairs": len(repairs) if isinstance(repairs, list) else None,
            "repair_outcomes": [r.get("outcome") for r in repairs if isinstance(r, dict)]
            if isinstance(repairs, list) else [],
            "harness_sessions": len(natives) if isinstance(natives, list) else None,
            "source": "progress" if recovered else "loop",
            "last_decision": text(receipt.get("last_turn_decision"), 20) if recovered else None,
            "last_turn_at": text(receipt.get("last_turn_at"), 40) if recovered else None}


def inbox(store, *, limit: int = 200) -> list[dict]:
    """Every pending approval across active sessions, oldest session first."""
    from garuda.runtime.session_state import ACTIVE_WORK

    out = []
    for meta in reversed(store.list_sessions(limit=limit)):
        session_id = meta.get("session_id") or ""
        if effective_state(meta).get("work") not in ACTIVE_WORK:
            continue
        for request in approvals(store, session_id):
            out.append({"session_id": session_id, "name": meta.get("name"),
                        "task": meta.get("task"), **request})
    return out


def flow(store, session_id: str, meta: dict | None = None, *, receipts: list[dict] | None = None) -> dict | None:
    """A flow session's steps, attempts, receipts and review outcome, or ``None``."""
    meta = meta if meta is not None else store.load_meta(session_id)
    if meta.get("kind") != "flow":
        return None
    from garuda.core.session_records import RecordError
    from garuda.core.starter_evidence import flow_receipt_shape, flow_steps, selected_flow_records

    declared = flow_steps(meta)
    declarations_known = declared is not None
    receipts_known = declarations_known
    journal_coverage = "unknown"
    if not declarations_known:
        declared, receipts = [], []
    if receipts is None:
        try:
            receipts, coverage = selected_flow_records(
                store, session_id, declared, expected_project_id=meta.get("project_id"),
            )
            receipts_known = (coverage["total_records"] is not None
                              and not coverage["unreadable_records"]
                              and not coverage["missing_records"])
            journal_coverage = coverage["journal"]
        except (RecordError, OSError, ValueError, TypeError):
            receipts = []
            receipts_known = False
    if not isinstance(receipts, list):
        receipts, receipts_known = [], False
    valid = [receipt for receipt in receipts if flow_receipt_shape(receipt, declared)]
    receipts_known = receipts_known and len(valid) == len(receipts)
    receipts = valid
    steps = []
    edges = []
    for step in declared:
        mine = [r for r in receipts if r.get("step") == step]
        attempts = [_attempt(r) for r in mine]
        epochs = {r.get("attempt"): _run_epoch(r) for r in mine}
        for attempt in attempts:
            number = attempt["attempt"]
            previous = next((a for a in attempts if a["attempt"] == number - 1), None)
            attempt["ran_as"] = _ran_as(previous, epochs.get(number - 1), epochs.get(number))
        for attempt in attempts:
            for ref in attempt["inputs"]:
                # Which attempt consumed it, and of which producing attempt: two rounds pass
                # two different patches along the same pair of steps, and a list of edges
                # with nothing else to tell them apart read as a duplicate (#856 finding 2).
                edge = {"from_step": ref["producer_step"], "to_step": step, "type": ref["type"],
                        "digest": ref["digest"], "from_attempt": ref["attempt"],
                        "to_attempt": attempt["attempt"]}
                if edge not in edges:
                    edges.append(edge)
        steps.append({"id": step, "attempts": attempts})
    flow_meta = meta.get("flow")
    in_flight = _in_flight_or_none(store, session_id, meta)
    if in_flight is not None:
        in_flight["ran_as"] = _in_flight_ran_as(store, session_id, in_flight, steps, receipts)
    return {"name": flow_meta.get("name") if isinstance(flow_meta, dict) else None,
            "state": meta.get("flow_state"),
            "steps": steps, "edges": edges,
            "coverage": {"declarations": "complete" if declarations_known else "unknown",
                         "receipts": "complete" if receipts_known else "unknown",
                         "journal": journal_coverage},
            "stop": _flow_stop(meta.get("flow_stop")),
            # Own field: a review verdict is advice about the work, not verification of it.
            "review": meta.get("review"), "quota_recovery": meta.get("quota_recovery"),
            # How much of the change set each approving review saw (#851): partial, complete
            # or unknown, by reviewed step.
            "review_coverage": _review_coverage(meta.get("review_approvals")),
            # The receipts' per-attempt measures, totalled (#832): the same figure as
            # `flow show --json`'s summary.measure. Adapter-reported cost, never metered.
            "measure": _measure_total(steps),
            # What the running (or paused) step is doing now; additive.
            "in_flight": in_flight}


def _owner_epoch(record) -> str | None:
    owner = record.get("parent_owner") if isinstance(record, dict) else None
    epoch = owner.get("epoch") if isinstance(owner, dict) else None
    return epoch if isinstance(epoch, str) and epoch else None


def _run_epoch(receipt: dict) -> str | None:
    """The lease epoch an owned attempt ran under: its closure's ``parent_owner.epoch``.

    The flow's workspace lease carries it, so the attempts of one run share it and a
    resume, which takes the lease again, runs under a new one. ``None`` for an attempt
    without owned closure evidence (a terminal run, an older receipt).
    """
    return _owner_epoch(receipt.get("closure"))


def _ran_as(previous: dict | None, previous_epoch: str | None, epoch: str | None) -> str | None:
    """Why an owned step attempt after the first ran, from the records alone.

    ``"retry"``: the step's previous attempt ran under the same owner epoch (the same
    run) and stopped with a stop the engine retries (``RETRYABLE_STOPS``, not a settled
    refusal), so the engine ran this one for the step's ``retries``. ``"resume"``: the
    previous attempt ran under another epoch, so a resume ran this one. ``None``: the first
    attempt, or not known from the records (no owned closure on either attempt, or a same-run
    attempt after a stop the engine never retries, such as a review round).
    """
    if previous is None or previous_epoch is None or epoch is None:
        return None
    if previous_epoch != epoch:
        return "resume"
    try:
        from garuda.flows.engine import RETRYABLE_STOPS
    except ImportError:  # pragma: no cover - the engine moved: unknown, never a guess
        return None
    stop = previous.get("stop") if isinstance(previous.get("stop"), dict) else {}
    if previous.get("status") == "stopped" and stop.get("code") in RETRYABLE_STOPS and stop.get("refused") is not True:
        return "retry"
    return None


def _in_flight_ran_as(store, session_id: str, live: dict, steps: list[dict],
                      receipts: list[dict]) -> str | None:
    """``_ran_as`` for the attempt in flight, whose epoch its owned launch record names."""
    step, attempt = live.get("step"), live.get("attempt")
    if not isinstance(step, str) or type(attempt) is not int or attempt < 2:
        return None
    previous = next((a for s in steps if s["id"] == step for a in s["attempts"]
                     if a["attempt"] == attempt - 1), None)
    receipt = next((r for r in receipts if r.get("step") == step
                    and r.get("attempt") == attempt - 1), None)
    try:
        from garuda.flows import launches

        record = launches.read(Path(store.session_dir(session_id)) / "flow", step, attempt)
    except Exception:  # noqa: BLE001 - unknown, never a guess
        return None
    return _ran_as(previous, _run_epoch(receipt) if receipt else None, _owner_epoch(record))


def _measure_total(steps: list[dict]) -> dict:
    from garuda.flows.measure import flow_total

    return flow_total([attempt for step in steps for attempt in step["attempts"]])


def _review_coverage(approvals) -> dict[str, str]:
    if not isinstance(approvals, dict):
        return {}
    return {str(step): (record.get("coverage") if record.get("coverage") in
                        ("partial", "complete", "unknown") else "unknown")
            for step, record in approvals.items() if isinstance(record, dict)}


def _in_flight_or_none(store, session_id: str, meta: dict) -> dict | None:
    try:
        return flow_in_flight(store, session_id, meta)
    except Exception:  # noqa: BLE001 - a live view never fails the read model
        return None


#: Flow states a step is paused (or stopped) in, with a recorded ``flow_stop``.
_PAUSED_STATES = frozenset({"stopped", "interrupted", "quarantined"})
#: Bound on the part of a progress file the live view reads (its tail).
_PROGRESS_TAIL = 256 * 1024
#: How many of the attempt's latest turns the live view lists (``recent_turns``).
_RECENT_TURNS = 10
#: The share of a silence limit at which a running step's ``silence_state`` warns.
_SILENCE_WARN = 0.8


def _iso(epoch: float | None) -> str | None:
    import datetime as _dt

    if epoch is None:
        return None
    return _dt.datetime.fromtimestamp(epoch, _dt.timezone.utc).isoformat(timespec="seconds")


def _epoch(value) -> float | None:
    import datetime as _dt

    if not isinstance(value, str):
        return None
    try:
        return _dt.datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _mtime(path) -> float | None:
    try:
        return path.stat().st_mtime
    except (OSError, ValueError):
        return None


#: How much of a progress file's first record is read (an orchestrate step's settings).
_PROGRESS_HEAD = 1 << 20


def _progress_tail(path) -> list[dict]:
    """A progress file's last records (``progress/<step>-<attempt>.jsonl``), read only."""
    import json
    import os

    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(0, size - _PROGRESS_TAIL))
            data = handle.read(_PROGRESS_TAIL)
    except OSError:
        return []
    rows = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a torn first or last line
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _session_silence(path) -> dict | None:
    """The silence limits each external harness session of a running ``orchestrate``
    attempt has (#1252), from its progress file's first record; None for every other
    step, without limits, and for an attempt recorded before."""
    import json
    import os

    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            row = json.loads(handle.readline(_PROGRESS_HEAD))
    except (OSError, ValueError):
        return None
    found = row.get("silence") if isinstance(row, dict) and "orchestrate" in row else None
    if not isinstance(found, dict):
        return None
    out = {key: found[key] for key in ("silence_sec", "tool_silence_sec")
           if type(found.get(key)) in (int, float) and found[key] > 0}
    return {**out, "external_only": found.get("external_only") is True} if out else None


def flow_in_flight(store, flow_session: str, meta: dict | None = None) -> dict | None:
    """What a flow's current step attempt is doing now, or ``None``.

    Shared by ``garuda flow show`` (and its ``--json`` ``live``) and the
    dashboard. Read only: it reads the flow journal's open intent, the
    attempt's launch record and progress file, the step session's meta and the
    modification times of its records; it takes no lease or lock and writes
    nothing. ``None`` when no attempt is open and the flow is not paused.

    Fields: ``state`` (the flow's), ``process`` (the flow's recorded process,
    checked against its owner), ``step``, ``attempt``, ``started_at``,
    ``session_id`` (the in-flight Garuda step session), ``harness_sessions``,
    ``turns``, ``rotations``, ``continuations``, ``last_turn_at``,
    ``last_decision``, ``last_stop_reason``, ``context_used``, ``context_size``,
    ``last_note``, ``last_activity_at``, ``idle_sec``, ``deadline_at``,
    ``progress`` (the progress file, relative to the flow directory),
    ``last_checkpoint`` and ``paused`` (``{code, step, message, reset_at}`` when
    the flow is stopped with a recorded reason: a quota wait, a step deadline,
    silence or no progress, ...). Unknown facts are ``None``.

    ``running`` is whether the attempt is in flight now: its intent is open and
    the flow's process is not known to be gone (``process`` not ``exited`` or
    ``missing``). A paused or stopped flow's view describes its last attempt
    with ``running: false``; so does an open attempt whose process died.

    ``session_silence`` is there only for an ``orchestrate`` step with silence limits
    (#1252): ``{silence_sec?, tool_silence_sec?, external_only}``, the limits each of its
    harness sessions has. They are per session, so no idle time is judged against them.

    Silence (#856): ``silence_limit_sec`` and ``tool_silence_limit_sec`` (the
    step's effective ``limits.silence_min`` / ``tool_silence_min`` in seconds,
    ``None`` when not set), ``tool_in_flight`` and ``approval_parked`` (from the
    attempt's status file, :mod:`garuda.flows.live_status`; ``None`` without
    one) and ``silence_state``: ``ok``, ``tool_running``, ``approval_parked``,
    ``warn`` (``idle_sec`` at least 80% of the limit that applies now) or
    ``over``; ``None`` unless the attempt is ``running``. ``recent_turns`` lists the
    attempt's last turns, newest last (at most 10, from the progress file's
    tail): ``turn``, ``harness_session``, ``decision``, ``stop_reason``,
    ``elapsed_sec``, ``changed_total``, ``context_used`` and ``at``.
    """
    import json
    import time

    meta = meta if meta is not None else store.load_meta(flow_session)
    if not isinstance(meta, dict) or meta.get("kind") != "flow":
        return None
    flow_dir = Path(store.session_dir(flow_session)) / "flow"
    entries = []
    try:
        for line in (flow_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    except OSError:
        entries = []
    settled = {(e.get("step"), e.get("attempt")) for e in entries if e.get("event") == "receipt"}
    open_intent = None
    for entry in entries:
        key = (entry.get("step"), entry.get("attempt"))
        if (entry.get("event") == "intent" and isinstance(key[0], str) and type(key[1]) is int
                and key not in settled
                and not (flow_dir / "receipts" / f"{key[0]}-{key[1]}.json").exists()):
            open_intent = entry
    state = meta.get("flow_state")
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else None
    paused = None
    if state in _PAUSED_STATES and stop and stop.get("code"):
        cause = stop.get("cause") if isinstance(stop.get("cause"), dict) else {}
        limit = cause.get("limit") if isinstance(cause.get("limit"), dict) else {}
        recovery = meta.get("quota_recovery") if isinstance(meta.get("quota_recovery"), dict) else {}
        reset = limit.get("resets_at") or recovery.get("reset_at")
        paused = {**_bounded_fields(stop, (("code", 120), ("step", 80), ("message", 500))),
                  "reset_at": reset if type(reset) is int else None,
                  "next_check": (recovery.get("next_check")
                                 if type(recovery.get("next_check")) in (int, float) else None)}
    if open_intent is None and paused is None:
        return None
    step = open_intent.get("step") if open_intent else (stop or {}).get("step")
    attempt = open_intent.get("attempt") if open_intent else None
    if open_intent is None and isinstance(step, str):
        tried = [e.get("attempt") for e in entries
                 if e.get("event") == "intent" and e.get("step") == step and type(e.get("attempt")) is int]
        attempt = max(tried) if tried else None
    process = effective_state(meta).get("process")
    out: dict[str, Any] = {
        "state": state, "process": process,
        "running": open_intent is not None and process not in ("exited", "missing"),
        "step": step if isinstance(step, str) else None, "attempt": attempt,
        "started_at": open_intent.get("at") if open_intent else None,
        "session_id": None, "harness_sessions": None, "turns": None, "rotations": None,
        "continuations": None, "last_turn_at": None, "last_decision": None,
        "last_stop_reason": None, "context_used": None, "context_size": None, "last_note": None,
        "last_activity_at": None, "idle_sec": None, "deadline_at": None, "progress": None,
        "last_checkpoint": None, "paused": paused, "silence_limit_sec": None,
        "tool_silence_limit_sec": None, "tool_in_flight": None, "approval_parked": None,
        "silence_state": None, "recent_turns": []}
    activity = []
    if isinstance(out["step"], str) and type(attempt) is int:
        from garuda.flows import launches

        launched = launches.read(flow_dir, out["step"], attempt) or {}
        session_id = launched.get("session_id")
        if isinstance(session_id, str):
            out["session_id"] = session_id
            out["started_at"] = out["started_at"] or launched.get("started_at")
        progress = flow_dir / "progress" / f"{out['step']}-{attempt}.jsonl"
        rows = _progress_tail(progress)
        if rows:
            out["progress"] = f"progress/{progress.name}"
            activity.append(_mtime(progress))
        from garuda.flows.delegate import progress_path

        silence = _session_silence(progress_path(flow_dir, out["step"], attempt))
        if silence is not None:
            out["session_silence"] = silence
        turns = [r for r in rows if type(r.get("turn")) is int]
        if out["session_id"] is None:
            start = next((r for r in rows if r.get("event") == "start"), {})
            if isinstance(start.get("session_id"), str):
                out["session_id"] = start["session_id"]
        if turns:
            last = turns[-1]
            out.update(turns=last["turn"],
                       harness_sessions=last.get("session") if type(last.get("session")) is int else None,
                       rotations=sum(1 for r in turns if r.get("decision") == "rotate"),
                       continuations=sum(1 for r in turns if r.get("decision") == "next"),
                       last_turn_at=last.get("at") if isinstance(last.get("at"), str)
                       else _iso(_mtime(progress)),
                       last_decision=last.get("decision"), last_stop_reason=last.get("stop_reason"),
                       last_note=(" ".join(str(last["note"]).split())[:300]
                                  if isinstance(last.get("note"), str) else None))
            context = next((r["context"] for r in reversed(turns) if isinstance(r.get("context"), dict)), None)
            if context:
                out["context_used"] = context.get("used")
                out["context_size"] = context.get("size")
            out["recent_turns"] = [_recent_turn(r) for r in turns[-_RECENT_TURNS:]]
        if out["running"]:
            from garuda.flows import live_status

            status = live_status.read(live_status.path(flow_dir, out["step"], attempt))
            if status is not None:
                out["tool_in_flight"] = status["tool_in_flight"]
                out["approval_parked"] = status["approval_parked"]
        if out["session_id"] is not None:
            try:
                step_dir = Path(store.session_dir(out["session_id"]))
                child = store.load_meta(out["session_id"])
            except Exception:  # noqa: BLE001 - a session not begun yet, or unreadable
                step_dir, child = None, {}
            if step_dir is not None:
                for name in ("acp-events.jsonl", "events.jsonl", "meta.json"):
                    activity.append(_mtime(step_dir / name))
            limits = child.get("limits") if isinstance(child, dict) else None
            deadline = limits.get("deadline_sec") if isinstance(limits, dict) else None
            for key, field in (("silence_sec", "silence_limit_sec"),
                               ("tool_silence_sec", "tool_silence_limit_sec")):
                value = limits.get(key) if isinstance(limits, dict) else None
                if type(value) in (int, float) and value > 0:
                    out[field] = value
            started = _epoch(out["started_at"])
            if type(deadline) in (int, float) and started is not None and open_intent is not None:
                out["deadline_at"] = _iso(started + deadline)
    known = [t for t in activity if t is not None]
    if known and open_intent is not None:
        out["last_activity_at"] = _iso(max(known))
        out["idle_sec"] = max(0, int(time.time() - max(known)))
    if out["running"]:
        out["silence_state"] = silence_state(out)
    try:
        from garuda.flows.checkpoints import listing

        rows = listing(flow_dir)
    except Exception:  # noqa: BLE001 - a shared-checkout flow has none
        rows = []
    if rows:
        last = rows[-1]
        out["last_checkpoint"] = {key: last.get(key) for key in
                                  ("n", "step", "attempt", "label", "at", "pruned")}
    return out


def _recent_turn(row: dict) -> dict:
    """One ``recent_turns`` entry from a progress turn record; unknown facts are None."""
    def number(value):
        return value if type(value) in (int, float) else None

    context = row.get("context") if isinstance(row.get("context"), dict) else {}
    return {"turn": row["turn"],
            "harness_session": row.get("session") if type(row.get("session")) is int else None,
            "decision": " ".join(row["decision"].split())[:20] if isinstance(row.get("decision"), str) else None,
            "stop_reason": (" ".join(row["stop_reason"].split())[:40]
                            if isinstance(row.get("stop_reason"), str) else None),
            "elapsed_sec": number(row.get("elapsed_sec")),
            "changed_total": row.get("changed_total") if type(row.get("changed_total")) is int else None,
            "context_used": context.get("used") if type(context.get("used")) is int else None,
            "at": row.get("at") if isinstance(row.get("at"), str) else None}


def silence_state(live: dict) -> str:
    """A running step's silence judgement (#856) from its ``flow_in_flight`` fields.

    A parked approval never counts as silence. Otherwise the limit that applies
    now is ``tool_silence_limit_sec`` while a tool call is in flight and
    ``silence_limit_sec`` otherwise: ``over`` at it, ``warn`` from 80% of it,
    else ``tool_running`` or ``ok``. Without a limit or a known idle time it is
    ``tool_running`` or ``ok``.
    """
    if live.get("approval_parked"):
        return "approval_parked"
    tool = bool(live.get("tool_in_flight"))
    limit = live.get("tool_silence_limit_sec") if tool else live.get("silence_limit_sec")
    idle = live.get("idle_sec")
    if type(limit) in (int, float) and limit > 0 and type(idle) in (int, float):
        if idle >= limit:
            return "over"
        if idle >= _SILENCE_WARN * limit:
            return "warn"
    return "tool_running" if tool else "ok"


def _flow_step(record) -> dict | None:
    """``{flow_session, step, attempt}`` as a step session recorded them, or ``None``."""
    if not isinstance(record, dict) or not isinstance(record.get("flow_session"), str):
        return None
    step, attempt = record.get("step"), record.get("attempt")
    return {"flow_session": record["flow_session"][:128],
            "step": step[:80] if isinstance(step, str) else None,
            "attempt": attempt if type(attempt) is int else None}


def _bounded_fields(record: dict, limits) -> dict:
    return {key: (" ".join(str(record[key]).split())[:limit] if record.get(key) else None)
            for key, limit in limits}


def _flow_stop(stop) -> dict | None:
    """Why a stopped flow stopped: its recorded code, step, message and, for a failed
    step, the step session's own cause (#749), bounded."""
    if not isinstance(stop, dict) or not stop.get("code"):
        return None
    cause = stop.get("cause")
    limit = cause.get("limit") if isinstance(cause, dict) else None
    return {**_bounded_fields(stop, (("code", 120), ("step", 80), ("message", 500))),
            "cause": (_bounded_fields(cause, (("code", 120), ("detail", 500)))
                      if isinstance(cause, dict) and any(cause.get(k) for k in ("code", "detail"))
                      else None),
            # A usage-limit pause (flow.quota_wait): when the limit resets and its window.
            "limit": ({"resets_at": limit.get("resets_at")
                       if isinstance(limit.get("resets_at"), (int, float))
                       and not isinstance(limit.get("resets_at"), bool) else None,
                       "rate_limit_type": limit.get("rate_limit_type")
                       if isinstance(limit.get("rate_limit_type"), str) else None}
                      if isinstance(limit, dict) else None)}


def _spend(meta: dict) -> dict | None:
    """Project recorded native tree spend without reconstructing or repairing it.

    Missing evidence is distinct from a malformed snapshot. Known dollars remain
    visible as a lower bound when reservations or provenance leave cost unknown.
    """
    if "spend_gate" not in meta:
        return None
    snapshot = meta["spend_gate"]
    unreadable = {"state": "unreadable"}
    if not isinstance(snapshot, dict) or any(k not in snapshot for k in SPEND_REQUIRED_FIELDS):
        return unreadable
    # Refusals are projected but not inherited; their diagnostic count is optional too.
    optional = (*SPEND_OPTIONAL_COUNTERS, "refused")
    snapshot = {**snapshot, **{k: snapshot.get(k, 0) for k in optional}}
    counters = ("settled_tokens", "cost_unknown_calls", *optional)
    if any(type(snapshot.get(k)) is not int or snapshot[k] < 0 for k in counters):
        return unreadable
    if type(snapshot.get("prior_spend_unknown")) is not bool:
        return unreadable

    def dollars(value):
        return (type(value) is int and value >= 0) or (
            type(value) is float and value >= 0 and math.isfinite(value))

    if not dollars(snapshot.get("settled_cost_usd")):
        return unreadable
    cap = snapshot.get("max_tokens")
    if "max_tokens" not in snapshot or (cap is not None and (type(cap) is not int or cap <= 0)):
        return unreadable
    cap = snapshot.get("max_cost_usd")
    if "max_cost_usd" not in snapshot or (cap is not None and (not dollars(cap) or cap <= 0)):
        return unreadable
    inherited = None
    if "spend_inherited" in meta:
        raw = meta["spend_inherited"]
        if not isinstance(raw, dict) or raw.get("source") not in (
                "unavailable", "spend_gate", "spend_checkpoint"):
            return unreadable
        keys = ("source", "inherited_tokens", "inherited_cost_usd", "inherited_cost_unknown_calls",
                "interrupted_calls", "interrupted_tokens_charged")
        if raw["source"] == "unavailable":
            if raw.get("inherited_tokens") is not None or raw.get("inherited_cost_usd") is not None:
                return unreadable
        elif (type(raw.get("inherited_tokens")) is not int or raw["inherited_tokens"] < 0
              or not dollars(raw.get("inherited_cost_usd"))
              or type(raw.get("inherited_cost_unknown_calls")) is not int
              or raw["inherited_cost_unknown_calls"] < 0):
            return unreadable
        for key in ("inherited_cost_unknown_calls", "interrupted_calls", "interrupted_tokens_charged"):
            if key in raw and (type(raw[key]) is not int or raw[key] < 0):
                return unreadable
        inherited = {k: raw[k] for k in keys if k in raw}
    unknown = (snapshot["prior_spend_unknown"] or any(snapshot[k] > 0 for k in (
        "reserved_calls", "cost_unknown_calls", "interrupted_calls", "unknown_outcome_calls",
        "unreported_failed_attempts")) or (inherited is not None and (
            inherited["source"] == "unavailable" or inherited.get("inherited_cost_unknown_calls", 0) > 0)))
    return {"state": "recorded", "scope": "native_run_tree",
            **{k: snapshot[k] for k in (*counters, "max_tokens", "max_cost_usd",
                                      "settled_cost_usd", "prior_spend_unknown")},
            "cost_usd": UNKNOWN if unknown else snapshot["settled_cost_usd"],
            "cost_status": UNKNOWN if unknown else "reported",
            "inherited": inherited}


def _metered(meta: dict) -> dict[str, Any] | None:
    """The tokens and cost in a native run's recorded ``metrics``, with how many calls left
    each out (the sum is then a lower bound). ``None`` when the run recorded none."""
    metrics = meta.get("metrics")
    purposes = metrics.get("by_call_purpose") if isinstance(metrics, dict) else None
    rows = [row for row in purposes.values() if isinstance(row, dict)] if isinstance(purposes, dict) else []

    def number(value) -> float:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    def missing(row) -> float:
        counts = row.get("usage_unknown_calls")
        return max((number(counts.get(k)) for k in ("prompt_tokens", "completion_tokens", "total_tokens")),
                   default=0) if isinstance(counts, dict) else 0

    if not rows:
        return None
    return {"calls": sum(number(r.get("calls")) for r in rows),
            "total_tokens": sum(number(r.get("total_tokens")) for r in rows),
            "tokens_unknown_calls": sum(missing(r) for r in rows),
            "cost_usd": round(sum(number(r.get("cost_usd")) for r in rows), 8),
            "cost_unknown_calls": sum(number(r.get("cost_unknown_calls")) for r in rows)}


def _typed_task(meta: dict) -> str | None:
    """The goal, feedback or question a starter run was given (stored redacted)."""
    starter = meta.get("starter")
    inputs = starter.get("inputs") if isinstance(starter, dict) else None
    if not isinstance(inputs, dict):
        return None
    return next((inputs[key] for key in ("goal", "feedback", "question")
                 if isinstance(inputs.get(key), str) and inputs[key].strip()), None)


def session_row(store, meta: dict, *, queue_index: dict | None = None, liveness=None) -> dict[str, Any]:
    """The shared row for one session."""
    session_id = meta.get("session_id") or ""
    state = effective_state(meta, liveness=liveness)
    verification = dict(state.get("verification") or {"status": UNKNOWN})
    segments = meta.get("runtime_segments") or []
    runtime = segments[-1].get("runtime_id") if segments and isinstance(segments[-1], dict) \
        else None
    queue = (queue_index or {}).get(session_id)
    if queue is None and queue_index is not None and "" in queue_index:
        queue = {"state": UNKNOWN}
    worker = meta.get("worker") if isinstance(meta.get("worker"), dict) else None
    return {
        "session_id": session_id,
        "name": meta.get("name"),
        "project_id": meta.get("project_id"),
        "kind": meta.get("kind") or "session",
        "origin": meta.get("origin"),
        "background": bool(meta.get("background")),
        "task": meta.get("task"),
        # What the user typed, when a starter compiled ``task`` around it; ``None`` otherwise.
        "typed_task": _typed_task(meta),
        "agent": meta.get("agent"),
        "agent_digest": meta.get("agent_digest"),
        "agent_segment": meta.get("agent_segment"),
        "model": meta.get("model"),
        # What the agent reported running, beside ``model`` (``acp:<harness>`` for an
        # ACP session); ``None`` for a native session or an agent that did not say (#752).
        # The model a usage update named when there is one (#1149), beside the model
        # asked for; ``model_mismatch`` is set when the two name different models.
        "reported_model": reported_model(meta),
        "requested_model": requested_model(meta),
        "model_mismatch": model_mismatch(meta),
        "runtime": runtime or ("flow" if meta.get("kind") == "flow" else "native"),
        "role": meta.get("role"),
        "status": meta.get("status"),
        "state": {k: state.get(k) for k in ("process", "work", "outcome")},
        "label": summary_label(state),
        "crashed": is_crashed(state),
        # A stopped flow on a resumable pause (``flow_pause``); ``None`` while work is
        # active and for every other session. ``label`` and ``outcome`` stay as recorded.
        "pause": None if state.get("work") in ACTIVE_WORK else flow_pause(meta),
        "verification": verification,
        "self_check": state.get("self_check"),
        "workspace": meta.get("workspace"),
        "isolation": meta.get("isolation") or "shared",
        "workspace_kind": meta.get("workspace_kind"),
        "branch": meta.get("branch"),
        "queue": queue,
        "worker": {"pid": worker.get("pid")} if worker else None,
        "resumed_from": meta.get("resumed_from"),
        # A flow a dashboard's owned gateway started (and, when one ran, resumed); ``None``
        # for every other session. Only that gateway resumes such a flow.
        "dashboard_operation": _owned_row(store, session_id, meta, state),
        # A flow step's own session names its flow, step and attempt (recorded at creation,
        # #859): the one link from a step session back to its flow.
        "flow_step": _flow_step(meta.get("flow_step")),
        "quota_recovery": meta.get("quota_recovery"),
        "usage": UNKNOWN,
        "cost": UNKNOWN,
        # A native run's own model calls, summed when it ended; ``None`` for any other session.
        "metered": _metered(meta),
        "spend": _spend(meta),
        "created_at": meta.get("created_at"),
        "updated_at": meta.get("updated_at"),
    }


def answerable_approvals(store, row: dict) -> list[dict]:
    """A session row's pending approvals, as the list, the inbox and the detail count them:
    only while its work is active (an ended session's request has no one to act on it)."""
    from garuda.runtime.session_state import ACTIVE_WORK

    return approvals(store, row["session_id"]) if row["state"]["work"] in ACTIVE_WORK else []


def _count_approvals(row: dict, pending: list[dict]) -> None:
    row["approvals_pending"] = len(pending)
    row["approvals_live"] = sum(1 for a in pending if not a.get("expired"))


def listed_row(store, meta: dict, *, queue_index: dict | None = None) -> dict[str, Any]:
    """One list row: the shared row plus its pending approvals, live ones counted apart
    (an expired request is denied by the broker, so it is not waiting on anyone)."""
    row = session_row(store, meta, queue_index=queue_index)
    _count_approvals(row, answerable_approvals(store, row))
    return row


def _unrecorded_asks(store, session_id: str, meta: dict) -> set[str]:
    """Ids of approval requests on disk with no recorded outcome (``approval:<id>``).

    A stopped run's last ask, or a dead owner's, never got one, yet it was asked."""
    try:
        directory = Path(store.session_dir(session_id)) / "approvals"
        ids = {path.name[: -len(".request.json")] for path in directory.glob("*.request.json")}
    except (OSError, ValueError):
        return set()
    return {approval_id for approval_id in ids if f"approval:{approval_id}" not in (meta or {})}


def sessions(store, *, limit: int | None = 20, queue=None,
             unreadable: list[str] | None = None) -> list[dict]:
    """The list rows, newest first.

    By default a malformed record raises (``SessionStore.list_sessions``'s strict
    contract). A display caller passes an ``unreadable`` list instead: then a record
    that cannot be read, or whose row cannot be built, is left out and its id appended,
    so one damaged session cannot hide the rest (``garuda sessions``, as the dashboard).
    """
    index = _queue_index(queue)
    if unreadable is None:
        return [listed_row(store, meta, queue_index=index)
                for meta in store.list_sessions(limit=limit)]
    rows = []
    for meta in store.list_sessions(limit=limit, unreadable=unreadable):
        try:
            rows.append(listed_row(store, meta, queue_index=index))
        except Exception:  # noqa: BLE001 - a field of the wrong type: reported, not a crash
            name = meta.get("session_id")
            unreadable.append(name if isinstance(name, str) else "?")
    return rows


def offered_acp_session(acp_session):
    """``acp_session`` for the human ``sessions show``: what the agent offered at start.

    Its options' and modes' ``current`` are the agent's values at ``session/new``,
    before Garuda applied the run's options, so beside ``acp_mode`` (what ran) they
    read as a contradiction (a role run in ``edit`` showed ``current: ask``). They are
    shown as ``at_start``; the JSON row keeps the recorded keys.
    """
    if not isinstance(acp_session, dict):
        return acp_session
    shown = dict(acp_session)

    def relabel(entry):
        if not isinstance(entry, dict) or "current" not in entry:
            return entry
        return {("at_start" if key == "current" else key): value for key, value in entry.items()}

    if isinstance(shown.get("config_options"), list):
        shown["config_options"] = [relabel(option) for option in shown["config_options"]]
    if "modes" in shown:
        shown["modes"] = relabel(shown["modes"])
    return shown


def trace_detail(meta: dict) -> str | None:
    """The recorded ``observability.trace_detail`` level of a session's ACP events
    (#691): ``metadata``, ``commands``, or ``None`` when it was not recorded."""
    from garuda.acp.normalize import TRACE_LEVELS

    value = meta.get("trace_detail")
    return value if isinstance(value, str) and value in TRACE_LEVELS else None


def session(store, session_id: str, *, queue=None) -> dict:
    meta = store.load_meta(session_id)
    # One queue read feeds both the row and the ownership projection.
    entries = _queue_entries(queue) if queue is not None else None
    row = session_row(store, meta, queue_index={} if queue is None else _index_entries(entries))
    if meta.get("forked_from") is not None:
        row["context_fork"] = {key: meta.get(key) for key in (
            "forked_from", "fork_at", "fork_requested_at", "fork_adjustment", "source_digest",
            "source_files", "rewind", "filesystem_restored", "processes_restored", "inherited_evidence", "references",
            "receipt_references", "receipt_reference_coverage",
        )}
    from garuda.observability.usage import recorded_usage, reported_usage

    # An external harness's own usage/cost report, labelled as such; ``usage``/``cost``
    # stay Garuda's accounting (#691). A session whose reports are not in this ledger still
    # has their summary in its own record.
    row["reported_usage"] = reported_usage(session_id) or recorded_usage(meta)
    # The same rule as the list row and the inbox, so the three agree on an ended session.
    row["approvals"] = answerable_approvals(store, row)
    _count_approvals(row, row["approvals"])
    from garuda.core.approval_outcome import approval_summary

    # Denied tool calls apart from the outcome: a blocked run can end `completed` (#691).
    # An ask with no recorded outcome was still asked: pending while it can be answered,
    # unanswered (never allowed) once its run ended or its owner is proved gone.
    unrecorded = _unrecorded_asks(store, session_id, meta)
    waiting = unrecorded & {a.get("approval_id") for a in row["approvals"]}
    row["approval_summary"] = approval_summary(
        meta, pending=len(waiting), unanswered=len(unrecorded - waiting))
    acp_session = meta.get("acp_session")
    row["acp_session"] = acp_session if isinstance(acp_session, dict) else None
    # The study-trace level its ACP events were persisted at; None before #691 recorded it.
    row["trace_detail"] = trace_detail(meta)
    role = meta.get("role") if isinstance(meta.get("role"), dict) else {}
    # What the run ran with, beside what was offered (#726).
    row["acp_mode"] = meta.get("acp_mode") or role.get("effective_mode")
    adapter = role.get("adapter") if isinstance(role.get("adapter"), dict) else {}
    segment = meta.get("agent_segment") if isinstance(meta.get("agent_segment"), dict) else {}
    reported = (acp_session or {}).get("agent_info") if isinstance(acp_session, dict) else None
    row["adapter"] = ({"runtime_id": adapter.get("runtime_id") or segment.get("runtime"),
                       "version": adapter.get("version"),
                       "reported_agent": segment.get("reported_agent"),
                       "reported_version": segment.get("reported_version"),
                       "agent_info": reported}
                      if adapter or segment.get("kind") == "acp_execution" else None)
    selection = meta.get("initial_selection")
    row["initial_selection"] = selection if isinstance(selection, dict) else None
    row["error"] = ({"code": meta.get("error_code"), "detail": meta.get("error_detail")}
                    if meta.get("error_code") else None)
    row["approval_decisions"] = [
        {field: value.get(field) for field in ("approval_id", "tool_kind", "outcome", "reason")}
        for key, value in meta.items()
        if key.startswith("approval:") and isinstance(value, dict)
        and value.get("via") == "confined-readonly"
    ]
    from garuda.core.ownership_read_model import project as project_ownership

    # Joins leases, queue, capacity, children and quota without probing beyond the row's
    # own owner liveness; reconciliation is reported, never performed (#376).
    row["ownership"] = project_ownership(
        row, meta, approvals_pending=row["approvals_pending"], queue=queue,
        queue_entries=entries,
    )
    row["flow"] = flow(store, session_id, meta)
    # A flow's own session totals its step sessions' adapter-reported usage (#755).
    row["step_reported_usage"] = None
    if row["flow"] is not None:
        from garuda.flows.trajectory import steps_reported_usage

        row["step_reported_usage"] = steps_reported_usage(row["flow"])
    from garuda.consult import view
    from garuda.core import conversation

    consults = conversation.consult_rows(store, session_id, meta)
    row["consults"] = {"summary": view.summary(consults), "line": view.line(consults),
                       "entries": consults, "exposure": meta.get("consult_exposure")}
    try:
        from garuda.core.artifact_read_model import project_session_artifacts

        row["artifacts"] = project_session_artifacts(
            store, session_id, expected_project_id=meta.get("project_id")
        )
    except (ValueError, OSError) as exc:
        row["artifacts"] = {
            "schema": "garuda.artifact-projection",
            "version": 1,
            "references": [],
            "omitted_references": 0,
            "coverage": "unavailable",
            "reason": str(exc),
        }
    try:
        row["failure_evidence"] = failure_evidence(store, session_id)
    except ValueError as exc:
        from garuda.core.failure_evidence import unavailable_projection

        row["failure_evidence"] = unavailable_projection(str(exc))
    from garuda.observability.lanes import ACP_EVENTS_FILE

    # Which logs the session has: a flow has no native event log of its own and an
    # external harness writes only its own trail, so "no events" is not "did nothing".
    row["event_log"] = {
        "native": Path(store.events_path(session_id)).is_file(),
        "external": (Path(store.session_dir(session_id)) / ACP_EVENTS_FILE).is_file(),
    }
    row.update(session_result(store, session_id, meta, row))
    return row


#: How many files a session's detail lists from the agent's recorded working state.
MAX_CHANGED_FILES = 50


def _stamp(value):
    from datetime import datetime, timezone

    # Parsed here, not with the benchmark package's helper (agent code never imports it):
    # ISO 8601, with a trailing Z, is what every session writer stamps.
    try:
        parsed = (datetime.fromisoformat(value.replace("Z", "+00:00"))
                  if isinstance(value, str) else None)
    except ValueError:
        parsed = None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def flow_progress(store, meta: dict) -> dict | None:
    """The step a running flow has launched and not yet settled, from its journal.

    ``None`` when the flow declares no readable steps or no step is in flight (between
    steps, or in its acceptance phase); a reader then shows no step rather than a guess.
    """
    from garuda.core.starter_evidence import flow_steps
    from garuda.flows.engine import unsettled_attempts

    declared = flow_steps(meta)
    if not declared:
        return None
    try:
        pending = unsettled_attempts(store, meta.get("session_id") or "")
    except (OSError, ValueError, TypeError):
        return None
    if not pending:
        return None
    step, attempt = pending[-1]
    if step not in declared:
        return None
    return {"step": step, "attempt": attempt, "index": declared.index(step) + 1,
            "total": len(declared)}


def dashboard_operation(meta: dict, state: dict | None = None) -> dict | None:
    """The owned start (and latest resume) operation of a dashboard-started flow, or ``None``.

    Read from the flow's own records: its ``flow_operation`` binding under an owned
    publication policy (``owned-flow`` or ``flow-verification``), not a background or role
    run. ``resumable_stop`` says whether its recorded stop is one a resume continues
    (a settled stop in the engine's resumable set, a settled refusal the engine
    recorded as ``refused``, or a usage-limit wait); the owned
    resume itself checks again, and :func:`session_result`'s ``resume_check`` says what
    it would answer now.

    ``dashboard_died``: the dashboard that ran it was killed hard mid-step (SIGKILL, OOM,
    a reboot): the flow is recorded running and its owner (``state``, the effective state)
    is gone, or ``garuda runtime recover`` recorded it interrupted with ``flow.owner_lost``
    (the crash proof's own scope, ``flows.crash.applies(owned=True)``). ``crash`` is then
    filled by :func:`session_row` (:func:`crash_facts`), else ``None``.
    """
    binding = meta.get("flow_operation")
    policy = meta.get("publication_policy")
    kind = policy.get("kind") if isinstance(policy, dict) else None
    if (meta.get("kind") != "flow" or not isinstance(binding, dict)
            or kind not in {"owned-flow", "flow-verification"}
            or "background_operation" in meta or meta.get("launch_kind") == "run"):
        return None
    resumed = meta.get("flow_resume_operation")
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    code = stop.get("code") if isinstance(stop.get("code"), str) else None
    try:
        from garuda.flows.engine import QUOTA_WAIT_STOP, RESUMABLE_CHECKED_STOPS

        resumable = (meta.get("flow_state") in {"stopped", "interrupted"} and meta.get("status") == "failed"
                     and (code is None or code in RESUMABLE_CHECKED_STOPS or code == QUOTA_WAIT_STOP
                          or stop.get("refused") is True))
    except ImportError:  # pragma: no cover - the engine moved: unknown, never a guess
        resumable = None
    try:
        from garuda.flows import crash

        died = crash.applies(meta, owned=True) and (
            meta.get("flow_state") != "running" or (state is not None and is_crashed(state)))
    except ImportError:  # pragma: no cover - the crash proof moved: not claimed
        died = False
    return {"start_operation_id": binding.get("operation_id"),
            "resume_operation_id": resumed.get("operation_id") if isinstance(resumed, dict) else None,
            "checks": kind == "flow-verification", "stop": code, "resumable_stop": resumable,
            "dashboard_died": bool(died), "crash": None}


def _owned_row(store, session_id: str, meta: dict, state: dict) -> dict | None:
    owned = dashboard_operation(meta, state)
    if owned is not None and owned["dashboard_died"]:
        owned["crash"] = crash_facts(store, session_id, meta)
    return owned


def crash_facts(store, session_id: str, meta: dict) -> dict:
    """What the read-only crash proof found for a flow whose dashboard died mid-step.

    ``step`` and ``attempt``: the attempt launched and never settled (the journal's last
    open intent; ``None`` when there is none). ``resume``: :func:`resume_check`'s answer,
    which runs the proof's process facts read only (``crash.prove(owned=True, dry=True)``):
    ``{"available": true}`` when they hold, the engine's typed refusal (its message names
    what is uncertain and what to do next) when not, ``None`` when the dashboard that ran
    it may still be alive.
    """
    step = attempt = None
    try:
        from garuda.flows.engine import unsettled_attempts

        pending = unsettled_attempts(store, session_id)
        if pending:
            step, attempt = pending[-1]
    except Exception:  # noqa: BLE001 - unknown, never a guess
        pass
    return {"step": step, "attempt": attempt, "resume": resume_check(store, session_id, meta)}


def owned_supervisor_available() -> bool:
    """Whether this host has the Linux descendant supervisor owned flows need.

    The owned gateway's own test (``FlowStartGateway.backend_available``); off
    Linux it refuses every resume with ``starter.ownership_unavailable``.
    """
    import sys

    return sys.platform == "linux"


#: How long one flow's dry crash proof (a /proc scan, maybe a Docker query) is reused.
DRY_PROOF_TTL_SEC = 5.0
_DRY_PROOFS: dict = {}


def _dry_crash_proof(store, session_id: str, meta: dict):
    """``crash.prove(owned=True, dry=True)``, memoized for a few seconds per flow state.

    The session page polls; the proof scans /proc. The key is the flow's recorded
    state and owner plus the journal's size, so a new attempt or settlement
    recomputes at once. A refusal is cached the same way (and re-raised).
    """
    import json as _json
    import time as _time

    from garuda.flows import crash, engine

    try:
        size = (engine.flow_dir(store, session_id) / engine.JOURNAL).stat().st_size
    except OSError:
        size = -1
    key = (str(store.root), session_id, size, meta.get("flow_state"),
           _json.dumps(meta.get("state"), sort_keys=True, default=str),
           _json.dumps(meta.get("flow_stop"), sort_keys=True, default=str))
    now = _time.monotonic()
    for stale in [k for k, (at, _) in _DRY_PROOFS.items() if now - at > DRY_PROOF_TTL_SEC]:
        _DRY_PROOFS.pop(stale, None)
    cached = _DRY_PROOFS.get(key)
    if cached is None:
        try:
            value = ("ok", crash.prove(store, session_id, meta, owned=True, dry=True))
        except Exception as exc:  # noqa: BLE001 - re-raised below, cached alike
            value = ("raise", exc)
        cached = _DRY_PROOFS[key] = (now, value)
    kind, value = cached[1]
    if kind == "raise":
        raise value
    return value


def resume_check(store, session_id: str, meta: dict) -> dict | None:
    """What the dashboard's owned resume would say about this flow's state now, read only.

    ``None`` for a flow no dashboard started or one still running (a flow whose
    dashboard was killed hard mid-step is answered by the read-only crash proof,
    ``crash.prove(owned=True, dry=True)``). Otherwise
    ``{"available": true}`` or ``{"available": false, "code", "message"}`` from the engine's
    own state check (``flows.engine.owned_resume_check``); a usage-limit wait adds its
    ``reset_at``. The gateway's admission checks (the start's record, plan and authority)
    run only when a resume is requested.
    """
    if dashboard_operation(meta) is None:
        return None
    if not owned_supervisor_available():
        # What the gateway answers first on such a host, whatever the flow's state.
        if meta.get("flow_state") == "running":
            return None
        return {"available": False, "code": "starter.ownership_unavailable",
                "message": "Owned flow resumes require the Linux descendant supervisor."}
    try:
        from garuda.flows.engine import FlowStopped, owned_resume_check
    except ImportError:  # pragma: no cover
        return {"available": None, "code": None, "message": "the owned resume check is unavailable"}
    if meta.get("flow_state") == "running":
        # Running, unless its dashboard was killed hard mid-step: then the crash
        # proof's process facts (read only, ``dry``) say whether a resume continues it.
        try:
            proof = _dry_crash_proof(store, session_id, meta)
        except FlowStopped as exc:
            if exc.code == "flow.recovery_required":
                return None  # its dashboard may still run it
            return {"available": False, "code": exc.code, "message": str(exc)}
        except Exception:  # noqa: BLE001 - unknown, never a guess
            return None
        return {"available": True, "code": None, "message": None} if proof else None
    try:
        try:
            owned_resume_check(store, session_id, meta)
        except FlowStopped as exc:
            if exc.code != "flow.interrupted_unsettled":
                raise
            # Recorded interrupted by `runtime recover` after a hard kill: the same dry proof.
            if not _dry_crash_proof(store, session_id, meta):
                raise
    except FlowStopped as exc:
        out = {"available": False, "code": exc.code, "message": str(exc)}
        if exc.code == "flow.resume_quota_wait":
            # When the engine lets it resume: the reported reset plus its margin.
            try:
                from garuda.flows.engine import _quota_reset

                out["reset_at"] = _quota_reset(store, session_id, meta.get("flow_stop") or {})
            except Exception:  # noqa: BLE001 - the recorded reset, without the margin
                out["reset_at"] = quota_limit(meta).get("reset_at")
        return out
    except Exception as exc:  # noqa: BLE001 - unknown, never a guess
        return {"available": None, "code": None, "message": f"the resume check could not run: {exc}"}
    return {"available": True, "code": None, "message": None}


def session_result(store, session_id: str, meta: dict, row: dict) -> dict[str, Any]:
    """What a session's detail leads with beside its state: the task's result and timing.

    * ``starter_origin``: admitted from a Starter (its meta carries the ``starter`` record).
    * ``final_message``: the stored summary (clipped to 2,000 characters when written),
      redacted; ``None`` when none was stored or the output was withheld.
    * ``files_changed``: the files the agent's working state recorded it wrote; ``None``
      when it recorded none (an external harness, a flow, an older run).
    * ``ended_at`` / ``duration_ms``: a finished session's recorded end (``updated_at``, or
      for a flow the later of that and its step receipts) and the time from ``created_at``;
      ``None`` while it runs or when no later end was recorded.
    * ``flow_progress``: a running flow's in-flight step (see :func:`flow_progress`).
    * ``result_from``: a role run's parent (``launch_kind: run``, one role step) stores no
      result of its own, so its final message and files are its last attempt's step
      session's, named here as ``{session_id, step, attempt}``; ``None`` otherwise.
    """
    from garuda.runtime.session_state import ACTIVE_WORK

    active = row["state"].get("work") in ACTIVE_WORK
    final, withheld, files_changed = _stored_result(store, session_id, meta)
    result_from = None
    if not active and meta.get("kind") == "flow" and meta.get("launch_kind") == "run":
        step = _role_run_step(store, session_id, row)
        if step is not None:
            result_from, step_meta = step
            final, step_withheld, files_changed = _stored_result(
                store, result_from["session_id"], step_meta)
            withheld = withheld or step_withheld
            if withheld:
                final = None
    owned = row.get("dashboard_operation") or {}
    crash = owned.get("crash") if owned.get("dashboard_died") else None
    ended_at = duration = None
    if not active:
        end_text = meta.get("updated_at")
        for step in (row.get("flow") or {}).get("steps") or []:
            for attempt in step.get("attempts") or []:
                for key in ("finished_at", "recorded_at"):
                    stamp = _stamp(attempt.get(key))
                    if stamp is not None and (_stamp(end_text) is None or stamp > _stamp(end_text)):
                        end_text = attempt[key]
        start, end = _stamp(meta.get("created_at")), _stamp(end_text)
        if start is not None and end is not None and end > start:
            ended_at, duration = end_text, int((end - start).total_seconds() * 1000)
    return {
        "starter_origin": meta.get("starter") is not None,
        # A dashboard-started flow's owned resume, checked read only (``resume_check``).
        # A flow whose dashboard died mid-step is recorded running: the crash proof's answer.
        "resume_check": (crash["resume"] if crash is not None
                         else resume_check(store, session_id, meta) if not active else None),
        "final_message": final,
        "output_withheld": withheld,
        "files_changed": files_changed,
        "ended_at": ended_at,
        "duration_ms": duration,
        "flow_progress": flow_progress(store, meta) if active and meta.get("kind") == "flow"
        else None,
        "result_from": result_from,
    }


def _stored_result(store, session_id: str, meta: dict) -> tuple[str | None, bool, dict | None]:
    """``(final message, output withheld, files changed)`` as one session stored them."""
    from garuda.context.redact import redact_text

    withheld = meta.get("outputs_withheld") is True
    message = meta.get("final_message")
    final = redact_text(message)[0] \
        if isinstance(message, str) and message.strip() and not withheld else None
    try:
        files = store.load_state(session_id).get("files_modified")
    except (OSError, ValueError, AttributeError):
        files = None
    files_changed = None
    if isinstance(files, list) and files and all(isinstance(f, str) for f in files):
        files_changed = {"files": files[:MAX_CHANGED_FILES], "total": len(files),
                         "source": "working state"}
    return final, withheld, files_changed


def _role_run_step(store, session_id: str, row: dict) -> tuple[dict, dict] | None:
    """A finished role run's last step attempt session and its metadata, or ``None``.

    Only a session whose own ``flow_step`` names this parent is taken, so a receipt
    cannot point the parent's result at an unrelated session.
    """
    steps = (row.get("flow") or {}).get("steps") or []
    attempts = [(step.get("id"), attempt) for step in steps
                for attempt in step.get("attempts") or []
                if isinstance(attempt.get("session_id"), str) and type(attempt.get("attempt")) is int]
    if len(steps) != 1 or not attempts:
        return None
    step_id, attempt = max(attempts, key=lambda pair: pair[1]["attempt"])
    child = attempt["session_id"]
    try:
        child_meta = store.load_meta(child)
    except Exception:  # noqa: BLE001 - an unreadable step session shows no result, never a 500
        return None
    link = _flow_step(child_meta.get("flow_step")) if isinstance(child_meta, dict) else None
    if link is None or link["flow_session"] != session_id[:128]:
        return None
    return {"session_id": child, "step": step_id, "attempt": attempt["attempt"]}, child_meta


def failure_evidence(store, session_id: str, *, expected_project_id: str | None = None) -> dict:
    """The one bounded causal projection used by every public interface."""
    from garuda.core.failure_evidence import SessionFailureEvidence

    return SessionFailureEvidence(store).project(
        session_id, expected_project_id=expected_project_id
    )


def starter_result(store, session_id: str, *, limit: int = 50, offset: int = 0) -> dict:
    """Selected starter evidence with bounded coverage and no process probes."""
    from garuda.core.starter_read_model import project

    return project(store, session_id, limit=limit, offset=offset)
