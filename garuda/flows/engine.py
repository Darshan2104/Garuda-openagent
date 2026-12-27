"""Sequential flows with step receipts (plan task C.6a, #158).

A flow runs its steps in order in **one** workspace. The parent flow session
takes the workspace lease once and holds it from the first step to the last;
each step borrows it through a capability the parent issues for that step
and revokes when the step ends (:class:`~garuda.interfaces.run_guard.LeaseCapability`),
so nothing outside the flow can take the workspace between steps and no
step can keep it.

For every step attempt:

1. its typed inputs are resolved from earlier receipts and checked
   (:mod:`garuda.flows.artifacts`) against the workspace as it is now (a
   later writing or planning step may read a ``patch`` past it, told so);
   each ``patch`` input comes with Garuda's own diff of its producer (#820);
2. the **intent** is journaled (fsynced) before anything launches;
3. the step runs as its own session (its own baseline and delta) under the
   role it names; a ``no-edits`` step is compared before and after (C.10);
4. its declared outputs are taken from the structured-output envelope only;
5. an immutable **receipt** records inputs, outputs, session, attempt,
   workspace versions and the result.

A flow that routes on step results (``on_result``, #1054) runs its steps from
:meth:`FlowRunner._run_branching` instead, each visit a new attempt through the
same intent and receipt; :mod:`garuda.flows.branching` says which step is next.

A step whose intent has no receipt — the worker died after launch — is
**quarantined**, never replayed: :func:`recover` records it and the flow can
only be resumed past steps that have receipts. A failed step, a missing
output or a no-edits change stops the flow.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as _dt
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from garuda.flows import artifacts as art
from garuda.flows import measure, patch_change, prompting, protections, stray_changes
from garuda.flows.plan_record import step_plan
from garuda.workspace.confined_acp import Confinement, ConfinementRefused, require_image

JOURNAL = "journal.jsonl"
#: A checked flow stopped with one of these resumes from its pending step. A
#: ``flow.review_invalid`` reviewer receipt is settled (the step ran; only its
#: review block did not parse), so its resume runs the reviewer again on the
#: same frozen candidate (#761); an invalid review never counts as a round.
#: ``flow.interrupted`` is a checked step stopped by a signal (SIGTERM, Ctrl-C)
#: after its owned worker tree and confinement were proved closed (#760).
#: ``flow.artifact_malformed`` and ``flow.artifact_too_large`` are settled like
#: ``flow.output_missing``: the step ran, only its output could not be stored.
INTERRUPTED_STOP = "flow.interrupted"
# A plain step that itself failed or gave no usable output may run again, up
# to its ``retries`` (#810). Refusals, no-edits violations, interruptions,
# quota waits and input errors never do.
RETRYABLE_STOPS = frozenset({"flow.step_failed", "flow.output_missing", "flow.artifact_too_large",
                             "flow.artifact_malformed", "flow.step_cut_off"})
#: Where ``retries`` is refused before the lease (#810): a checked flow (CLI
#: ``--check`` or a checked dashboard start), an owned run parent or queued
#: background run, and quota recovery. A dashboard-owned flow without checks
#: retries like ``garuda flow run``; the starter authority refuses the same
#: shapes at preview with the same code.
RETRIES_UNSUPPORTED = "flow.retries_unsupported"
RETRIES_UNSUPPORTED_MESSAGE = ("step retries are not supported in checked flows, run parents or "
                               "quota-recovered flows (their evidence and checkpoints assume a "
                               "stopped attempt ends the run); remove retries or run the flow "
                               "without checks. A checked flow runs them with "
                               "approvals.owned_shapes: true in your user garuda.yaml")

#: Why a dashboard-owned or checked flow runs a parallel group only with
#: ``approvals.owned_shapes: true`` (#1207), which makes each member an owned worker.
PARALLEL_OWNED_REASON = ("a parallel group runs its members concurrently in-process on a snapshot, "
                         "outside the owned worker supervision, closure proof and dashboard "
                         "approval broker that every owned step attempt needs")

#: A checked or dashboard-owned flow never runs a delegate step: its sessions run
#: in-process, concurrently and unconfined, outside the owned worker supervision,
#: closure proof and approval broker every owned step attempt needs. Refused before
#: the flow session, its lease or any step exists.
DELEGATE_OWNED_STOP = "flow.delegate_verification_unavailable"
DELEGATE_OWNED_REASON = ("a delegate step runs its lead and worker sessions in-process and "
                         "concurrently, outside the owned worker supervision, closure proof and "
                         "dashboard approval broker that every checked or dashboard-owned step "
                         "attempt needs")
#: With ``approvals.owned_delegate: true`` (#1172) a checked CLI flow and a dashboard
#: flow start or owned resume run a delegate step (``mode: research``, or
#: ``mode: edit`` with ``approvals.parallel_edits``), each session an owned worker;
#: everything else that is owned (a run parent, a queued run, a quota recovery)
#: still refuses with :data:`DELEGATE_OWNED_STOP`.
#: What an owned delegate session's closure binds besides a role step's (#1172 part 3):
#: its scratch directory's identity and, for a dashboard flow, its operation.
DELEGATE_CLOSURE_KEYS = ("session_workspace_identity", "operation_id")


def retries_refused(*, verification: bool, owned_parent: bool = False,
                    quota_recovery: bool = False, owned_shapes: bool = False) -> bool:
    """Whether a flow run in this mode refuses step ``retries`` (#810).

    ``owned_shapes`` (``approvals.owned_shapes``, #1207) lifts only the checked
    refusal: a run parent, a queued background run and quota recovery refuse as
    before whatever it says.
    """
    return (verification and not owned_shapes) or owned_parent or quota_recovery


RETRY_NOTE = ("[garuda] An earlier attempt of this step failed. Its partial edits may already be "
              "in the workspace; inspect existing work before acting.")
#: Every step a quota continuation runs; a long step's new attempt gets its brief
#: instead, which names the quota pause (#866).
QUOTA_NOTE = ("[garuda] Continue from the retained workflow and current workspace after a quota "
              "pause. Preserve partial edits and inspect existing work before acting; completed "
              "steps are not replayed. This is saved workflow context, not restoration of hidden "
              "model state.")
#: A step stopped by its own liveness limits (#828): its ``deadline_min`` ran out,
#: or its harness was silent for ``silence_min`` (``tool_silence_min`` while a
#: tool call ran). Never retried; ``flow resume`` runs the step again.
DEADLINE_STOP = "flow.step_deadline"
SILENT_STOP = "flow.step_silent"
LIVENESS_STOPS = {"deadline": DEADLINE_STOP, "silence": SILENT_STOP}
#: A step session's error code for a harness usage limit (``AcpUsageLimitError``,
#: recorded by type name; ``harness.limit_reached`` is its typed failure code).
LIMIT_CAUSE_CODES = frozenset({"AcpUsageLimitError", "harness.limit_reached"})
#: Harnesses whose limit stop pauses the flow with ``flow.quota_wait`` (#834):
#: Claude reports when its limit resets. Codex keeps ``flow.step_failed`` and its
#: proved account read. Checked flows too: their stop is a resumable checked stop,
#: which the checked run waits out itself (:mod:`garuda.flows.checked_quota`).
PAUSING_LIMIT_RUNTIMES = frozenset({"claude"})
#: A long step's own pauses (``long_run``): no measured progress, its turn budget,
#: a refusal, or a tool call that kept failing the same way (#1206, under
#: ``flows.protections``); ``max_hours`` reuses :data:`DEADLINE_STOP`. Never retried.
NO_PROGRESS_STOP = "flow.step_no_progress"
REPEATED_FAILURE_STOP = "flow.step_repeated_failure"
MAX_TURNS_STOP = "flow.step_max_turns"
REFUSED_STOP = "flow.step_refused"
#: A plain step's turn cut off twice by a token or request limit (#1205,
#: ``flows.protections``). Unlike the pauses above it IS retried by ``retries``.
CUT_OFF_STOP = "flow.step_cut_off"
RESUMABLE_CHECKED_STOPS = {"workspace.readonly_unenforced", "flow.step_failed", "flow.output_missing",
                           "flow.artifact_malformed", "flow.artifact_too_large",
                           "flow.review_invalid", INTERRUPTED_STOP, DEADLINE_STOP, SILENT_STOP,
                           # A delegate lead's unusable tasks block (#1172): like output_missing.
                           "flow.tasks_invalid",
                           # Two failed rounds of an orchestrate step (#1242): a resume
                           # keeps the earlier rounds and runs the last one again.
                           "flow.orchestrate_stalled",
                           # A native lead its configuration refused (#1247), every launched
                           # session proved closed: a resume runs its turn again.
                           "flow.orchestrate_session_refused",
                           NO_PROGRESS_STOP, MAX_TURNS_STOP, REFUSED_STOP, CUT_OFF_STOP,
                           REPEATED_FAILURE_STOP, "flow.quota_wait",
                           "flow.infra_wait",
                           # A sign-off step's wait (#1053): no attempt, only its own records.
                           "flow.signoff_wait",
                           # An admitted source below an untrusted folder (#1230): a
                           # resume re-checks every source before it launches anything.
                           "flow.source_folder_untrusted"}
#: A Claude usage-limit pause (#834); a dashboard-owned flow resumes from it (through
#: its owned gateway, never ``garuda flow resume``) only once its reset has passed.
QUOTA_WAIT_STOP = "flow.quota_wait"
#: A step whose session failed on a network, provider or harness-crash error, in a
#: flow that set ``infra_wait: true`` (#1051, :mod:`garuda.flows.infra_wait`):
#: resumable, never retried, and not counted against ``retries``.
INFRA_WAIT_STOP = "flow.infra_wait"
#: Stops after which an owned worker may still be live or a step's evidence is
#: incomplete: the flow is quarantined and never resumed, and a dashboard operation
#: that ended on one is never recorded as a proved refusal.
QUARANTINE_STOPS = frozenset({"flow.cleanup_unproved", "flow.evidence_incomplete",
                              "flow.evidence_unavailable"})
#: While a tool call is in flight a silence-watched step waits this long (#828).
DEFAULT_TOOL_SILENCE_MIN = 120


@dataclass(frozen=True)
class StepLimits:
    """A step's liveness limits in seconds (#828); ``None`` is no limit.

    ``garuda.yaml`` sets whole minutes; the engine accepts any positive number of
    minutes, so tests can use fractions without a public seconds key.
    """

    deadline_sec: float | None = None
    silence_sec: float | None = None
    tool_silence_sec: float | None = None

    @property
    def watchdog(self) -> dict | None:
        """The ACP silence watchdog's settings, or ``None`` when silence is not watched."""
        if self.silence_sec is None and self.tool_silence_sec is None:
            return None
        return {"silence_sec": self.silence_sec, "tool_silence_sec": self.tool_silence_sec}

    def record(self) -> dict:
        return {key: value for key, value in (
            ("deadline_sec", self.deadline_sec), ("silence_sec", self.silence_sec),
            ("tool_silence_sec", self.tool_silence_sec)) if value is not None}


def step_limits(flow: dict, step: dict, *, protections: bool = False) -> StepLimits | None:
    """A step's limits: its own ``limits`` over its flow's, key by key; ``None`` if neither.

    ``protections`` adds the ``flows.protections`` silence defaults (#1203) under both.
    """
    from garuda.flows import protections as switch

    merged = {**switch.default_limits(flow, step, protections),
              **(flow.get("limits") or {}), **(step.get("limits") or {})}
    if not merged:
        return None

    def seconds(key):
        value = merged.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
            raise FlowStopped("flow.limits_invalid", f"limits.{key} must be a positive number "
                              "of minutes", step=step.get("id"))
        return float(value) * 60

    silence, tool = seconds("silence_min"), seconds("tool_silence_min")
    if silence is not None and tool is None:
        tool = max(silence, DEFAULT_TOOL_SILENCE_MIN * 60.0)
    return StepLimits(seconds("deadline_min"), silence, tool)


def _liveness_stop(what: str, outcome, limits: StepLimits | None, step: str,
                   cause: dict | None, resume: str = "`garuda flow resume`"):
    """The resumable stop of a step its own deadline or silence watchdog ended (#828)."""
    code = LIVENESS_STOPS.get(outcome.liveness or "")
    if code is None or limits is None:
        return None
    if code == DEADLINE_STOP:
        reason = f"ran past its deadline of {limits.deadline_sec / 60:g} min"
    else:
        reason = "sent nothing for longer than its silence limit"
    return FlowStopped(code, f"{what} {reason}; the turn was cancelled and the agent stopped. "
                       f"{resume} runs it again as a new attempt",
                       step=step, cause=cause)


#: Refusals the parent raises for an owned (checked or dashboard) attempt after its
#: intent: before its worker starts (``prepare_owned_step``) or, for a changed
#: configuration, after the worker tree was proved closed. Such an attempt settles
#: with a ``stopped`` receipt (``stop.refused``) instead of an unsettled intent; a
#: resume re-checks the workspace and authority before it launches anything.
PARENT_REFUSALS = frozenset({"workspace.readonly_unenforced", "flow.workspace_changed",
                             "flow.authority_changed",
                             # An admitted source below an untrusted folder (#1230).
                             "flow.source_folder_untrusted"})


def _settled_refusal(receipt: dict) -> bool:
    """A stopped attempt settled on a typed refusal (#738).

    An owned worker's own role refusal, or a :data:`PARENT_REFUSALS` code. Like
    ``flow.step_failed`` it is resumable only as a settled attempt: a receipt
    that names its session still needs its bound closure and evidence boundary
    in coverage; one without a session (refused before its worker started) has
    neither, see :func:`_unstarted_refusal`.
    """
    from garuda.runtime.role_control import refusal_code

    stop = receipt.get("stop")
    if not (receipt.get("status") == "stopped" and receipt.get("success") is False
            and isinstance(stop, dict) and stop.get("refused") is True):
        return False
    if receipt.get("session_id") is None:
        return _unstarted_refusal(receipt)
    return isinstance(receipt.get("session_id"), str) and (
        refusal_code(stop.get("code")) or stop.get("code") in PARENT_REFUSALS)


def _delegate_label_role(step: dict, label: str) -> str | None:
    """The role a delegate session's label names (#1172): ``lead-<k>`` (and its
    repair) the lead, ``r<k>-<task>`` a worker, ``citer`` (and its repair) the citer."""
    spec = step.get("delegate") or {}
    if re.fullmatch(r"lead-\d+(-repair)?", label):
        return spec.get("lead")
    if re.fullmatch(r"r\d+-.+", label):
        return spec.get("worker")
    if label in ("citer", "citer-repair"):
        return spec.get("citer")
    return None


def _delegate_reused(history: dict, step_id: str, attempt: int, member: dict,
                     depth: int = 0) -> bool:
    """Whether a reused delegate member's session closed provably in the earlier
    attempt it names (#1172): that receipt lists its closure under the same label
    (or that label's repair session), or reused it in turn from a still earlier
    attempt."""
    earlier, session, label = member.get("reused_from"), member.get("session_id"), member["role"]
    if (type(earlier) is not int or not 1 <= earlier < attempt or depth > 512
            or not isinstance(session, str) or not session):
        return False
    receipt = history.get((step_id, earlier))
    if not isinstance(receipt, dict) or receipt.get("kind") != "delegate":
        return False
    for entry in receipt.get("closures") or ():
        if isinstance(entry, dict) and entry.get("session_id") == session:
            # A reused lead turn or citation pass names its last session: its repair.
            return entry.get("label") in (label, f"{label}-repair")
    for prior in receipt.get("members") or ():
        if (isinstance(prior, dict) and prior.get("session_id") == session
                and prior.get("role") == label and prior.get("reused_from") is not None):
            return _delegate_reused(history, step_id, earlier, prior, depth + 1)
    return False


def _delegate_refusal(receipt: dict) -> bool:
    """An owned delegate attempt stopped on a session's typed refusal (#1172): a role
    refusal of its lead or citer, or a parent refusal, settled with its closures."""
    from garuda.runtime.role_control import refusal_code

    stop = receipt.get("stop")
    return (receipt.get("status") == "stopped" and receipt.get("success") is False
            and isinstance(stop, dict) and stop.get("refused") is True
            and bool(refusal_code(stop.get("code")) or stop.get("code") in PARENT_REFUSALS))


def _unstarted_refusal(receipt: dict) -> bool:
    """A refusal settled before the attempt's owned worker started (a
    :data:`PARENT_REFUSALS` code, or a typed role refusal from its preparation):
    no session, closure or evidence boundary, and no start time."""
    from garuda.runtime.role_control import refusal_code

    stop = receipt.get("stop")
    return (receipt.get("status") == "stopped" and receipt.get("success") is False
            and receipt.get("session_id") is None and isinstance(stop, dict)
            and stop.get("refused") is True
            and (stop.get("code") in PARENT_REFUSALS or refusal_code(stop.get("code")))
            and "closure" not in receipt and "evidence_boundary" not in receipt
            and receipt.get("started_at", False) is None)


class FlowStopped(Exception):
    def __init__(self, code: str, message: str, *, step: str | None = None,
                 cause: dict | None = None):
        # A refusal re-raised as a stop already says its code; say it once (#796).
        message = str(message).removeprefix(f"{code}:").strip() if code else message
        super().__init__(f"{code}: {message}")
        self.code = code
        #: Raised from a settled receipt of an owned worker's typed refusal (#738).
        self.settled_refusal = False
        self.step = step
        #: Why a failed step's session stopped (#749): ``{"code", "detail"}``, redacted
        #: and bounded, so the flow's stop says why without opening the step session.
        self.cause = cause
        #: An infrastructure wait's plan (:func:`garuda.flows.infra_wait.plan`), kept
        #: in the receipt's stop so the next wait and the cap are read from it.
        self.wait: dict | None = None


class StepCleanupUnproved(Exception):
    """An in-process step failed and its harness's close did not prove it gone.

    Raised by the launcher (:func:`garuda.flows.launch._acp`) after the step's
    intent; the engine quarantines the attempt at once with a receipt naming the
    failure and the unproved cleanup (``flow.cleanup_unproved``), never a
    failed receipt a resume would run past.
    """

    def __init__(self, session_id: str, failure: str, cleanup: str):
        super().__init__(f"{failure} (cleanup unproved: {cleanup})")
        self.session_id = session_id
        self.failure = failure
        self.cleanup = cleanup


def _cleanup_record(text) -> dict:
    """A failure or cleanup error as a quarantined receipt's ``{"message"}``: one line, bounded."""
    from garuda.context.redact import redact_text
    from garuda.runtime.role_control import MAX_REFUSAL_MESSAGE

    message = redact_text(" ".join(str(text or "").split()))[0]
    return {"message": message[:MAX_REFUSAL_MESSAGE]}


def _reviewed_roles(step: dict, reviewed_plan) -> list[tuple[str, Any]]:
    """``(role, plan)`` for what a review reviews: a role step's role, or an editing
    delegate step's lead and worker (``reviewed_plan`` is then their pair, #1136)."""
    if "delegate" in step:
        lead_plan, worker_plan = reviewed_plan
        return [(step["delegate"]["lead"], lead_plan), (step["delegate"]["worker"], worker_plan)]
    if "orchestrate" in step:
        # The lead's role and every agent's (#1240): ``reviewed_plan`` is ``{role: plan}``.
        return list(reviewed_plan.items())
    return [(step["role"], reviewed_plan)]


def _reported_match_reason(independence: dict) -> str | None:
    """Why a reported-model match refused the review (#1049), or ``None``."""
    reported = independence.get("reported") or {}
    if not reported.get("verify") or not reported.get("matched"):
        return None
    match = reported["matched"][0]
    return (f"the reviewer's harness reported model {match['reviewer_model']}, which the "
            f"reviewed step (attempt {match['attempt']}) also reported on runtime "
            f"{match['runtime']}")


def _infra_continuation(on: bool, meta: dict) -> dict | None:
    """The review round an unchecked flow stopped in with ``flow.infra_wait`` (#1051), so
    its resume runs the stopped step of that round again; ``None`` otherwise."""

    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    continuation = meta.get("flow_continuation")
    if (on and stop.get("code") == INFRA_WAIT_STOP
            and isinstance(continuation, dict)
            and continuation.get("pending") == stop.get("step")):
        return continuation
    return None


def _edit_review_continuation(steps: list[dict], meta: dict) -> dict | None:
    """The review checkpoint of an editing delegate step (#1136) or an orchestrate step
    (#1240) with ``review``: a plain resume continues its review loop where it stopped
    (its reviewer, or the next review round), never by running the step again; ``None``
    otherwise."""
    from garuda.config.garuda_yaml import is_edit_delegate, is_orchestrate

    continuation = meta.get("flow_continuation")
    if not isinstance(continuation, dict):
        return None
    build = next((s for s in steps if s["id"] == continuation.get("build")), None)
    if build is None or not build.get("review") \
            or not (is_edit_delegate(build) or is_orchestrate(build)):
        return None
    return continuation


def _stop_record(stop: FlowStopped, **extra) -> dict:
    """A receipt's ``stop``: its code, message and, for a failed step, its cause."""
    return {"code": stop.code, "message": str(stop), **extra,
            **({"cause": stop.cause} if stop.cause else {}),
            **({"wait": stop.wait} if getattr(stop, "wait", None) else {})}


def _failed(what: str, outcome: StepResult, cause: dict | None, *,
            no_edits: bool = False) -> str:
    """``<what> did not complete`` and, when known, why (the launcher's own reason first).

    A read-only step whose turn ended after Garuda denied a file change says
    so: the agent tried to edit in a step that may not (#762).
    """
    reason = outcome.error or (cause or {}).get("detail")
    text = f"{what} did not complete" + (f": {reason}" if reason else "")
    if no_edits and reason and "after Garuda denied" in reason and any(
            f"kind={kind};" in reason for kind in ("edit", "delete", "move")):
        text += " (the agent attempted to change files in a read-only step)"
    return text


#: What a read-only step does, by the output it declares (#762).
READ_ONLY_JOBS = {
    "notes": "inspect the workspace and write notes on what the task involves",
    "plan": "inspect the workspace and write a plan for how the task should be done",
    "review": "review the work described in the flow inputs",
}


def read_only_instruction(outputs: list[str]) -> str:
    """The preamble a ``no-edits`` or ``readonly`` step's prompt carries (#762).

    Guidance only: the step's confinement and no-edits check still enforce it.
    """
    jobs = [READ_ONLY_JOBS[kind] for kind in outputs if kind in READ_ONLY_JOBS]
    job = "; ".join(jobs) or "inspect, plan or review as your role requires"
    produce = (", ".join(outputs) + " artifact" + ("s" if len(outputs) > 1 else "")
               if outputs else "answer")
    return (f"[garuda] This step is read-only. Your job in this step is to {job}, "
            "without editing files. You may read files and run read-only commands; "
            "do not edit, create, delete or move files, and do not apply patches or "
            "run commands that change the workspace. Another step makes the changes. "
            f"Produce only your {produce}.")


@dataclass
class StepLaunch:
    flow_session: str
    step_id: str
    role: str
    role_plan: Any
    prompt: str
    workspace: str
    capability: Any
    attempt: int
    no_edits: bool
    store: Any = None
    require_owned: bool = False
    runtime_catalog: Any = None
    approval_handler: Any = None
    workspace_identity: list[int] | None = None
    authority_workspace: str | None = None
    worktree_plan: dict | None = None
    authority_sources: tuple = ()
    external_approvals: bool = False
    quota_recovery: bool = False
    codex_executable: str | None = None
    quota_guard: Any = None
    #: The step's liveness limits (#828); ``None`` runs it as before.
    limits: StepLimits | None = None
    #: An ACP step's turn spec (:func:`garuda.flows.long_step.turn_spec`): its one
    #: repair turn (#819) and, with ``long_run``, its turn loop. ``None`` runs one turn.
    turns: dict | None = None
    #: An ACP step's status file (:mod:`garuda.flows.live_status`, #856), absolute: set
    #: when the step asked for liveness limits or ``long_run``; ``None`` writes none.
    status_path: str | None = None
    #: ACP tool kinds approved without a person when an allow-once option is offered
    #: (:meth:`garuda.acp.broker.ApprovalBroker.allow_kinds`); a delegate worker's
    #: ``("fetch",)``. Empty for every other launch: nothing changes.
    approve_kinds: tuple = ()
    #: The harness permission mode this session runs in, whatever its role names
    #: (a delegate session's ask-before-change mode); ``None`` keeps the role's.
    harness_mode: str | None = None
    #: Run this read-only ACP step on the host in the separated tier (#1137): the
    #: user opted in and no image is configured; ``workspace`` is a throwaway copy.
    separated: bool = False
    #: An owned delegate session (#1172): ``workspace`` is its scratch directory under
    #: the flow's private directory, while ``capability`` lends the flow's workspace lease.
    #: Its ``workspace_identity`` (when set) is the lent workspace's, not the scratch's.
    delegate_session: bool = False
    #: The dashboard operation an owned delegate session runs under (#1172 part 3): its
    #: closure names it, and the parent refuses a closure naming another (or none).
    operation_id: str | None = None
    #: An owned editing delegate session locked to its own copy (#1183,
    #: ``approvals.confined_copies``): the :mod:`garuda.runtime.copy_confinement` spec
    #: its harness runs under. ``None`` launches as before.
    confine: dict | None = None
    #: A native orchestrate session (#1238): the flow workspace ``workspace`` is the
    #: flow's own copy of, whose MCP grants cover the copy (:mod:`garuda.mcp.trust`).
    copy_of: str | None = None
    #: Tools only this native session gets (an orchestrate lead's ``submit_*``, #1238).
    extra_tools: tuple = ()
    #: A native session whose plain reply, with no tool call, ends it (an orchestrate
    #: lead's last turn, #1238). False keeps the loop's nudge.
    reply_ends_turn: bool = False
    #: The same lead's reply tools as plain values, for an owned worker to rebuild
    #: (:meth:`garuda.flows.orchestrate_native.LeadReply.record`, #1247).
    lead_reply: dict | None = None


@dataclass
class StepResult:
    session_id: str
    success: bool
    output: str
    closure: dict | None = None
    #: Why the step's agent stopped, when it failed rather than finished.
    error: str = ""
    quota_wait: bool = False
    #: An owned role worker's typed refusal, ``{"code", "message"}`` (#738). The step
    #: still has its proved closure; the flow stops with the role's own code.
    refusal: dict | None = None
    #: Which liveness limit stopped the step (#828): ``"deadline"`` or ``"silence"``.
    liveness: str | None = None
    #: The harness's raw ACP ``stopReason`` for its last turn, when it sent one (#824).
    stop_reason: str | None = None
    #: The launcher's own error code, when the step session recorded none.
    error_code: str = ""
    #: What the step's turns did (:meth:`garuda.flows.long_step.StepTurns.record`),
    #: with the loop's own ``stop`` when it paused the step; None for one plain turn.
    turns: dict | None = None
    #: Why a native session ended without an accepted completion, as its
    #: ``session_end`` event says (``max_turns``, ``no_tool_calls``, ``model_error``...).
    native_end: str | None = None
    #: Whether an owned native lead's ``output`` is a submission its reply tools
    #: ``"accepted"`` or ``"refused"`` (#1247); None for every other session.
    reply: str | None = None


Launcher = Callable[[StepLaunch], Awaitable[StepResult]]


@dataclass
class FlowResult:
    flow_session: str
    receipts: list[dict] = field(default_factory=list)
    stopped: FlowStopped | None = None

    @property
    def completed(self) -> bool:
        return self.stopped is None


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _stamp() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def advanced(updates: dict) -> dict:
    """``updates`` stamped with a fresh ``updated_at`` (#763, #776).

    The store merge only defaults ``updated_at`` and ``begin`` already set it,
    so every flow-session state publication must carry its own stamp, or the
    session keeps reporting its creation time as its last activity.
    """
    return {"updated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(), **updates}


def _timing(started: tuple[str, float] | None) -> dict:
    """When a step attempt launched and settled (#726).

    ``started_at`` is when its intent was journaled, ``finished_at`` when its
    receipt was built, and ``duration_ms`` the monotonic time between them.
    An attempt refused before launch has no start and no duration.
    """
    if started is None:
        return {"started_at": None, "finished_at": _stamp(), "duration_ms": None}
    return {"started_at": started[0], "finished_at": _stamp(),
            "duration_ms": max(0, round((time.monotonic() - started[1]) * 1000))}


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _append(path: Path, record: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
                 0o600)
    try:
        os.write(fd, (json.dumps(record, sort_keys=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_once(path: Path, record: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                 0o400)
    try:
        os.write(fd, json.dumps(record, sort_keys=True, indent=1).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


def _tree_cleanup_record(store, session_id: str) -> dict | None:
    """What ``runtime.tree_cleanup`` found when the step's agent closed (#1055).

    Only written when the setting is on and something was found, so a receipt
    without it is unchanged. Informational: closure proof never reads it.
    """
    from garuda.runtime import tree_cleanup

    if not tree_cleanup.enabled():
        return None
    try:
        value = store.load_meta(session_id).get("tree_cleanup")
    except Exception:
        return None
    return value if isinstance(value, dict) else None


async def _settled_sync(call, *args, complete_on_cancel: bool = False, **kwargs):
    """Keep bounded blocking work off the loop and await its actual settlement.

    A cancelled ``to_thread`` future does not stop its thread. Flow publication
    must therefore wait for the underlying lock/fsync operation before the
    parent lease can release. Only a completed terminal publication may absorb
    a cancellation that arrived while it was being committed.
    """
    task = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    value = task.result()
    if cancelled and not complete_on_cancel:
        raise asyncio.CancelledError
    return value


def _settle_interrupted_step(store, session_id: str) -> None:
    """Mark a step session its killed worker left ``running`` as cancelled (#760).

    Called only after the worker's whole tree was proved closed; a session
    that already settled keeps its own outcome.
    """
    from garuda.runtime.session_state import interrupted

    def _settle(meta: dict) -> dict:
        if meta.get("status") != "running":
            return {}
        return {"status": "cancelled", "error_code": INTERRUPTED_STOP,
                "state": interrupted(cancelled=True)}

    try:
        store.mutate_meta(session_id, _settle)
    except Exception:
        pass  # best effort: the flow receipt is the authority for the attempt


def flow_dir(store, flow_session: str) -> Path:
    return Path(store.session_dir(flow_session)) / "flow"


def journal(store, flow_session: str) -> list[dict]:
    path = flow_dir(store, flow_session) / JOURNAL
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"event": "torn"})  # a crash mid-append
    return out


def receipts(store, flow_session: str) -> list[dict]:
    directory = flow_dir(store, flow_session) / "receipts"
    if not directory.is_dir():
        return []
    found = [json.loads(p.read_text(encoding="utf-8")) for p in directory.glob("*.json")]
    return sorted(found, key=lambda r: (r.get("index", 0), r.get("attempt", 0)))


def _receipt_name(step: str, attempt: int) -> str:
    return f"{step}-{attempt}.json"


def unsettled_attempts(store, flow_session: str) -> list[tuple[str, int]]:
    """Launched step attempts (journal intents) with no receipt, read only (#760)."""
    directory = flow_dir(store, flow_session) / "receipts"
    return [(entry["step"], entry["attempt"]) for entry in journal(store, flow_session)
            if entry.get("event") == "intent" and isinstance(entry.get("step"), str)
            and type(entry.get("attempt")) is int
            and not (directory / _receipt_name(entry["step"], entry["attempt"])).exists()]


def _quota_reset(store, flow_session: str, stop: dict) -> float | None:
    """When a settled ``flow.quota_wait`` stop may continue: its reported reset plus
    quota recovery's margin, or ``None`` when the stop recorded no reset."""
    from garuda.acp.protocol import rate_limit_fields
    from garuda.flows.quota_recovery import CLAUDE_RESET_MARGIN_SEC

    rows = [r for r in receipts(store, flow_session)
            if r.get("step") == stop.get("step") and r.get("status") == "stopped"
            and (r.get("stop") or {}).get("code") == QUOTA_WAIT_STOP]
    if not rows:
        return None
    cause = (rows[-1].get("stop") or {}).get("cause")
    limit = rate_limit_fields(cause.get("limit"), validated=True) if isinstance(cause, dict) else {}
    reset = limit.get("resets_at")
    return None if reset is None else float(reset + CLAUDE_RESET_MARGIN_SEC)


def owned_resume_check(store, flow_session: str, meta: dict, *, now: float | None = None,
                       crash: dict | None = None):
    """Refuse a dashboard-owned flow that cannot resume now; return its saved check request.

    Read only. The owned gateway runs it before admitting a resume operation and
    the engine repeats it under the workspace lease. Only a settled stop that
    ``garuda flow resume`` would continue for the same kind of flow qualifies:
    a checked flow needs its resume checkpoint (a resumable checked stop before
    its checks began); a flow without checks needs a stop in
    :data:`RESUMABLE_CHECKED_STOPS`, its stopped step's settled refusal
    (:func:`_stopped_on_settled_refusal`, as a checked flow's checkpoint accepts)
    or an interruption between steps. Running,
    completed, quarantined and unsettled (launched, never receipted) states
    refuse; nothing is written to make a state resumable. Returns the checked
    flow's original check request, or ``None`` for a flow without checks.

    ``crash`` (:func:`garuda.flows.crash.prove` with ``owned=True``, run after the
    dead dashboard's holdings were reclaimed) admits exactly one more state: the
    flow recorded ``interrupted`` with ``flow.owner_lost`` whose only unsettled
    attempt is the proved one. A checked flow then returns its original check
    request (it has no resume checkpoint: crash continuation reopens its evidence
    from the on-disk history, as for a checked CLI flow).
    """
    import time

    from garuda.runtime.strict_store import StorageError

    state = meta.get("flow_state")
    policy = meta.get("publication_policy")
    kind = policy.get("kind") if isinstance(policy, dict) else None
    if (kind not in {"owned-flow", "flow-verification"}
            or not isinstance(meta.get("flow_operation"), dict)
            or "background_operation" in meta or meta.get("launch_kind") == "run"):
        raise FlowStopped("flow.resume_not_owned",
                          f"flow {flow_session} was not started by a dashboard flow gateway")
    if state == "completed":
        raise FlowStopped("flow.resume_completed",
                          f"flow {flow_session} already completed; there is nothing to resume")
    if state == "running":
        raise FlowStopped(
            "flow.recovery_required",
            f"flow {flow_session} is still recorded running; if the dashboard that ran it "
            f"stopped, run `garuda runtime recover --session {flow_session}` first, which "
            "proves its processes gone and releases the workspace")
    if state == "quarantined":
        raise FlowStopped(
            "flow.quarantined",
            f"flow {flow_session} is quarantined: Garuda could not prove a step's process tree "
            "closed or its evidence complete, so it is never resumed; inspect the workspace "
            "(`git status`) and start a new flow")
    if state not in {"stopped", "interrupted"} or meta.get("status") != "failed":
        raise FlowStopped("flow.stop_not_resumable",
                          f"flow {flow_session} is {state}; only a settled stop resumes")
    try:
        pending = unsettled_attempts(store, flow_session)
        held = [r for r in receipts(store, flow_session) if r.get("status") == "quarantined"]
    except (OSError, ValueError) as exc:
        raise FlowStopped("flow.verification_reconciliation_required",
                          "the flow's step records are unreadable; it is never resumed") from exc
    if crash is not None:
        stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
        if (crash.get("owned") is not True or crash.get("dry") or state != "interrupted"
                or stop.get("code") != "flow.owner_lost" or held
                or pending != [(crash.get("step"), crash.get("attempt"))]):
            raise FlowStopped(
                "flow.interrupted_unsettled",
                f"flow {flow_session} changed after its crashed attempt was proved closed; "
                "it is never replayed. Inspect the workspace (`git status`) and start a new flow")
        if kind == "flow-verification":
            from garuda.flows.verification_records import FlowVerificationRecords

            try:
                return FlowVerificationRecords(
                    store.session_dir(flow_session), flow_session).saved_request(meta)
            except (StorageError, OSError, ValueError) as exc:
                raise FlowStopped(
                    "flow.verification_reconciliation_required",
                    "the crashed checked flow's original check request is missing or changed; "
                    "checks are never replayed without it") from exc
        return None
    if pending:
        step, attempt = pending[0]
        raise FlowStopped(
            "flow.interrupted_unsettled",
            f"step {step} (attempt {attempt}) was launched and never settled, so Garuda cannot "
            "prove its process tree is gone; it is never replayed. Inspect the workspace "
            "(`git status`) and start a new flow", step=step)
    if held:
        raise FlowStopped(
            "flow.quarantined",
            f"step {held[0]['step']} (attempt {held[0].get('attempt')}) is quarantined; it is "
            "never replayed: inspect the workspace and start a new flow", step=held[0]["step"])
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    if state == "stopped" and stop.get("code") == QUOTA_WAIT_STOP:
        try:
            resume_at = _quota_reset(store, flow_session, stop)
        except (OSError, ValueError) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "the flow's step records are unreadable; it is never resumed") from exc
        current = time.time() if now is None else now
        if resume_at is not None and current < resume_at:
            raise FlowStopped(
                "flow.resume_quota_wait",
                f"flow {flow_session} is paused on a usage limit that resets at "
                f"{_dt.datetime.fromtimestamp(resume_at, _dt.timezone.utc).isoformat()} "
                "(with Garuda's margin); resume it after that", step=stop.get("step"))
    if kind == "flow-verification":
        from garuda.flows.verification_records import FlowVerificationRecords

        try:
            request = FlowVerificationRecords(
                store.session_dir(flow_session), flow_session).resume_request(meta, owned=True)
        except (StorageError, OSError, ValueError) as exc:
            raise FlowStopped(
                "flow.verification_reconciliation_required",
                "the checked flow's original check request or check records are missing or "
                "changed; checks are never replayed without them") from exc
        if request is None:
            raise FlowStopped(
                "flow.stop_not_resumable",
                f"the checked flow {state} with {stop.get('code') or 'no settled stop'} and has "
                "no resume checkpoint (only a settled step stop before its checks began "
                "resumes); start a new flow")
        return request
    if state == "stopped" and stop.get("code") not in RESUMABLE_CHECKED_STOPS:
        try:
            settled = _stopped_on_settled_refusal(store, flow_session, stop)
        except (OSError, ValueError) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "the flow's step records are unreadable; it is never resumed") from exc
        if not settled:
            raise FlowStopped("flow.stop_not_resumable",
                              f"the flow stopped with {stop.get('code')}, which is not resumable; "
                              "start a new flow")
    return None


def _stopped_on_settled_refusal(store, flow_session: str, stop: dict) -> bool:
    """The flow's recorded stop is its stopped step's settled refusal (#738), read only.

    Proved from the step's latest receipt (:func:`_settled_refusal`, with the same
    code), never from the recorded stop code or its ``refused`` mark alone: a role
    or :data:`PARENT_REFUSALS` code the step did not settle on is not resumable.
    """
    step, code = stop.get("step"), stop.get("code")
    if not isinstance(step, str) or not isinstance(code, str):
        return False
    rows = [row for row in receipts(store, flow_session) if row.get("step") == step]
    # An owned orchestrate attempt (#1242) names its sessions by its closures.
    settled = (_delegate_refusal if rows and rows[-1].get("kind") == "orchestrate"
               and isinstance(rows[-1].get("closures"), list) else _settled_refusal)
    return bool(rows) and settled(rows[-1]) and rows[-1]["stop"].get("code") == code


def refuse_live_flow(leases, flow_session: str) -> None:
    """Refuse a resume while the flow's own process still runs; read only.

    A workspace lease that names the flow and whose owner process (its pid with
    the same start identity) is alive is the flow running now: nothing about
    its attempts may be decided, so ``flow.resume_in_progress`` is raised and
    nothing is written. A dead owner's leftover lease is not live; its
    unsettled attempt is quarantined by :func:`recover` as before.
    """
    from garuda.runtime.recovery import _process_identity, _process_live, same_process

    for holder in leases.live_holders_for_session(flow_session):
        if not isinstance(holder.identity, str) or holder.identity in ("", "unknown"):
            continue
        try:
            alive = (_process_live(holder.pid) is True
                     and same_process(holder.identity, _process_identity(holder.pid)))
        except Exception:
            alive = False
        if alive:
            raise FlowStopped(
                "flow.resume_in_progress",
                f"flow {flow_session} is still running (pid {holder.pid}); this resume "
                "changed nothing. Wait for it to finish, or stop that process, then run "
                f"`garuda flow resume {flow_session}`")


def recover(store, flow_session: str) -> list[str]:
    """Quarantine every launched step that has no receipt. Never replays."""
    directory = flow_dir(store, flow_session) / "receipts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    quarantined = []
    for entry in journal(store, flow_session):
        if entry.get("event") != "intent":
            continue
        name = _receipt_name(entry["step"], entry["attempt"])
        if (directory / name).exists():
            continue
        try:
            _write_once(directory / name, {
                "index": entry.get("index", 0), "step": entry["step"],
                "attempt": entry["attempt"], "status": "quarantined",
                "reason": "the worker stopped after this step was launched; it is not "
                          "replayed — inspect the workspace before continuing",
                "recorded_at": _now(),
            })
        except FileExistsError:
            continue
        quarantined.append(entry["step"])
    if quarantined:
        store.update_meta(flow_session, advanced({"flow_state": "quarantined"}))
        from garuda.flows.notify import QUARANTINED, emit, latest_attempt

        emit(store, flow_session, QUARANTINED, step=quarantined[0],
             attempt=latest_attempt(store, flow_session, quarantined[0]),
             flow_state="quarantined")
    return quarantined


def containers_absent(session_id: str, confinement) -> bool:
    """Whether a closure's ``confinement`` proves both of an owned read-only external
    session's containers, its probe's and its run's, absent from Docker."""
    prefix = f"garuda-role-{session_id}"
    return confinement == {"backend": "docker", "absent": [f"{prefix}-probe", f"{prefix}-run"]}


class FlowRunner:
    """Run one flow. ``launcher`` starts a step's session (see :class:`StepLaunch`)."""

    def __init__(self, store, workspace, name: str, flow: dict, resolved, *, task: str,
                 launcher: Launcher, flow_session: str | None = None,
                 lease_ttl: float | None = None, starter_record: dict | None = None,
                 verification_request=None, verification_permissions=None,
                 prepared_roles: dict | None = None, runtime_catalog=None,
                 authority_sources: tuple = (), operation_binding: dict | None = None,
                 on_admitted=None, approval_handler=None, launch_kind: str = "flow",
                 session_name: str | None = None, execution_workspace: dict | None = None,
                 worktree_plan: dict | None = None, prepared_fallbacks: dict | None = None,
                 background_admission=None, configuration_sources: tuple | None = None,
                 verification_cli_checks: tuple[str, ...] | None = None):
        if (verification_request is None) != (verification_permissions is None):
            raise ValueError("flow verification requires its frozen permission ceiling")
        if verification_cli_checks is not None and (
                verification_request is None or background_admission is not None
                or (operation_binding is not None and launch_kind != "flow")):
            raise ValueError("a saved check selection requires a standalone or owned checked flow")
        if (operation_binding is None) != (on_admitted is None):
            raise ValueError("owned operation binding and admission callback are inseparable")
        if launch_kind not in {"flow", "run"}:
            raise ValueError("unsupported flow launch kind")
        if launch_kind == "run" and (
                operation_binding is None or len(flow.get("steps", [])) != 1
                or any(set(step) - {"id", "role", "write_policy"} for step in flow["steps"])):
            # A run parent hands the role its exact task: one owned step with
            # no flow inputs, outputs or review to describe in a preamble.
            raise ValueError("an owned run parent is exactly one plain role step")
        self.store = store
        self.workspace = str(Path(workspace).resolve())
        self.name = name
        from garuda.config.garuda_yaml import (
            effective_flow_steps,
            validate_flow_branches,
            validate_flow_retries,
            validate_flow_reviews,
        )

        steps_path = f"flows.{name}.steps"
        self.steps = effective_flow_steps(flow, path=steps_path)
        validate_flow_reviews(self.steps, path=steps_path)
        validate_flow_retries(self.steps, path=steps_path)
        validate_flow_branches(self.steps, path=steps_path)
        from garuda.flows import branching

        #: Whether this flow routes on step results (#1054); refused unless enabled,
        #: before any session, lease or step exists.
        self.branching = branching.uses_branching(self.steps)
        checks = [i for i, step in enumerate(self.steps) if branching.is_check(step)]
        if checks and not branching.check_steps_enabled():
            # A check step (#1138) runs a command: refused unless its own setting is on.
            from garuda.config.garuda_yaml import GarudaConfigError

            raise GarudaConfigError(
                branching.CHECK_DISABLED_STOP, f"{steps_path}[{checks[0]}].check",
                "this flow has a check step, which is off; set `flows: {branching: true, "
                "check_steps: true}` in your user-level settings.yaml to run it")
        if self.branching and not branching.enabled():
            from garuda.config.garuda_yaml import GarudaConfigError

            first = next(i for i, step in enumerate(self.steps)
                         if "on_result" in step or branching.is_check(step))
            key = "on_result" if "on_result" in self.steps[first] else "check"
            raise GarudaConfigError(
                branching.DISABLED_STOP, f"{steps_path}[{first}].{key}",
                "this flow branches on step results, which is off; set `flows: {branching: "
                "true}` in your user-level settings.yaml to run it")
        self.flow = flow
        self.resolved = resolved
        self.task = task
        self.launcher = launcher
        self.flow_session = flow_session or str(uuid.uuid4())
        self.dir = flow_dir(store, self.flow_session)
        self.lease_ttl = lease_ttl
        self.starter_record = starter_record
        self.verification_request = verification_request
        self.verification_permissions = verification_permissions
        self.verification_cli_checks = verification_cli_checks
        self.prepared_roles = dict(prepared_roles) if prepared_roles is not None else None
        self.prepared_fallbacks = dict(prepared_fallbacks or {})
        self._fallback_probes = {}
        self._review_approvals = {}
        self.runtime_catalog = runtime_catalog
        self.authority_sources = tuple(authority_sources)
        self.configuration_sources = (self.authority_sources if configuration_sources is None
                                      else tuple(configuration_sources))
        self.operation_binding = dict(operation_binding) if operation_binding is not None else None
        self.on_admitted = on_admitted
        #: Called with the flow session id once the flow is admitted (its session
        #: published, its lease held) and before its first step starts, so a CLI can
        #: say which flow to watch while it runs (#981). Never called for a refusal.
        self.on_started = None
        self.approval_handler = approval_handler
        self.launch_kind = launch_kind
        self.session_name = session_name
        self.execution_workspace = execution_workspace
        self.worktree_plan = worktree_plan
        self.background_admission = background_admission
        self.require_owned = verification_request is not None or operation_binding is not None
        #: A dashboard-owned flow (not a run parent or a queued background run): it
        #: settles interruptions and review continuations so its owned gateway can
        #: resume it, as ``garuda flow resume`` resumes a checked CLI flow.
        self.owned_flow = (operation_binding is not None and background_admission is None
                           and launch_kind == "flow")
        self._evidence = None
        self._evidence_count = 0
        #: A checked CLI flow admitted to run its delegate step in owned workers
        #: (``approvals.owned_delegate``, #1172); set by :meth:`_owned_delegate_gate`.
        self.owned_delegate = False
        #: Its editing delegate sessions are each locked to their own copy
        #: (``approvals.confined_copies``, #1183); set by :meth:`_owned_delegate_gate`.
        self.confined_copies = False
        self._prior_attempts = {}
        #: ``(step, attempt)`` -> the receipt of every attempt this run settled, as
        #: written (#1207).
        self._settled_receipts: dict = {}
        #: ``(step, attempt)`` -> the receipt of a stopped attempt this run settled and
        #: went past (a retried attempt, #1207; routed failures later): the final
        #: coverage check counts it with the done receipts and the prior attempts.
        self._walked_past: dict = {}
        self._owned_snapshot = None
        self._verification_quarantined = False
        self._interrupted_acceptance_receipts = None
        self.quota_recovery = None
        self.quota_recovery_status = None
        #: A checked flow continued after its in-process quota wait
        #: (:mod:`garuda.flows.checked_quota`): its steps get the quota note or brief.
        self.quota_continued = False
        #: Whether the next plain step attempt is the first of a ``flow resume`` (#1204): set
        #: by :meth:`_run`, cleared as soon as any step attempt starts in this process. Only
        #: that attempt (through :meth:`_run_with_retries`) is told the flow was resumed.
        self._resume_note_pending = False
        #: The shared ``flows.protections`` switch (#1203) for this run: decided at the
        #: start of :meth:`_run` (a new flow reads the user setting, a resume the value
        #: recorded in its meta). Nothing changes while it is False.
        self.protections: bool = False
        #: ``approvals.owned_shapes`` (#1207) for this run: decided at the start of
        #: :meth:`_run` for a checked CLI flow or a dashboard flow (a new flow reads
        #: the user setting, a resume the value recorded in its meta). While it is
        #: False a checked flow refuses step ``retries`` as before.
        self.owned_shapes: bool = False
        #: Whether a process waits out a ``flow.infra_wait`` stop of this run and continues
        #: it (#1203): set by :class:`~garuda.flows.service.FlowExecutionService`; None (a
        #: runner built directly) keeps the earlier rule, see :meth:`_infra_waits_here`.
        self.infra_waiter: bool | None = None
        #: A ``garuda flow follow`` round (#1139): ``{origin, round}`` published into
        #: meta at start, and the CI failures or review comments (already filtered,
        #: bounded and redacted) for the reviewed step's first attempt, fenced.
        #: None for every other flow: nothing changes.
        self.flow_follow = None
        self.follow_feedback = None
        #: The trigger and event that started this flow (#1279), recorded as ``trigger``
        #: in its session from the start; None for a flow a person started.
        self.trigger_record: dict | None = None
        #: An unchecked flow resumed from a review step's ``flow.infra_wait``: the
        #: review round it stopped in (#1051).
        self._infra_continuation = None

    def _step_cause(self, outcome: StepResult) -> dict | None:
        """Why a failed step stopped (#749): its session's recorded error code and detail.

        Read from the step session (in-process and owned-worker launches both record
        it there), else the launcher's own reason. Agent-supplied, so redacted and
        bounded again here: the cause lands in the flow's stop and its receipt.
        """
        from garuda.context.redact import redact_text

        meta: Any = {}
        if outcome.session_id and self.store is not None:
            try:
                meta = self.store.load_meta(outcome.session_id)
            except Exception:
                meta = {}
        if not isinstance(meta, dict):
            meta = {}

        def bounded(value, limit):
            if not isinstance(value, str) or not value.strip():
                return None
            return redact_text(" ".join(value.split()))[0][:limit] or None

        cause = {"code": bounded(meta.get("error_code") or outcome.error_code, 120),
                 "detail": bounded(meta.get("error_detail") or outcome.error, 500)}
        if stop_reason := bounded(outcome.stop_reason, 64):
            cause["stop_reason"] = stop_reason  # how the harness ended its turn (#824)
        from garuda.acp.protocol import rate_limit_fields

        # A usage limit's validated reset and window, never text (#834).
        if limit := rate_limit_fields(meta.get("error_limit"), validated=True):
            cause["limit"] = limit
        return cause if any(cause.values()) else None

    def _limit_pause(self, plan, cause: dict | None) -> bool:
        """A Claude step stopped by its usage limit pauses the flow (#834).

        Checked flows included: ``flow.quota_wait`` is in :data:`RESUMABLE_CHECKED_STOPS`,
        so the stop is settled with its resume checkpoint like any resumable checked
        stop, and the checked run waits out the reset (:mod:`garuda.flows.checked_quota`).
        """
        return (plan is not None and plan.runtime_id in PAUSING_LIMIT_RUNTIMES
                and (cause or {}).get("code") in LIMIT_CAUSE_CODES)

    async def _publish(self, session_id: str, updates: dict, *, terminal: bool = False):
        # Every publication is a state change, so it advances `updated_at` (#763);
        # the store merge only defaults it, and `begin` already set it once.
        updates = {"updated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(), **updates}
        if (session_id != self.flow_session or self.launch_kind != "flow"
                or updates.get("flow_state") in {None, "running", "queued"}):
            return await _settled_sync(self.store.update_meta, session_id, updates,
                                       complete_on_cancel=terminal)

        def publish_and_notify():
            # Notify (#1048) in the same settled call, so a cancelled publication
            # still reports its state; the hook never raises and never waits.
            from garuda.flows.notify import notify_flow_state

            value = self.store.update_meta(session_id, updates)
            notify_flow_state(self.store, session_id, updates)
            return value

        return await _settled_sync(publish_and_notify, complete_on_cancel=terminal)

    async def _admit_harnesses(self) -> None:
        """Record the managed harness copies a new flow runs on and hold them (#1056).

        Nothing with ``harnesses.managed_versions`` off. A failure stops the flow
        before its first step rather than run it on copies it cannot keep.
        """
        from garuda.runtime import managed_harnesses

        if not await _settled_sync(managed_harnesses.enabled):
            return
        try:
            admission = await _settled_sync(managed_harnesses.admit, self.store, self.flow_session)
        except (OSError, ValueError) as exc:
            raise FlowStopped("flow.harness_admission_failed", str(exc)) from exc
        await self._publish(self.flow_session, {"harness_admission": admission})

    async def _release_harnesses(self) -> None:
        """End a completed flow's hold on its managed harness copies (never raises)."""
        from garuda.runtime import managed_harnesses

        await _settled_sync(managed_harnesses.release, self.flow_session)

    async def _touch(self) -> None:
        """Advance the flow session's `updated_at` after a step receipt (#763).

        Best effort: a receipt is already durable, and the next state
        publication surfaces a storage failure on its own.
        """
        try:
            await self._publish(self.flow_session, {})
        except Exception:
            pass

    # -- helpers -----------------------------------------------------------------------

    def _version(self) -> str | None:
        from garuda.core.acceptance import fingerprint

        return fingerprint(self.workspace)

    async def _version_for_flow(self) -> str | None:
        return await self._evidence.version() if self._evidence is not None else self._version()

    def _version_binds(self) -> bool:
        """Whether a workspace version can tell candidates apart at all.

        Outside a git work tree every state fingerprints alike, so a matching
        version proves nothing; an unreadable repository proves nothing either.
        """
        from garuda.workspace.diff import BASELINE_UNSUPPORTED_NONREPO, DiffError, capture_baseline

        try:
            return capture_baseline(self.workspace).state != BASELINE_UNSUPPORTED_NONREPO
        except DiffError:
            return False

    def _role_plan(self, role: str, *, step: str | None = None, acp_only: bool = False,
                   no_edits: bool = False):
        """Resolve the role, using its primary for ACP confinement checks.

        A refusal stops the flow at ``step``, the step id, never the role name (#796);
        a per-role check (quota recovery admission) names the first step of that role.
        """
        if step is None:
            from garuda.config.garuda_yaml import step_roles

            step = next((s["id"] for s in self.steps
                         if role in step_roles(s) and role != (s.get("review") or {}).get("by")),
                        None)
        if self.prepared_roles is not None:
            if role not in self.prepared_roles:
                raise FlowStopped("flow.role_unprepared",
                                  f"role {role} is absent from the admitted authority", step=step)
            return self.prepared_roles[role]
        from garuda.agents.fallbacks import choose
        from garuda.agents.setup import prepare_runtime_catalog
        from garuda.runtime.roles import RoleRefused, plan_role

        resolved = replace(self.resolved, role=role)
        catalog = prepare_runtime_catalog(self.workspace)
        # A step's fallback is decided before it launches and lands in its receipt.
        try:
            from garuda.agents import role_agent

            plan = plan_role(resolved, catalog)
            if plan is None or (acp_only and plan.kind != "acp"):
                return None
            if not acp_only:
                plan = choose(plan, resolved, catalog, no_edits=no_edits)
            return role_agent.bind(plan, self.workspace)
        except RoleRefused as exc:
            raise FlowStopped(exc.code, str(exc), step=step) from exc

    def _validate_operation_workspace(self) -> None:
        if self.operation_binding is None:
            return
        expected = self.operation_binding.get("workspace_identity")
        try:
            root = Path((self.execution_workspace or {}).get("source", self.workspace))
            resolved = root.resolve(strict=True)
            info = os.stat(resolved)
        except OSError as exc:
            raise FlowStopped(
                "flow.workspace_changed",
                "the admitted workspace is no longer available") from exc
        if (resolved != root or type(expected) is not list or len(expected) != 2
                or [info.st_dev, info.st_ino] != expected):
            raise FlowStopped(
                "flow.workspace_changed",
                "the admitted workspace identity changed before child launch")
        if self.execution_workspace is not None:
            target = Path(self.workspace)
            info = target.stat()
            if (str(target.resolve(strict=True)) != self.execution_workspace["path"]
                    or [info.st_dev, info.st_ino] != self.execution_workspace["identity"]):
                raise FlowStopped("flow.workspace_changed", "the selected worktree identity changed")

    def _no_edits(self, step: dict, role: str) -> bool:
        spec = self.resolved.config.get("roles", {}).get(role, {})
        return "no-edits" in (step.get("write_policy"), spec.get("write_policy"))

    def _separated(self, plan, *, no_edits: bool) -> bool:
        """Whether this read-only ACP step runs in the opt-in separated tier (#1137):
        the user's ``readonly_without_docker: copy``, no image for the harness, a
        supported harness, and a flow that is neither checked nor owned (those keep
        requiring Docker)."""
        from garuda.runtime.roles import acp_permission
        from garuda.workspace.confined_acp import readonly_tier

        if self.require_owned or plan is None or plan.kind != "acp":
            return False
        if not (plan.harness or {}).get("readonly_without_docker"):
            return False  # flag off: never touch anything beyond today's checks
        return (acp_permission(plan, no_edits=no_edits) == "readonly"
                and readonly_tier(plan.harness, plan.runtime_id) == "separated")

    def _check_confinement_image(self, step: dict, plan, *, no_edits: bool) -> None:
        from garuda.runtime.roles import acp_permission
        from garuda.workspace.confined_acp import separated_unsupported

        if plan is not None and plan.kind == "acp" and acp_permission(plan, no_edits=no_edits) == "readonly":
            if self._separated(plan, no_edits=no_edits):
                return
            try:
                require_image(Confinement.from_config(plan.harness))
            except ConfinementRefused as exc:
                message = exc.message
                if (plan.harness or {}).get("readonly_without_docker"):
                    message = separated_unsupported(plan.harness, plan.runtime_id) or message
                if self.require_owned and (plan.harness or {}).get("readonly_without_docker"):
                    message += ("; a checked or owned flow requires Docker confinement for "
                                "read-only steps, so readonly_without_docker does not apply")
                raise FlowStopped(exc.code, message, step=step["id"]) from exc

    async def _separated_copy(self, step: dict, attempt: int):
        """A throwaway detached copy of the workspace snapshot for a separated step
        (#1137), and a guard on it; refuses like a parallel group's snapshot."""
        import asyncio

        from garuda.workspace import snapshot_proto as snap
        from garuda.workspace.no_edits import NoEditsGuard

        target = self.dir / "snapshots" / f"{step['id']}-{attempt}"
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.exists():  # a leftover of an interrupted run of this same attempt
            await asyncio.to_thread(_remove_copy, target)
        try:
            await asyncio.to_thread(snap.detached_repository, self.workspace, target)
        except snap.SnapshotRefused as exc:
            await asyncio.to_thread(_remove_copy, target)
            raise FlowStopped("flow.snapshot_unavailable", str(exc), step=step["id"]) from exc
        return target, await _settled_sync(NoEditsGuard, target)

    def _check_confinement_images(self) -> None:
        for step in self.steps:
            if self.require_owned and "parallel" in step:
                continue  # owned: refused, or each member checked per attempt (owned_group)
            if "delegate" in step:
                continue  # never confined: its roles are checked by _check_delegate_roles
            if "orchestrate" in step:
                continue  # its roles are checked by _check_orchestrate_roles
            if "signoff" in step or "check" in step:
                continue  # launches no agent
            for role in step.get("parallel") or (step["role"],):
                no_edits = self._no_edits(step, role)
                plan = self._role_plan(role, step=step["id"], acp_only=True)
                self._check_confinement_image(step, plan, no_edits=no_edits)

    def check_roles(self) -> None:
        """Every refusal a start gives because of the flow's roles, launching nothing: for a
        caller that asks whether a flow could start here (``garuda flow new``, #1278)."""
        self._check_confinement_images()
        self._check_review_independence()
        self._check_delegate_roles()
        self._check_orchestrate_roles()
        for step in self.steps:
            for role in step.get("parallel", ()):
                plan = self._role_plan(role, step=step["id"])
                _check_parallel_member(step, role, plan)
                self._check_confinement_image(step, plan, no_edits=True)

    def _check_delegate_roles(self) -> None:
        """Refuse a delegate step's lead, worker or citer role before anything launches."""
        from garuda.config.garuda_yaml import is_edit_delegate
        from garuda.flows import delegate, delegate_edit

        for step in self.steps:
            if "delegate" in step:
                # mode: edit runs its roles as configured (#1136)
                (delegate_edit if is_edit_delegate(step) else delegate).session_plans(self, step)

    def _check_orchestrate_roles(self) -> None:
        """Refuse an orchestrate step's lead or agent role that cannot run there before
        anything launches (#1234): ``flow.orchestrate_role_unsupported``, or
        ``workspace.readonly_unenforced`` for a read-only one nothing enforces."""
        from garuda.flows import orchestrate

        for step in self.steps:
            if "orchestrate" in step:
                orchestrate.session_plans(self, step)

    def _review_plans(self, step: dict, terminal: dict):
        """Resolve the reviewed and reviewer plans, refusing a configured collision.

        The same resolution the review loop launches with; a required review
        whose configured reviewer shares an identity with the reviewed role
        can never finish, so it stops before anything runs.
        """
        from garuda.flows import review as rv

        if "delegate" in step:
            # An editing delegate step (#1136): the reviewer must be independent of
            # both its lead and its worker; ``reviewed_plan`` is the pair.
            from garuda.flows import delegate_edit

            lead_plan, worker_plan, _ = delegate_edit.session_plans(self, step)
            reviewed_plan = (lead_plan, worker_plan)
        elif "orchestrate" in step:
            # Its lead and every agent (#1240): any of them may have made the change.
            from garuda.flows import orchestrate

            reviewed_plan = orchestrate.session_plans(self, step)
        else:
            reviewed_plan = self._role_plan(step["role"], step=step["id"],
                                            no_edits=self._no_edits(step, step["role"]))
        reviewer_plan = self._role_plan(terminal["role"], step=terminal["id"],
                                         no_edits=self._no_edits(terminal, terminal["role"]))
        if step["review"].get("independent", True):
            for role, plan in _reviewed_roles(step, reviewed_plan):
                why = rv.check_independent(self.resolved.config, role, plan,
                                           terminal["role"], reviewer_plan)
                if why:
                    raise FlowStopped("flow.review_not_independent", why, step=terminal["id"])
        return reviewed_plan, reviewer_plan

    def _check_review_independence(self, settled: set | frozenset = frozenset()) -> None:
        """Preflight every required review still to run before the first step (#753).

        ``settled`` names reviewed steps a resume will never run again.
        """
        for step in self.steps:
            if (step.get("review") and step["review"].get("independent", True)
                    and step["id"] not in settled):
                self._review_plans(step, self.steps[-1])

    async def _settle_closed_interruption(self, outcome: StepResult, step: dict, attempt: int,
                                          plan) -> None:
        """Settle the step session of an interruption that stays a cancellation (#898).

        A run parent or a queued background run keeps the cancellation, so its
        attempt is not receipted; its step session must still not read as a
        crashed run. Only when the attempt's closure proves its worker and every
        descendant closed is the session marked cancelled, like the parent; an
        unproved closure leaves it for ``garuda runtime recover``.
        """
        if not self.require_owned:
            return
        try:
            self._closed_step(outcome, step, attempt, plan.record() if plan else None,
                              interrupted=True)
        except FlowStopped:
            return
        await _settled_sync(_settle_interrupted_step, self.store, outcome.session_id,
                            complete_on_cancel=True)

    def _closed_step(self, outcome: StepResult, step: dict, attempt: int, role_record=None,
                     *, interrupted: bool = False, session_step: str | None = None,
                     session_workspace: list | None = None, member: bool = False,
                     contained: bool = False) -> dict:
        """Keep only bound lifetime facts, never raw process output tails.

        Only an ``interrupted`` attempt (#760) may have closed as ``cancelled``:
        its supervisor still published the ECHILD receipt for the whole tree.
        ``session_step`` is an owned delegate session's launch id (``step:label``,
        #1172), which its closure names instead of the step id; its closure is
        bound as :meth:`_delegate_binding` says (``session_workspace``: the
        identity of the session's scratch directory, when the parent has it).
        With ``member`` (#1207) ``session_step`` is an owned parallel group
        member's launch id (``step:role``): it ran in the flow's workspace with no
        scratch directory, so :meth:`_delegate_binding` does not apply; an ACP
        member (always a no-edits role) must prove its containers absent, as a
        no-edits role step does. Its return value is a role step's.
        With ``contained`` (#1253) the session is a read-only external role's of an
        ``orchestrate`` step: it must prove its containers absent in the same way.
        """
        from garuda.core.acceptance_request import is_digest

        closure = outcome.closure
        process = closure.get("process") if isinstance(closure, dict) else None
        if not isinstance(self._owned_snapshot, dict):
            raise FlowStopped("flow.cleanup_unproved",
                              "the parent ownership snapshot is unavailable", step=step["id"])
        expected_owner = {key: self._owned_snapshot["lease"][key]
                          for key in ("pid", "identity", "pgid", "epoch")}
        if (not isinstance(closure, dict) or not isinstance(process, dict)
                or closure.get("version") != 1 or not is_digest(closure.get("request_digest"))
                or closure.get("session_id") != outcome.session_id
                or closure.get("parent_id") != self.flow_session
                or closure.get("step_id") != (session_step or step["id"])
                or closure.get("attempt") != attempt
                or closure.get("parent_owner") != expected_owner
                or (self.operation_binding is not None and closure.get("workspace_identity")
                    != (self.execution_workspace["identity"] if self.execution_workspace else
                        self.operation_binding["workspace_identity"]))
                or not isinstance(closure.get("workspace_identity"), list)
                or len(closure["workspace_identity"]) != 2
                or any(type(value) is not int or value < 0 for value in closure["workspace_identity"])
                or process.get("cleanup") != {"backend": "linux-subreaper", "echild": True}
                or process.get("outcome") not in ({"exited", "cancelled"} if interrupted else {"exited"})
                or not isinstance(process.get("supervisor"), dict)
                or not isinstance(process.get("command"), dict)):
            raise FlowStopped("flow.cleanup_unproved",
                              "step ended without bound descendant closure", step=step["id"])
        delegate = session_step is not None and not member
        if delegate and not self._delegate_binding(closure, session_workspace):
            raise FlowStopped("flow.cleanup_unproved",
                              "a delegate session's closure is not bound to this flow's "
                              "workspace, operation and scratch directory", step=step["id"])
        confinement = closure.get("confinement")
        if contained or (isinstance(role_record, dict) and role_record.get("kind") == "acp" and (
                (member and session_step is not None)
                or (session_step is None and (self._no_edits(step, step["role"])
                                              or role_record.get("permissions") == "readonly")))):
            if not containers_absent(outcome.session_id, confinement):
                raise FlowStopped("flow.cleanup_unproved", "ACP container closure is unproved", step=step["id"])
        return {key: closure[key] for key in ("version", "request_digest", "session_id",
                                             "parent_id", "step_id", "attempt",
                                             "workspace_identity", "parent_owner")} | {
            "process": {key: process[key] for key in ("supervisor", "command", "cleanup",
                                                      "outcome", "exit_code")},
            **({key: closure[key] for key in DELEGATE_CLOSURE_KEYS if key in closure}
               if delegate else {}),
            **({"confinement": confinement} if confinement is not None else {})}

    def _delegate_binding(self, closure: dict, session_workspace: list | None) -> bool:
        """An owned delegate session's closure names what it ran for (#1172 part 3).

        Its ``workspace_identity`` is the workspace its capability lent (the flow's
        workspace: for a dashboard flow the operation's, checked above), never its
        scratch directory, whose identity is ``session_workspace_identity`` (equal to
        ``session_workspace`` when the parent has it). ``operation_id`` is the
        dashboard operation the session ran under, and absent for a CLI flow, so a
        closure published for another operation of the same flow (a start a resume
        superseded, another dashboard's) or for no operation is refused.
        """
        scratch = closure.get("session_workspace_identity")
        if (not isinstance(scratch, list) or len(scratch) != 2
                or any(type(value) is not int or value < 0 for value in scratch)
                or scratch == closure.get("workspace_identity")
                or (session_workspace is not None and scratch != list(session_workspace))):
            return False
        if self.operation_binding is None:
            # A CLI flow has no admitted identity: the lent workspace is the flow's own.
            try:
                info = os.stat(self.workspace)
            except OSError:
                return False
            if closure.get("workspace_identity") != [info.st_dev, info.st_ino]:
                return False
        operation = (self.operation_binding or {}).get("operation_id")
        return closure.get("operation_id") == operation

    def _evidence_coverage(self, entries: list[dict], attempts: list[dict]) -> list[dict]:
        """Tie every settled step intent to its receipt and boundary digest."""
        from garuda.core.acceptance_request import is_digest

        by_attempt = {(row["step"], row["attempt"]): row for row in attempts}
        history = dict(by_attempt)  # every attempt's receipt, for a delegate's reuse
        if (len(by_attempt) != len(attempts) or len(entries) != 2 * len(attempts)
                or len(attempts) > 512):
            raise FlowStopped("flow.evidence_incomplete", "step attempt coverage is incomplete")
        by_id = {step["id"]: step for step in self.steps}
        coverage = []
        for intent, recorded in zip(entries[::2], entries[1::2], strict=True):
            key = intent.get("step"), intent.get("attempt")
            receipt = by_attempt.pop(key, {})
            boundary = receipt.get("evidence_boundary")
            delegate = receipt.get("kind") == "delegate"
            # A parallel group (#1207) by the step's definition, never by a receipt field.
            group = "parallel" in by_id.get(key[0], {})
            orchestrated = "orchestrate" in by_id.get(key[0], {})  # likewise (#1242)
            stopped = (receipt.get("status") == "stopped" and self.verification_cli_checks is not None
                       and ((receipt.get("stop") or {}).get("code") in RESUMABLE_CHECKED_STOPS
                            or _settled_refusal(receipt)
                            or ((delegate or group or orchestrated) and _delegate_refusal(receipt))))
            if (intent.get("event") != "intent" or recorded.get("event") != "receipt"
                    or key != (recorded.get("step"), recorded.get("attempt"))
                    or intent.get("index") != receipt.get("index")
                    or intent.get("index") != by_id.get(key[0], {}).get("index")
                    or key[0] not in by_id
                    or type(key[1]) is not int
                    or not (stopped or (receipt.get("status") == "done" and receipt.get("success") is True))):
                raise FlowStopped("flow.evidence_incomplete", "step receipt does not cover its intent")
            if stopped and boundary is None and not group and not orchestrated and (
                    _unstarted_refusal(receipt)
                    or (receipt["stop"]["code"] == "workspace.readonly_unenforced"
                        and receipt.get("session_id") is None
                        and receipt.get("success") is False)):
                continue  # refused before its worker started: no closure, no evidence
            if (not isinstance(boundary, dict)
                    or not is_digest(boundary.get("boundary_digest"))):
                raise FlowStopped("flow.evidence_incomplete",
                                  "step receipt or boundary does not cover its intent")
            if orchestrated:
                from garuda.flows import orchestrate_owned

                orchestrate_owned.check_patches(self.dir, receipt)
            if key in self._prior_attempts:
                if receipt != self._prior_attempts[key]:
                    raise FlowStopped("flow.evidence_incomplete", "a settled step receipt changed")
            elif orchestrated:
                orchestrate_owned.check_receipt(
                    self, receipt, by_id[key[0]], key[1], history=history,
                    interrupted=stopped and receipt["stop"]["code"] == INTERRUPTED_STOP)
            elif group:
                self._group_closures(receipt, by_id[key[0]], key[1],
                                     interrupted=stopped and (
                                         receipt["stop"]["code"] == INTERRUPTED_STOP
                                         or receipt.get("interrupted") is True))
            elif delegate:
                self._delegate_closures(receipt, by_id[key[0]], key[1],
                                        interrupted=stopped and receipt["stop"]["code"] == INTERRUPTED_STOP,
                                        history=history)
            else:
                self._closed_step(StepResult(receipt["session_id"], True, "",
                                             receipt.get("closure")), by_id[key[0]], key[1], receipt.get("role_plan"),
                                  interrupted=stopped and receipt["stop"]["code"] == INTERRUPTED_STOP)
            coverage.append({"step": key[0], "attempt": key[1],
                             "boundary_digest": boundary["boundary_digest"]})
        return coverage

    def _group_closures(self, receipt: dict, step: dict, attempt: int, *,
                        interrupted: bool) -> None:
        """Every member an owned parallel group attempt launched has its bound closure (#1207).

        ``closures`` lists one proved closure per launched member, labelled with its
        role and bound to its ``step:role`` launch id (:meth:`_closed_step` with
        ``member``, using the member's recorded ``role_plan``). Every member names
        one of the step's roles exactly once; a member with a session has exactly
        the closure entry with its own role and session; a member without a session
        is only a failed one with no outputs (refused before its worker started); a
        closure without its member is refused. Only an interrupted attempt's members
        may have closed as ``cancelled``, and only those it marks so.
        """
        def refuse(why: str):
            raise FlowStopped("flow.evidence_incomplete", why, step=step["id"])

        roles = step.get("parallel")
        closures = receipt.get("closures")
        members = receipt.get("members")
        if (not isinstance(roles, list) or not isinstance(closures, list)
                or not isinstance(members, list) or len(closures) > 512 or len(members) > 512):
            refuse("a parallel group attempt does not list its members' closures")
        by_role: dict[str, dict] = {}
        for member in members:
            if (not isinstance(member, dict) or not isinstance(member.get("role"), str)
                    or member["role"] not in roles or member["role"] in by_role):
                refuse("a parallel group member is malformed")
            by_role[member["role"]] = member
        if set(by_role) != set(roles):
            refuse("a parallel group attempt does not name each of its members once")
        closed: dict[str, str] = {}
        for entry in closures:
            if (not isinstance(entry, dict) or not isinstance(entry.get("label"), str)
                    or entry["label"] not in by_role or entry["label"] in closed.values()
                    or not isinstance(entry.get("session_id"), str) or not entry["session_id"]
                    or entry["session_id"] in closed
                    or (entry.get("interrupted") is True and not interrupted)):
                refuse("a parallel group member's closure is malformed")
            label = entry["label"]
            if by_role[label].get("session_id") != entry["session_id"]:
                refuse("a parallel group closure names no member with its session")
            self._closed_step(StepResult(entry["session_id"], True, "", entry.get("closure")),
                              step, attempt, by_role[label].get("role_plan"),
                              interrupted=entry.get("interrupted") is True,
                              session_step=f"{step['id']}:{label}", member=True)
            closed[entry["session_id"]] = label
        for role, member in by_role.items():
            session = member.get("session_id")
            if not session:
                if member.get("success") is not False or member.get("outputs"):
                    refuse("a parallel group member names no session")
                continue  # refused before its worker started: nothing to close
            if closed.get(session) != role:
                refuse("a parallel group member has no proved closure")

    def _delegate_closures(self, receipt: dict, step: dict, attempt: int, *,
                           interrupted: bool, history: dict | None = None) -> None:
        """Every session an owned delegate attempt launched has its bound closure (#1172).

        A delegate receipt has no single step session: its ``closures`` list one
        proved closure per session the attempt launched (lead, worker, citer, repair),
        each bound to its ``step:label`` launch id. Each member is bound to its own
        session's closure: the closure's label is the member's label, and the
        label's kind (lead, worker, citer) names the member's role. A member reused
        from an earlier attempt of the same step must be found, under the same
        label, among that attempt's closures (following its own reuse);
        ``history`` holds the flow's receipts by ``(step, attempt)``. A member
        without a session is only a failed one with no outputs (a session refused
        before it started). Only an interrupted attempt's sessions may have closed
        as ``cancelled``, and only those it marks so.
        """
        closures = receipt.get("closures")
        members = receipt.get("members")
        if (not isinstance(closures, list) or not isinstance(members, list)
                or not isinstance(step.get("delegate"), dict) or len(closures) > 512):
            raise FlowStopped("flow.evidence_incomplete",
                              "a delegate attempt does not list its sessions' closures",
                              step=step["id"])
        closed: dict[str, str] = {}
        for entry in closures:
            if (not isinstance(entry, dict) or not isinstance(entry.get("label"), str)
                    or not isinstance(entry.get("session_id"), str)
                    or entry["session_id"] in closed
                    or (entry.get("interrupted") is True and not interrupted)):
                raise FlowStopped("flow.evidence_incomplete",
                                  "a delegate session's closure is malformed", step=step["id"])
            self._closed_step(StepResult(entry["session_id"], True, "", entry.get("closure")),
                              step, attempt, interrupted=entry.get("interrupted") is True,
                              session_step=f"{step['id']}:{entry['label']}")
            closed[entry["session_id"]] = entry["label"]
        for member in members:
            if not isinstance(member, dict) or not isinstance(member.get("role"), str):
                raise FlowStopped("flow.evidence_incomplete",
                                  "a delegate member is malformed", step=step["id"])
            label, session = member["role"], member.get("session_id")
            if member.get("role_name") != _delegate_label_role(step, label):
                raise FlowStopped("flow.evidence_incomplete",
                                  "a delegate member's label does not name its role",
                                  step=step["id"])
            if member.get("reused_from") is not None:
                if not _delegate_reused(history or {}, step["id"], attempt, member):
                    raise FlowStopped("flow.evidence_incomplete",
                                      "a reused delegate session has no proved closure in an "
                                      "earlier attempt", step=step["id"])
                continue
            if not session:
                if member.get("status") != "failed" or member.get("outputs"):
                    raise FlowStopped("flow.evidence_incomplete",
                                      "a delegate member names no session", step=step["id"])
                continue  # refused before its session started: nothing to close
            if closed.get(session) != label:
                raise FlowStopped("flow.evidence_incomplete",
                                  "a delegate session has no proved closure", step=step["id"])

    async def _finalize_verification(self, lease, reference, manifest, *, supersedes=None):
        """Keep the original parent until the check commit and state both publish.

        ``supersedes`` (#772) is the digest of an interrupted phase this one
        replaces; the owned prepare re-proves that phase has no possible writer.
        """
        from garuda.core.acceptance_request import CheckContext
        from garuda.core.acceptance_runner import AcceptanceRunner
        from garuda.flows.verification_records import OwnedFlowVerification
        from garuda.runtime.session_state import finished

        request, permissions = self.verification_request, self.verification_permissions
        request.validate_ceiling(permissions)
        if not request.checks:
            raise FlowStopped("flow.verification_not_requested", "no trusted check was selected")
        runner = None
        try:
            candidate = await self._evidence.version()
            identity = manifest["binding"]["workspace_identity"]
            context = CheckContext(self.flow_session, str(uuid.uuid4()), self.workspace,
                                   candidate, reference["manifest_digest"],
                                   tuple(manifest["changed"]), True, tuple(identity))
            publisher = OwnedFlowVerification(self.store, lease, request, context, permissions,
                                              baseline_digest=self._evidence.baseline_digest)
            phase = await publisher.prepare(supersedes=supersedes)
            # The intent precedes any acceptance launch. A crash after the
            # private intent but before this metadata update remains visible
            # and cannot be treated as a fresh flow run.
            await self._publish(self.flow_session, {
                "flow_verification_phase": {"phase_id": context.phase_id,
                                            "digest": phase["phase_digest"]}})
            runner = AcceptanceRunner(self.store)
            result = await lease.race(runner.run(request, context, lease, permissions))
            commitment = await publisher.commit(phase["phase_digest"], result)
            await self._publish(self.flow_session, {
                "flow_state": "completed", "status": "completed",
                "state": finished(success=True, verification=result.verification),
                "acceptance_receipts": result.receipts,
                "flow_verification_commit": commitment}, terminal=True)
            await self._release_harnesses()
        except asyncio.CancelledError:
            # Cancellation before launch authorization, or after a terminal
            # cancellation receipt, leaves no possible writer. Ambiguous
            # activation still retains quarantine.
            if runner is None or not runner.launch_ambiguous:
                if runner is not None:
                    self._interrupted_acceptance_receipts = list(runner.result.receipts)
                raise
            self._verification_quarantined = True
            await lease.stop_heartbeat()
            raise
        except BaseException:
            # An activation or publication may have happened. Retain the
            # original owner until the phase is reconciled; never claim that
            # a failed write rolled the check back.
            self._verification_quarantined = True
            await lease.stop_heartbeat()
            raise

    async def _inputs(self, step: dict, done: list[dict]) -> list[tuple[art.ArtifactRef, str]]:
        """``step``'s checked inputs; a later writer or planner may read a ``patch``
        past later edits (:meth:`_reads_moved_on`, #820)."""
        from garuda.config.garuda_yaml import input_source

        moved_on_ok = self._reads_moved_on(step, step.get("role"))
        version = await self._version_for_flow()
        resolved = []
        for entry in step.get("inputs", []):
            kind, source, member = input_source(entry)
            refs = _input_refs(done, kind, source, member)
            if not refs:
                raise FlowStopped("flow.input_missing",
                                  f"step {entry['from']!r} produced no {kind}" if source
                                  else f"no earlier step produced a {kind}", step=step["id"])
            for ref in refs:
                try:
                    resolved.append((ref, art.load(self.dir, ref, workspace_version=version,
                                                   moved_on_ok=moved_on_ok)))
                except art.ArtifactError as exc:
                    raise FlowStopped(exc.code, str(exc), step=step["id"]) from exc
        return resolved

    def _reads_moved_on(self, step: dict, role: str | None) -> bool:
        """A writing or planning step that reviews nothing: it may read an earlier
        ``patch`` after the workspace moved on (#820). A parallel group, a
        read-only step that does not plan, and any step that outputs a
        ``review`` or ``findings`` (the terminal reviewer always does) keep the
        stale refusal."""
        outputs = step.get("outputs", [])
        if "parallel" in step or not role or "review" in outputs or "findings" in outputs:
            return False
        return not self._read_only(step, role) or "plan" in outputs

    async def _attachments(self, inputs, done: list[dict], *,
                           reviewed: str | None = None) -> dict[str, prompting.Attached]:
        """Garuda's own diff of each ``patch`` input's producer, and whether the
        workspace moved on since it was produced, by ``ref.path`` (#820); and the
        combined requirements table of a parallel group whose ``review`` or
        ``findings`` is an input (#1174).

        The diff is the review packet's evidence for that step: every path
        changed since its first attempt's baseline, in bounded, redacted
        excerpts. ``reviewed``: the step is the terminal reviewer of that step,
        whose review packet already carries its diff, so none is added for it.
        """
        if self.launch_kind == "run":
            return {}
        # A parallel group's combined requirements table, as a fact (#1174).
        attached = self._requirement_facts(inputs, done)
        if not any(ref.type == "patch" for ref, _ in inputs):
            return attached
        from garuda.workspace.evidence import changed_since_baseline, review_diff_evidence

        version = await self._version_for_flow()
        diffs: dict = {}
        for ref, _ in inputs:
            if ref.type != "patch":
                continue
            if ref.producer_step != reviewed and ref.producer_step not in diffs:
                first = await _settled_sync(self._first_attempt, ref.producer_step, done)
                base = self._first_session(first)
                changed = await _settled_sync(changed_since_baseline, self.store, base,
                                              self.workspace)
                # As the review packet: a list computed now is the whole change set.
                diffs[ref.producer_step] = prompting.diff_body(await _settled_sync(
                    review_diff_evidence, self.store, base, self.workspace, changed,
                    changed_total=None if changed is None else len(changed),
                    changed_complete=None if changed is None else True))
            attached[ref.path] = prompting.Attached(
                moved_on=art.moved_on(ref, version), diff=diffs.get(ref.producer_step),
                unchanged_attempt=(None if ref.producer_step == reviewed
                                   else self._unchanged_attempt(ref, done)))
        return attached

    def _unchanged_attempt(self, ref, done: list[dict]) -> int | None:
        """The attempt of ``ref``'s producer whose receipt says it changed nothing (#1205)."""
        if not self.protections:
            return None
        try:
            rows = [*receipts(self.store, self.flow_session), *done]
        except (OSError, ValueError):
            return None
        found = [r for r in rows if r.get("step") == ref.producer_step
                 and r.get("attempt") == ref.attempt]
        return ref.attempt if found and found[-1].get("change") == patch_change.UNCHANGED else None

    def _read_only(self, step: dict, role: str) -> bool:
        """A ``no-edits`` step or a ``readonly`` role: one that must not change files."""
        spec = self.resolved.config.get("roles", {}).get(role, {})
        return self._no_edits(step, role) or spec.get("permissions") == "readonly"

    def _retries_refused(self) -> bool:
        # A checked CLI flow is owned too (its verification request), but it is not a
        # run parent or a queued run: with owned_shapes (#1207) only those still refuse.
        return retries_refused(verification=self.verification_request is not None,
                               owned_parent=(self.require_owned and not self.owned_flow
                                             and not self.owned_shapes),
                               quota_recovery=self.quota_recovery is not None,
                               owned_shapes=self.owned_shapes)

    def _retries(self, step: dict) -> int:
        """Automatic retries of a plain step: explicit ``retries``, else the switch's default."""
        if "retries" in step or not self.protections:
            return step.get("retries", 0)
        return protections.default_retries(
            step, on=True, read_only=self._read_only(step, step["role"]),
            refused=self._retries_refused())

    def _applied_protections(self) -> dict:
        # Only steps that reach _run_with_retries: not a reviewed flow's terminal reviewer,
        # which runs once per review round.
        reviewed = any(s.get("review") for s in self.steps)
        plain = [s for i, s in enumerate(self.steps) if s.get("role") and not any(
            k in s for k in ("parallel", "signoff", "delegate", "review", "check"))
            and not (reviewed and i == len(self.steps) - 1)]

        def acp(s) -> bool:
            # The roles whose sessions get the step's limits: a role step's role, a
            # parallel group's members (_run_group), a delegate step's lead, workers
            # and citer (delegate.py) and an orchestrate step's lead and agents
            # (orchestrate.py, #1236); listed when any of them runs on ACP.
            if any(k in s for k in ("check", "signoff")):
                return False
            if "parallel" in s:
                roles = list(s["parallel"])
            elif "delegate" in s:
                roles = [r for r in ((s.get("delegate") or {}).get(k)
                                     for k in ("lead", "worker", "citer")) if r]
            elif "orchestrate" in s:
                from garuda.flows.orchestrate import step_roles

                roles = step_roles(s)
            else:
                roles = [s["role"]] if s.get("role") else []
            for role in roles:
                try:
                    plan = self._role_plan(role, step=s["id"])
                except Exception:  # noqa: BLE001 - unresolved: not listed
                    continue
                if plan is not None and plan.kind == "acp":
                    return True
            return False

        return protections.applied(
            self.flow, self.steps,
            read_only_ids={s["id"] for s in plain if self._read_only(s, s["role"])},
            refused=self._retries_refused(),
            acp_ids={s["id"] for s in self.steps if acp(s)},
            infra_wait=self._infra_waits_here(),
            # Every role step's turns go through _turn_spec (#1206).
            watch_ids={s["id"] for s in self.steps if s.get("role") and not any(
                k in s for k in ("parallel", "signoff", "delegate", "check")) and acp(s)})

    def _prompt(self, step: dict, role: str, inputs, *, read_only: bool | None = None,
                extra=None, attached=None, sizes: list | None = None) -> str:
        """The step's prompt (:func:`garuda.flows.prompting.assemble`); ``extra`` ends it.
        ``sizes`` receives its parts' sizes (#832)."""
        if read_only is None and self.launch_kind != "run":
            read_only = self._read_only(step, role)
        return prompting.assemble(task=self.task, flow=self.name, step=step, role=role,
                                  inputs=inputs, read_only=bool(read_only),
                                  run=self.launch_kind == "run", extra=extra,
                                  attached=attached, sizes=sizes)

    # -- running -----------------------------------------------------------------------

    def _resume_request(self):
        from garuda.core.acceptance_records import digest

        return {"version": 1, "checks": list(self.verification_cli_checks),
                "request": self.verification_request.identity, "flow": digest(self.flow),
                "binding": self.verification_request.binding()}

    def _same_resume_request(self, saved) -> bool:
        """``saved`` is this run's request; one saved before it kept its
        ``binding`` (#661) is compared without it."""
        current = self._resume_request()
        if isinstance(saved, dict) and "binding" not in saved:
            current.pop("binding")
        return saved == current

    def _verification_records(self):
        from garuda.flows.verification_records import FlowVerificationRecords

        return FlowVerificationRecords(self.store.session_dir(self.flow_session), self.flow_session)

    def _checked_history(self):
        from garuda.core.session_records import (
            BoundedSessionRecords,
            RecordError,
            list_json,
            parse_json,
        )

        reader = BoundedSessionRecords(self.store.root, byte_budget=16 * 1024 * 1024)
        directory = Path(self.flow_session) / "flow"
        with reader.selected_session(self.flow_session):
            names = list_json(reader, directory / "receipts", entry_limit=512)
            attempts = [parse_json(reader.read(directory / "receipts" / name)) for name in names]
            try:
                raw = reader.read(directory / JOURNAL)
            except RecordError as exc:
                if attempts or not isinstance(exc.__cause__, FileNotFoundError):
                    raise
                raw = b""
        return [parse_json(line) for line in raw.splitlines()], attempts

    def _resume_inputs(self, expected_checkpoint):
        from garuda.core.acceptance_records import digest
        from garuda.core.acceptance_request import is_digest
        from garuda.runtime.strict_store import CorruptRecord, StorageError

        try:
            prior = self.store.load_meta(self.flow_session)
            owned = self.operation_binding is not None
            if not self._same_resume_request(self._verification_records().resume_request(prior, owned=owned)):
                raise CorruptRecord("the original check authority or flow definition changed")
            if owned:
                self._owned_start(prior)
            checkpoint = prior["flow_resume_checkpoint"]
            baseline = prior["flow_evidence_baseline"]["baseline_digest"]
            entries, attempts = self._checked_history()
            if (checkpoint != expected_checkpoint or not is_digest(baseline)
                    or checkpoint["attempts"] != digest([entries, attempts])
                    or prior["workspace"] != self.workspace or prior["task"] != self.task):
                raise CorruptRecord("the stopped flow's history or workspace changed")
            # The stop was published only after verifying these exact receipts
            # against their original live owners. Keep their closure bindings.
            self._prior_attempts = {(row["step"], row["attempt"]): row for row in attempts}
            coverage = self._evidence_coverage(entries, attempts)
            existing = sorted(attempts, key=lambda row: (row["index"], row["attempt"]))
            return prior, baseline, checkpoint["candidate"], coverage, existing
        except (StorageError, OSError, ValueError, KeyError, TypeError) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "original check authority or stopped flow evidence could not be proved") from exc

    def _resume_hint(self) -> str:
        """What continues this flow after a resumable stop."""
        if self.operation_binding is None:
            return "`garuda flow resume`"
        return "the dashboard's Resume (`POST /api/scenarios/resume`)"

    def _stray_next_step(self) -> str:
        """What follows a read-only step's ``flow.no_edits_changed`` once the user
        has removed or restored its paths (#1217)."""
        if self.operation_binding is None and self.verification_cli_checks is None:
            return (f"`garuda flow resume {self.flow_session}` (a resume refuses while they are "
                    "still there)")
        if self.verification_cli_checks is not None:
            return (f"start a new flow (`garuda flow run {self.name}`); a checked flow does not "
                    "resume from flow.no_edits_changed")
        return ("start a new flow from the dashboard; a dashboard flow does not resume "
                "from flow.no_edits_changed")

    async def _refused_turn(self, outcome: StepResult, plan) -> bool:
        """Whether a flow ACP step's last harness turn ended ``refusal`` (#1216).

        An owned worker reports the stop reason only for a failed step, so a
        ``None`` falls back to the step session's own event trail; unreadable is no.
        """
        if self.launch_kind != "flow" or plan is None or plan.kind != "acp":
            return False
        reason = outcome.stop_reason
        if reason is None:
            try:
                trail = await _settled_sync(measure.activity, self.store, outcome.session_id)
            except Exception:
                return False
            reason = trail.get("stop_reason")
        return reason == "refusal"

    def _infra_waits_here(self) -> bool:
        """Whether a process waits out this run's ``flow.infra_wait`` stop and continues it:
        the service says so (``infra_waiter``: ``garuda flow run``/``resume`` and the SDK
        wait; ``garuda flow follow`` rounds and quota recovery do not); unset, a runner
        built directly keeps the earlier rule (no dashboard operation)."""
        if self.infra_waiter is not None:
            return bool(self.infra_waiter) and self.operation_binding is None
        return self.operation_binding is None

    def _infra_wait_on(self) -> bool:
        """Whether the infra wait applies: the flow's own key, else this run's switch value."""
        # The default only where a process waits for the stop.
        return protections.infra_wait_on(
            self.flow, self.protections and self._infra_waits_here())

    def _infra_stop(self, step_id: str, failed: str, cause: dict | None) -> FlowStopped | None:
        """``flow.infra_wait`` for a step whose session failed on an infrastructure error,
        in a flow that turned the wait on (#1051); ``None`` keeps today's stop."""
        from garuda.flows import infra_wait

        if not self._infra_wait_on() or not infra_wait.transient_cause(cause):
            return None
        try:
            rows = receipts(self.store, self.flow_session)
        except (OSError, ValueError):
            return None  # unclear: keep today's stop
        wait = infra_wait.plan(rows, step_id)
        stop = FlowStopped(INFRA_WAIT_STOP, infra_wait.message(failed, wait, self._resume_hint(),
                                               waits=self._infra_waits_here()),
                           step=step_id, cause=cause)
        stop.wait = wait
        return stop

    async def _quarantine_unbound(self, exc: BaseException, lease) -> None:
        """Quarantine an owned resume that failed before its binding without proved cleanup.

        Its resume evidence worker or another owned helper may still be live, so
        the stopped flow must not keep its resumable stop: it is published
        quarantined (sticky, never resumed) and the lease keeps its quarantine,
        so neither another resume nor a released lease can admit a replay. A
        failure that proves nothing launched leaves the flow as it was.
        """
        from garuda.runtime.process_supervision import CleanupUncertain

        if not (isinstance(exc, CleanupUncertain) or self._verification_quarantined
                or (isinstance(exc, FlowStopped) and exc.code in QUARANTINE_STOPS)):
            return
        await lease.stop_heartbeat()
        await self._publish(self.flow_session, {
            "flow_state": "quarantined", "status": "failed",
            "flow_stop": {"code": exc.code if isinstance(exc, FlowStopped) else "flow.cleanup_unproved",
                          "step": getattr(exc, "step", None),
                          "message": f"a resume could not prove its owned workers closed before "
                                     f"it started: {exc}"}})

    def _owned_start(self, prior: dict) -> None:
        """The resumed flow's recorded start binds the same plan, authority and workspace."""
        start = prior.get("flow_operation")
        if (not isinstance(start, dict) or prior.get("workspace") != self.workspace
                or prior.get("task") != self.task
                or any(start.get(key) != self.operation_binding.get(key)
                       for key in ("plan_digest", "authority_digest", "workspace_identity"))):
            raise FlowStopped("flow.resume_record_mismatch",
                              "the resumed flow's start record, workspace or task disagrees "
                              "with this resume")

    def _owned_resume_inputs(self, crash: dict | None = None) -> tuple[dict, dict | None]:
        """The stopped owned flow (without checks) this resume continues, proved under its lease.

        With ``crash`` it is the proved crashed attempt's open intent too: the journal
        must end with it (the flow's other attempts all settled).
        """
        from garuda.runtime.strict_store import StorageError

        try:
            prior = self.store.load_meta(self.flow_session)
        except StorageError as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "protected flow metadata is unavailable") from exc
        self._owned_start(prior)
        if owned_resume_check(self.store, self.flow_session, prior, crash=crash) is not None:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "a checked owned flow resumes only from its checkpoint")
        if crash is None:
            return prior, None
        try:
            entries = journal(self.store, self.flow_session)
        except (OSError, ValueError) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "the crashed flow's journal is unreadable") from exc
        intent = entries[-1] if entries else {}
        if (intent.get("event") != "intent"
                or (intent.get("step"), intent.get("attempt")) != (crash["step"], crash["attempt"])):
            raise FlowStopped("flow.interrupted_unsettled",
                              "the crashed flow's journal no longer ends with the proved "
                              "attempt's intent; it is never replayed", step=crash["step"])
        return prior, intent

    def _crash_inputs(self, crash: dict):
        """The settled history of a checked flow whose parent died mid-step, read only.

        The original check request and flow definition must be unchanged, the
        journal must hold exactly the settled attempts' intent/receipt pairs and
        then the crashed attempt's intent, and every settled attempt must be
        covered by its evidence boundary.
        """
        from garuda.core.acceptance_request import is_digest
        from garuda.runtime.strict_store import CorruptRecord, StorageError

        try:
            prior = self.store.load_meta(self.flow_session)
            if not self._same_resume_request(self._verification_records().saved_request(prior)):
                raise CorruptRecord("the original check authority or flow definition changed")
            if self.operation_binding is not None:
                self._owned_start(prior)
                if owned_resume_check(self.store, self.flow_session, prior, crash=crash) is None:
                    raise CorruptRecord("the crashed owned flow has no checks")
            baseline = prior["flow_evidence_baseline"]["baseline_digest"]
            entries, attempts = self._checked_history()
            intent = entries[-1] if entries else {}
            key = (crash["step"], crash["attempt"])
            if (not is_digest(baseline) or intent.get("event") != "intent"
                    or (intent.get("step"), intent.get("attempt")) != key
                    or any((row["step"], row["attempt"]) == key for row in attempts)
                    or prior["workspace"] != self.workspace or prior["task"] != self.task):
                raise CorruptRecord("the crashed flow's history or workspace changed")
            # Each settled receipt was verified by the owner that wrote it, before
            # it wrote it; keep their closure bindings, as a checked resume does.
            self._prior_attempts = {(row["step"], row["attempt"]): row for row in attempts}
            coverage = self._evidence_coverage(entries[:-1], attempts)
            existing = sorted(attempts, key=lambda row: (row["index"], row["attempt"]))
            return prior, baseline, coverage, existing, intent
        except (StorageError, OSError, ValueError, KeyError, TypeError) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "the crashed flow's check authority or step history could not be "
                              "proved; checks are never replayed past it") from exc

    async def _settle_crashed(self, crash: dict, intent: dict, lease) -> dict:
        """Write the receipt of the crashed attempt's open intent: stopped, ``flow.interrupted``.

        Its evidence boundary is the workspace as the dead attempt left it, and
        its ``crash`` record is the proof that attempt's process tree is gone.
        The journal gets the attempt's receipt entry, so it keeps two entries
        per attempt.
        """
        from garuda.flows import long_step
        from garuda.runtime.process_supervision import CleanupUncertain

        step_id, attempt = crash["step"], crash["attempt"]
        step = next((s for s in self.steps if s["id"] == step_id), None)
        # An orchestrate attempt only with a proof over every session it launched (#1242).
        orchestrated = step is not None and "orchestrate" in step
        if (step is None or "parallel" in step or "delegate" in step
                or orchestrated != (crash.get("orchestrate") is True)):
            raise FlowStopped("flow.verification_reconciliation_required",
                              f"the crashed attempt's step {step_id} is not a plain step of this flow",
                              step=step_id)
        recovered: dict = {}
        if orchestrated:
            from garuda.flows import orchestrate_owned

            recovered = await _settled_sync(orchestrate_owned.crash_fields, self, step, attempt,
                                            crash)
        boundary = None
        if self._evidence is not None:
            try:
                boundary = await self._evidence.boundary(self._evidence_count, step_id, attempt)
            except CleanupUncertain:
                await lease.stop_heartbeat()
                raise
            except Exception as exc:
                raise FlowStopped("flow.evidence_unavailable",
                                  "the crashed attempt's evidence could not be published",
                                  step=step_id) from exc
            self._evidence_count += 1
        how = ("the dashboard's owned resume" if self.operation_binding is not None
               else "`garuda flow resume`")
        stop = FlowStopped(
            INTERRUPTED_STOP,
            f"step {step_id} (attempt {attempt}) was interrupted: the flow's process died while it "
            f"ran, and {how} proved its owned worker, its subreaper supervisor and "
            "every descendant gone before running the step again as a new attempt", step=step_id)
        progress = self.dir / "progress" / f"{step_id}-{attempt}.jsonl"
        receipt = {
            "index": intent.get("index"), "step": step_id, "role": step.get("role"),
            "attempt": attempt, "session_id": crash.get("session_id"), "success": False,
            "inputs": [], "outputs": [], "recorded_at": _now(), "role_plan": None,
            "evidence_boundary": boundary, "crash": dict(crash),
            **({"progress": f"progress/{progress.name}"} if progress.is_file() else {}),
            # The dead loop never reported its counts: the last known ones, marked
            # as recovered from the progress records (``turn_loop_source``).
            **long_step.recovered_fields(progress), **recovered,
            "status": "stopped", "stop": _stop_record(stop)}
        await self._record_step_receipt(receipt)
        self._prior_attempts[(step_id, attempt)] = receipt
        return receipt

    def _attempt_brief(self, step: dict, attempt: int, *, how: str,
                       review: dict | None = None) -> str | None:
        """The brief that starts a long step's new attempt (#866), or None.

        :func:`garuda.flows.memory.resume_brief` from the step's records: why it
        restarted (the previous attempt's receipt: an interruption, a usage limit
        with when it stopped and when it resets, a quota wait, the loop's own
        pauses, a failure; ``how`` it came to run again) and what the latest
        earlier attempt recorded (its turns, the files changed since the first
        attempt, the last progress note, fenced). Only the attempts since the last
        one that finished count (a review round's candidate is the round brief's).
        None for a first attempt, after a finished one, and when no earlier
        attempt recorded a turn, unless the previous one ended in a turn the loop
        never records (an interruption or a usage limit).
        """
        from garuda.flows import long_step, memory
        from garuda.flows.prompting import new_marker

        if attempt <= 1:
            return None
        try:
            found = [r for r in receipts(self.store, self.flow_session)
                     if isinstance(r, dict) and r.get("step") == step["id"]
                     and type(r.get("attempt")) is int and r["attempt"] < attempt]
        except (OSError, ValueError):
            return None
        rows = {r["attempt"]: r for r in found}
        previous = rows.get(attempt - 1)
        if previous is None or previous.get("status") == "done":
            return None
        floor = max([a for a, r in rows.items() if r.get("status") == "done"]
                    + [(review or {}).get("reviewed_attempt") or 0])
        history = [(a, long_step.read_progress(self.dir / "progress" / f"{step['id']}-{a}.jsonl"))
                   for a in range(max(floor + 1, attempt - memory.EARLIER_KEPT), attempt)]
        stop = previous.get("stop") if isinstance(previous.get("stop"), dict) else {}
        unrecorded = (stop.get("code") == INTERRUPTED_STOP
                      or (stop.get("cause") or {}).get("code") in LIMIT_CAUSE_CODES)
        if not unrecorded and not any(records for _, records in history):
            return None
        brief = memory.resume_brief(
            step=step["id"], attempt=attempt, why=memory.restart_reason(previous, how=how),
            history=history, missing=list(step.get("outputs", [])),
            earlier=memory.earlier_attempts(found, step=step["id"], before=attempt),
            review=review)
        return brief.render(new_marker(brief.bodies()))[:long_step.MAX_BRIEF]

    def _previous_facts(self, step: dict, attempt: int, role: str, how: str) -> str | None:
        """:func:`garuda.flows.memory.attempt_facts` for a plain step's previous attempt (#1204).

        None when that attempt has no usable receipt; a record that cannot be read never
        fails the step (its prompt is then today's).
        """
        try:
            return self._build_previous_facts(step, attempt, role, how)
        except Exception:  # noqa: BLE001 - a malformed record never fails the step
            return None

    def _build_previous_facts(self, step: dict, attempt: int, role: str, how: str) -> str | None:
        from garuda.flows import memory

        previous = next((r for r in receipts(self.store, self.flow_session)
                         if isinstance(r, dict) and r.get("step") == step["id"]
                         and r.get("attempt") == attempt - 1), None)
        if not isinstance(previous, dict):
            return None
        editing = not self._read_only(step, role)
        changed = total = None
        session_id = previous.get("session_id")
        if editing and isinstance(session_id, str) and session_id:
            try:
                meta = self.store.load_meta(session_id)
                found, count = meta.get("delta_changed"), meta.get("delta_changed_total")
                if isinstance(found, list) and all(isinstance(p, str) for p in found) \
                        and type(count) is int:
                    changed, total = found, count
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                changed = total = None
        return memory.attempt_facts(previous, step=step, how=how, editing=editing,
                                    changed=changed, changed_total=total)

    async def _stop_checkpoint(self, lease):
        from garuda.core.acceptance_records import digest
        from garuda.core.acceptance_work import AcceptanceWorkError
        from garuda.runtime.process_supervision import CleanupUncertain
        from garuda.runtime.strict_store import StorageError

        try:
            entries, attempts = await _settled_sync(self._checked_history)
            self._evidence_coverage(entries, attempts)
            return {"attempts": digest([entries, attempts]),
                    "candidate": await self._evidence.version(), "id": uuid.uuid4().hex}
        except CleanupUncertain as exc:
            await lease.stop_heartbeat()
            raise FlowStopped("flow.cleanup_unproved",
                              "the stopped flow evidence worker did not settle") from exc
        except (AcceptanceWorkError, StorageError, OSError, ValueError, KeyError, TypeError, FlowStopped) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "the stopped flow evidence could not be recorded") from exc

    def _begin(self) -> None:
        # A reserved ID is not permission to reuse an earlier or partially
        # published session. Reserve the directory only after the workspace
        # lease has been acquired.
        if self.background_admission is not None:
            self.background_admission.validate()
            meta = self.store.load_meta(self.flow_session)
            policy = meta.get("publication_policy")
            if (meta.get("background_operation") != self.background_admission.operation
                    or meta.get("flow_operation") is not None or self.dir.exists()
                    or not isinstance(policy, dict) or policy.get("kind") not in {"owned-flow", "flow-verification"}
                    or policy.get("session_id") != self.flow_session):
                raise FlowStopped("flow.background_invalid", "queued parent cannot be adopted")
            self.store.update_meta(self.flow_session, advanced({
                "workspace": self.workspace, "status": "running"}))
        else:
            try:
                self.store.session_dir(self.flow_session).mkdir(
                    mode=0o700, parents=True, exist_ok=False)
            except FileExistsError as exc:
                raise FlowStopped("flow.session_exists", "the flow session already exists") from exc
            if self.require_owned:
                from garuda.core.session_publication import protect_session

                protect_session(
                    self.store.session_dir(self.flow_session) / "meta.json",
                    kind="flow-verification" if self.verification_request is not None else "owned-flow")
            self.store.begin(self.flow_session, task=self.task, model="flow",
                             agent=f"flow:{self.name}", workspace=self.workspace, name=self.session_name)
        # Path.mkdir(parents=True) creates missing ancestors with the default
        # mode, which makes the flow directory too open for owned records.
        self.dir.mkdir(mode=0o700)
        request_reference = (self._verification_records().save_resume_request(self._resume_request())
                             if self.verification_cli_checks is not None else None)
        self.store.update_meta(self.flow_session, {
            "kind": "flow", "flow": {"name": self.name, "steps": [s["id"] for s in
                                                                 self.steps]},
            "flow_plan": step_plan(self.steps, self.resolved.config),
            "flow_state": "running",
            **({"flow_resume_request": request_reference} if request_reference is not None else {}),
            "review_policies": [{"step": s["id"], "reviewer": s["review"]["by"],
                                 "policy": "required" if s["review"].get("independent", True) else "waived"}
                                for s in self.steps if "review" in s],
            **({"starter": self.starter_record} if self.starter_record is not None else {}),
            **({"trigger": self.trigger_record} if self.trigger_record is not None else {}),
            **({"flow_operation": self.operation_binding}
               if self.operation_binding is not None else {}),
            **({"launch_kind": "run"} if self.launch_kind == "run" else {}),
            **({protections.META_KEY: protections.record(True),
                protections.APPLIED_KEY: self._applied_protections()}
               if self.protections else {}),
            **({"flow_owned_shapes": True} if self.owned_shapes else {})})
        if self.quota_recovery_status is not None:
            self.store.update_meta(self.flow_session, {"quota_recovery": self.quota_recovery_status})
        elif self.require_owned:
            from garuda.flows.quota_recovery import RecoveryStore

            if RecoveryStore().settings().get("enabled") is True:
                self.store.update_meta(self.flow_session, {"quota_recovery": {
                    "state": "unsupported", "reason": "owned flow recovery is not supported"}})
        if self.execution_workspace is not None:
            from garuda.interfaces.session_service import plan_meta

            self.store.update_meta(self.flow_session, {
                **plan_meta(self.worktree_plan),
                "flow_execution_workspace": self.execution_workspace})
        (self.dir / "receipts").mkdir(mode=0o700)

    async def _parallel_edits_gate(self) -> None:
        """Refuse a delegate step with ``mode: edit`` while ``approvals.parallel_edits``
        is off, before the lease or any session (#1136)."""
        from garuda.config.garuda_yaml import is_edit_delegate, parallel_edits_enabled

        self._orchestrate_gate()
        edit = next((step for step in self.steps if is_edit_delegate(step)), None)
        if edit is not None and not parallel_edits_enabled(self.resolved.config):
            from garuda.flows.delegate_edit import DISABLED_MESSAGE, DISABLED_STOP

            raise FlowStopped(DISABLED_STOP, DISABLED_MESSAGE, step=edit["id"])

    def _orchestrate_gate(self) -> None:
        """Refuse a flow with an orchestrate step (#1234) in a run that cannot hold it
        yet, or while ``flows.orchestrate`` is off, before the lease or any session.

        A checked CLI flow and a dashboard flow run it as owned workers (#1242); other
        owned or queued runs, quota recovery continuations and owned runs with
        ``approvals.confined_copies`` refuse it (``flow.orchestrate_unsupported``); with
        the user-level switch off it is ``flow.orchestrate_disabled``. A no-op for a flow
        without one. Every gate that admits a delegate step asks this first.
        """
        from garuda.flows import orchestrate

        refusal = orchestrate.run_refusal(self)
        if refusal is not None:
            step = next(s for s in self.steps if "orchestrate" in s)
            raise FlowStopped(*refusal, step=step["id"])

    def _owned_shapes_admitted(self, *, resume: bool) -> bool:
        """``approvals.owned_shapes`` for this run (#1207), decided before any refusal.

        Only a checked CLI flow or a dashboard flow (the kinds
        :meth:`_owned_delegate_gate` admits) can have it. A new run reads the user
        setting; a resume reads the value its flow recorded when it started, never
        the live setting, and unreadable meta is off (fail closed).
        """
        from garuda.config import garuda_yaml

        checked_cli = (self.verification_cli_checks is not None and self.operation_binding is None
                       and self.background_admission is None and self.launch_kind == "flow"
                       and self.quota_recovery is None)
        dashboard = self.owned_flow and self.quota_recovery is None
        if not (checked_cli or dashboard):
            return False
        if resume:
            try:
                return self.store.load_meta(self.flow_session).get("flow_owned_shapes") is True
            except Exception:  # noqa: BLE001 - unreadable meta is off (fail closed)
                return False
        return garuda_yaml.owned_shapes_enabled(self.resolved.config)

    def _owned_delegate_gate(self) -> None:
        """Admit an owned flow's delegate step, or refuse it before the lease (#1172).

        Only a checked CLI flow (``garuda flow run --check`` and its ``flow resume``)
        or a dashboard-started flow (an owned flow start or owned resume, checked or
        not, #1172 parts 3 and 4) with ``approvals.owned_delegate: true`` runs one, in
        either mode (an editing step also needs ``approvals.parallel_edits``, checked
        by :meth:`_parallel_edits_gate`). A run parent, a queued background run and a
        quota recovery continuation refuse exactly as before the setting existed, as
        does everything with the setting off.
        """
        from garuda.config.garuda_yaml import owned_delegate_enabled

        self._orchestrate_gate()
        first = next(step for step in self.steps if "delegate" in step)
        checked_cli = (self.verification_cli_checks is not None and self.operation_binding is None
                       and self.background_admission is None and self.launch_kind == "flow"
                       and self.quota_recovery is None)
        # A dashboard flow start or owned resume (its gateway's operation binding; not a
        # role run's parent or a queued background run, which owned_flow excludes).
        dashboard = self.owned_flow and self.quota_recovery is None
        if not ((checked_cli or dashboard) and owned_delegate_enabled(self.resolved.config)):
            raise FlowStopped(DELEGATE_OWNED_STOP,
                              DELEGATE_OWNED_REASON + f"; run `garuda flow run {self.name}` "
                              "from a terminal without --check. A checked or dashboard flow runs "
                              "it with approvals.owned_delegate: true in your user garuda.yaml",
                              step=first["id"])
        self.owned_delegate = True
        self._confined_copies_gate()

    def _confined_copies_gate(self) -> None:
        """With ``approvals.confined_copies: true`` (#1183), lock every session of an
        admitted owned editing delegate step to its own copy, or refuse before the flow
        session, its lease or any step exists (``flow.copy_confinement_unavailable``):
        this host offers no Landlock or no unprivileged user namespaces, or a harness
        state directory overlaps the sessions root or the workspace. Never a silent
        fallback."""
        from garuda.config.garuda_yaml import confined_copies_enabled, is_edit_delegate

        self._orchestrate_gate()
        edit = next((step for step in self.steps if is_edit_delegate(step)), None)
        if edit is None or not confined_copies_enabled(self.resolved.config):
            return
        from garuda.runtime import copy_confinement

        reason = copy_confinement.unavailable_reason()
        if reason is None:
            # Every harness's state directories, whichever a role or its fallback uses.
            reason = copy_confinement.state_conflict(
                sorted(copy_confinement.HARNESS_STATE), [self.store.root, self.workspace])
        if reason is not None:
            raise FlowStopped(copy_confinement.UNAVAILABLE,
                              copy_confinement.refusal_message(reason), step=edit["id"])
        self.confined_copies = True

    def _lease_mode(self) -> str:
        if self.require_owned:
            if (self.launch_kind == "run" and self.verification_request is None
                    and all(self._no_edits(s, s.get("role", "")) for s in self.steps
                            if "signoff" not in s)):
                return "read-only"
            return "mutating"
        # A delegate step is not a no-edits step (its sessions are only guarded), so a
        # flow with one holds the workspace exclusively.
        if all("role" in s and self._no_edits(s, s["role"])
               for s in self.steps if "parallel" not in s and "signoff" not in s):
            return "read-only"
        return "mutating"

    async def run(self, *, resume: bool = False, checked_checkpoint: dict | None = None,
                  crash: dict | None = None) -> FlowResult:
        """Run (or resume) the flow, holding the ``flows.keep_awake`` sleep inhibitor
        (:mod:`garuda.runtime.keep_awake`) while it runs; see :meth:`_run`."""
        from garuda.runtime import keep_awake

        with keep_awake.hold():
            return await self._run(resume=resume, checked_checkpoint=checked_checkpoint,
                                   crash=crash)

    async def _run(self, *, resume: bool = False, checked_checkpoint: dict | None = None,
                   crash: dict | None = None) -> FlowResult:
        """Run (or resume) the flow.

        ``crash`` (:func:`garuda.flows.crash.prove`) continues a checked flow whose
        parent died hard mid-step: that attempt's whole process tree was proved
        gone, so it is settled here as a stopped ``flow.interrupted`` attempt (its
        receipt and evidence boundary) and the flow continues with the next one.
        """
        from garuda.interfaces.run_guard import WorkspaceLeaseGuard
        from garuda.runtime.process_supervision import CleanupUncertain
        from garuda.runtime.session_state import finished, interrupted

        if resume:
            # The live settings file is not read on a resume: the flow keeps the value
            # it started with (#1203).
            try:
                self.protections = protections.recorded(self.store.load_meta(self.flow_session))
            except Exception:  # noqa: BLE001 - unreadable meta is off (fail closed)
                self.protections = False
        else:
            self.protections = (protections.applies(
                launch_kind=self.launch_kind, background=self.background_admission is not None)
                and protections.enabled())
        self.owned_shapes = self._owned_shapes_admitted(resume=resume)
        self._resume_note_pending = bool(resume)
        checked_resume = resume and checked_checkpoint is not None and self.verification_cli_checks is not None
        crash_resume = (resume and crash is not None and checked_checkpoint is None
                        and self.verification_cli_checks is not None)
        # A dashboard-owned flow without checks resumes through its owned gateway:
        # read only until the lease is held, never quarantining or replaying.
        owned_resume = (resume and not checked_resume and not crash_resume
                        and self.operation_binding is not None)
        # Its crashed attempt, proved closed (crash.prove(owned=True)), settles first.
        owned_crash = owned_resume and crash is not None
        if crash is not None and (
                not (crash_resume or owned_crash) or crash.get("dry")
                or (crash.get("owned") is True) != (self.operation_binding is not None)):
            raise FlowStopped("flow.verification_reconciliation_required",
                              "crash continuation applies only to a checked flow's resume or a "
                              "dashboard flow's owned resume, on a full proof")
        if owned_resume and (not self.owned_flow or self.verification_request is not None):
            raise FlowStopped("flow.verification_reconciliation_required",
                              "a checked owned flow resumes only from its checkpoint")
        if retries_refused(verification=self.verification_request is not None,
                           owned_parent=(self.require_owned and not self.owned_flow
                                         and not self.owned_shapes),
                           quota_recovery=self.quota_recovery is not None,
                           owned_shapes=self.owned_shapes) and any(
                step.get("retries") for step in self.steps):
            # A run parent or queued run is one attempt, and quota recovery
            # continues from recorded stops; neither knows about an automatic
            # retry, so the combination is refused (#810). A checked flow is
            # refused too unless `approvals.owned_shapes` admitted it (#1207): then
            # its evidence covers every retried attempt (`_walked_past`). A
            # dashboard-owned flow without checks retries as `garuda flow run`
            # does: every attempt is its own proved-closed owned worker.
            raise FlowStopped(RETRIES_UNSUPPORTED, RETRIES_UNSUPPORTED_MESSAGE)
        if self.branching and (self.verification_request is not None
                               or self.operation_binding is not None
                               or self.quota_recovery is not None):
            # Checked evidence, owned resume and quota continuations assume steps
            # run in list order; the first version of branching refuses them (#1054).
            # `approvals.owned_shapes` admits a checked or dashboard flow (#1207 part
            # 3): every visit is an owned attempt and a routed failure stays in the
            # coverage (`_walked_past`). A check step's command runs outside any owned
            # worker (no closure, no evidence boundary), so it stays refused.
            from garuda.flows.branching import UNSUPPORTED_STOP, is_check, unsupported_message

            if not (self.owned_shapes and self.quota_recovery is None
                    and not any(is_check(step) for step in self.steps)):
                raise FlowStopped(UNSUPPORTED_STOP, unsupported_message(self.steps))
        # An orchestrate step (#1234) is refused here in every run that cannot hold it,
        # and while flows.orchestrate is off; a no-op without one.
        self._orchestrate_gate()
        if self.require_owned and any("delegate" in step for step in self.steps):
            self._owned_delegate_gate()
        gate = next((step for step in self.steps if "signoff" in step), None)
        if gate is not None:
            from garuda.config.garuda_yaml import signoff_steps_enabled
            from garuda.flows import signoff

            if self.operation_binding is not None:
                raise FlowStopped(signoff.UNSUPPORTED_STOP,
                                  "a dashboard-started flow cannot wait for a sign-off yet; run "
                                  f"`garuda flow run {self.name}` from a terminal",
                                  step=gate["id"])
            if not signoff_steps_enabled(self.resolved.config):
                raise FlowStopped(signoff.DISABLED_STOP,
                                  "signoff steps are off; set approvals.signoff_steps: true in "
                                  "your user garuda.yaml", step=gate["id"])
        await self._parallel_edits_gate()
        lease = WorkspaceLeaseGuard(self.workspace, self.flow_session, mode=self._lease_mode(),
                                    ttl_sec=self.lease_ttl,
                                    capacity_key=(self.background_admission.harness
                                                  if self.background_admission else None),
                                    queued_admission=self.background_admission)
        early_lease = False
        if resume and not checked_resume and not crash_resume and not owned_resume:
            from garuda.runtime.strict_store import StorageError

            try:
                prior = await _settled_sync(self.store.load_meta, self.flow_session)
            except StorageError as exc:
                raise FlowStopped("flow.verification_reconciliation_required",
                                  "protected flow metadata is unavailable") from exc
            if prior.get("publication_policy") is not None or self.verification_request is not None:
                raise FlowStopped("flow.verification_reconciliation_required",
                                  "owned flow verification requires recovery from its durable phase; "
                                  "steps and checks are never replayed automatically")
            self._infra_continuation = (_infra_continuation(self._infra_wait_on(), prior)
                                        or _edit_review_continuation(self.steps, prior))
            # No recovery decision before the flow is proved not live: a second
            # process resuming a flow that still runs would quarantine its running
            # attempt. Take the lease first; when it is held elsewhere, refuse if
            # the holder is this flow's own live process. A dead owner's leftover
            # lease keeps every other resume out, so recovery below is as before.
            try:
                lease.acquire()
                early_lease = True
            except Exception:
                await _settled_sync(refuse_live_flow, lease.leases, self.flow_session)
            try:
                await _settled_sync(recover, self.store, self.flow_session)
                prior_receipts = await _settled_sync(receipts, self.store, self.flow_session)
                held = [r["step"] for r in prior_receipts
                        if r.get("status") == "quarantined"]
                if held:
                    first = next(r for r in prior_receipts if r.get("status") == "quarantined")
                    attempt = first.get("attempt")
                    refusal = first.get("start_refusal")
                    if isinstance(refusal, dict):
                        # Its harness refused to start; the flow's process did not die.
                        raise FlowStopped(
                            "flow.quarantined",
                            f"{first['step']} (attempt {attempt}) refused to start "
                            f"({refusal.get('code')}: {refusal.get('message')}), and Garuda "
                            "could not prove its harness process is gone; it is never replayed. "
                            "Next: make sure nothing from it still runs, inspect the workspace "
                            f"(`git status`), then start a new flow: `garuda flow run {self.name}`",
                            step=first["step"])
                    failure = first.get("failure")
                    if isinstance(failure, dict):
                        # Its turn failed and its harness's close failed; the flow's
                        # process did not die.
                        raise FlowStopped(
                            "flow.quarantined",
                            f"{first['step']} (attempt {attempt}) failed "
                            f"({failure.get('message')}), and closing its harness failed "
                            f"({(first.get('cleanup') or {}).get('message')}), so Garuda could "
                            "not prove its process is gone; it is never replayed. Next: make "
                            "sure nothing from it still runs, inspect the workspace "
                            f"(`git status`), then start a new flow: `garuda flow run {self.name}`",
                            step=first["step"])
                    if isinstance(first.get("interruption"), dict):
                        # SIGTERM or Ctrl-C stopped it and its processes were not
                        # proved gone (#1218); its reason names why and what to do.
                        raise FlowStopped(
                            "flow.quarantined",
                            first.get("reason")
                            or f"{first['step']} (attempt {attempt}) was interrupted and Garuda "
                            "cannot prove every process it started has exited; it is never "
                            "replayed. Next: make sure nothing from it still runs, inspect the "
                            "workspace (`git status`), then start a new flow: "
                            f"`garuda flow run {self.name}`",
                            step=first["step"])
                    raise FlowStopped(
                        "flow.quarantined",
                        f"{', '.join(held)} (attempt {attempt}) was launched but the flow's "
                        "process stopped before it settled; it is never replayed. Uncertain: "
                        "this flow ran without --check, so Garuda cannot prove that step's "
                        "process tree is gone (its harness may still be running or editing the "
                        "workspace). Next: make sure nothing from it still runs, inspect the "
                        "workspace (`git status`), then start a new flow: "
                        f"`garuda flow run {self.name}`", step=held[0])
            except BaseException:
                if early_lease:
                    await lease.release()
                raise
        if not early_lease:
            lease.acquire()
        lease.start_heartbeat()
        result = FlowResult(self.flow_session)
        begun = resume and not checked_resume and not crash_resume and not owned_resume
        prior = None
        crash_intent = None
        confinement_stop = None
        # A fresh checked flow refused for an admitted source below an untrusted
        # folder (#1230) stops only after its evidence baseline, as for
        # confinement_stop, so it keeps a resume checkpoint: fixing the folder
        # (`chmod go-w`) and resuming re-checks every source before any step.
        source_stop = None
        # An unchecked in-process run carries a lineage token into every harness it
        # starts, so a cancellation can prove its attempt's processes gone (#1218).
        lineage_stack = contextlib.ExitStack()
        lineage = None
        try:
            from garuda.flows.launch import launch_step

            # Only Garuda's own launcher (not a test's stand-in patched over it)
            # starts harnesses under the token.
            if (not self.require_owned and self.quota_recovery is None
                    and self.launcher is launch_step
                    and getattr(launch_step, "__module__", None) == "garuda.flows.launch"):
                from garuda.runtime import lineage_scope

                lineage = lineage_stack.enter_context(lineage_scope.run_scope(self.flow_session))
            if self.require_owned:
                self._owned_snapshot = (lease.snapshot_ownership() if lease._mode == "mutating"
                                        else lease.snapshot_lifetime())
                if self.operation_binding is not None:
                    self._validate_operation_workspace()
                    self.operation_binding.update({
                        "session_id": self.flow_session,
                        "lease_epoch": self._owned_snapshot["lease"]["epoch"],
                    })
            if not resume:
                try:
                    await _settled_sync(self._begin)
                except asyncio.CancelledError:
                    # Raised only once _begin completed: the session exists and
                    # is recorded interrupted below, not left running (#1035).
                    begun = True
                    raise
                begun = True
                if self.on_admitted is not None:
                    await self.on_admitted(
                        self.flow_session, self.operation_binding["lease_epoch"])
                try:
                    await _settled_sync(self._check_confinement_images)
                except FlowStopped as exc:
                    if self.verification_cli_checks is None or exc.code != "workspace.readonly_unenforced":
                        raise
                    confinement_stop = exc
                # No step, slot, recovery admission or evidence baseline for a
                # flow whose review could never be independent (#753).
                await _settled_sync(self._check_review_independence)
                await _settled_sync(self._check_delegate_roles)
                await _settled_sync(self._check_orchestrate_roles)
            if checked_resume:
                prior, baseline_digest, candidate, coverage, existing = await _settled_sync(
                    self._resume_inputs, checked_checkpoint)
            elif crash_resume:
                prior, baseline_digest, coverage, existing, crash_intent = await _settled_sync(
                    self._crash_inputs, crash)
            elif owned_resume:
                prior, crash_intent = await _settled_sync(self._owned_resume_inputs, crash)
            if self.quota_recovery is not None:
                from garuda.flows.quota_recovery import RecoveryWaiting

                try:
                    await self.quota_recovery.admit(self)
                except RecoveryWaiting as exc:
                    raise FlowStopped("flow.quota_wait", str(exc)) from exc
                except (OSError, ValueError) as exc:
                    raise FlowStopped("flow.recovery_changed", str(exc)) from exc
            if not resume:
                await self._admit_harnesses()
            if resume and not checked_resume and not crash_resume and not owned_resume:
                from garuda.runtime.ownership import current_owner
                from garuda.runtime.session_state import started

                await self._publish(self.flow_session, {
                    "flow_state": "running", "status": "running", "flow_stop": None,
                    "state": started(current_owner().to_dict())})
            if self.authority_sources:
                from dataclasses import asdict

                from garuda.config_sources import (
                    UNTRUSTED_SOURCE_STOP,
                    SourceChanged,
                    untrusted_source_folder,
                    untrusted_source_message,
                    verify_sources,
                )
                from garuda.runtime.private_records import UntrustedAncestor

                admitted = [asdict(source) for source in self.authority_sources]
                try:
                    await lease.race(_settled_sync(verify_sources, admitted))
                except UntrustedAncestor as exc:
                    # A source below a folder other users can write to or own (#1230).
                    found = await _settled_sync(untrusted_source_folder, admitted)
                    source_stop = FlowStopped(UNTRUSTED_SOURCE_STOP,
                                              untrusted_source_message(found or exc))
                    source_stop.__cause__ = exc
                    if resume or self.verification_cli_checks is None:
                        raise source_stop from exc
                except SourceChanged as exc:
                    raise FlowStopped(
                        "flow.authority_changed",
                        "admitted starter sources changed before the first step") from exc
            self._validate_operation_workspace()
            if owned_crash:
                # The crashed attempt's receipt (stopped, flow.interrupted, its proof):
                # under the lease and the resume claim, before the binding.
                await self._settle_crashed(crash, crash_intent, lease)
            if owned_resume:
                # Admission of the resume operation: its binding publishes with the
                # running state, after every check above and before any step.
                from garuda.runtime.ownership import current_owner
                from garuda.runtime.session_state import started

                await self._publish(self.flow_session, {
                    "flow_state": "running", "status": "running", "flow_stop": None,
                    "flow_resume_operation": dict(self.operation_binding),
                    "state": started(current_owner().to_dict())})
                begun = True
                await self.on_admitted(self.flow_session, self.operation_binding["lease_epoch"])
            if self.verification_request is not None:
                from garuda.core.acceptance_work import AcceptanceWorkError, owned_call
                from garuda.workspace.flow_evidence import OwnedFlowEvidence

                check_sources = [source.document() for source in
                                 self.verification_request.sources]
                try:
                    await lease.race(owned_call("admitted-sources", {"sources": check_sources}))
                except AcceptanceWorkError as exc:
                    if str(exc) != "UntrustedAncestor":
                        raise FlowStopped("flow.check_authority_changed",
                                          "check sources changed before step admission") from exc
                    # A source below a folder other users can write to or own (#1230).
                    from garuda.config_sources import (
                        UNTRUSTED_SOURCE_STOP,
                        untrusted_source_folder,
                        untrusted_source_message,
                    )

                    if source_stop is None:
                        source_stop = FlowStopped(UNTRUSTED_SOURCE_STOP, untrusted_source_message(
                            await _settled_sync(untrusted_source_folder, check_sources)))
                        source_stop.__cause__ = exc
                    if resume or self.verification_cli_checks is None:
                        raise source_stop from exc
                self._evidence = OwnedFlowEvidence(
                    self.store.session_dir(self.flow_session), self.flow_session, self.workspace, lease,
                    baseline_digest=baseline_digest if checked_resume or crash_resume else None)
                if crash_resume:
                    try:
                        candidate = await self._evidence.version()
                        await self._evidence.resume(candidate, coverage)
                    except CleanupUncertain as exc:
                        await lease.stop_heartbeat()
                        raise FlowStopped("flow.cleanup_unproved",
                                          "the resume evidence worker did not settle") from exc
                    except AcceptanceWorkError as exc:
                        raise FlowStopped(
                            "flow.verification_reconciliation_required",
                            "the crashed flow's evidence does not cover exactly its settled "
                            "attempts (the parent may have died between an attempt's evidence and "
                            "its receipt); checks are never replayed past it: start a new flow"
                        ) from exc
                    self._evidence_count = len(coverage)
                    existing.append(await self._settle_crashed(crash, crash_intent, lease))
                    from garuda.runtime.ownership import current_owner
                    from garuda.runtime.session_state import started

                    await self._publish(self.flow_session, {
                        "flow_state": "running", "status": "running", "flow_stop": None,
                        "state": started(current_owner().to_dict()),
                        **({"flow_resume_operation": dict(self.operation_binding)}
                           if self.operation_binding is not None else {})})
                    begun = True
                    if self.operation_binding is not None:
                        await self.on_admitted(self.flow_session,
                                               self.operation_binding["lease_epoch"])
                elif checked_resume:
                    try:
                        await self._evidence.resume(candidate, coverage)
                    except CleanupUncertain as exc:
                        await lease.stop_heartbeat()
                        raise FlowStopped("flow.cleanup_unproved",
                                          "the resume evidence worker did not settle") from exc
                    except AcceptanceWorkError as exc:
                        raise FlowStopped("flow.verification_reconciliation_required",
                                          "the stopped flow workspace or baseline evidence changed") from exc
                    self._evidence_count = len(coverage)
                    from garuda.runtime.ownership import current_owner
                    from garuda.runtime.session_state import started

                    await self._publish(self.flow_session, {
                        "flow_state": "running", "status": "running", "flow_stop": None,
                        "flow_resume_checkpoint": None, "state": started(current_owner().to_dict()),
                        **({"flow_resume_operation": dict(self.operation_binding)}
                           if self.operation_binding is not None else {})})
                    begun = True
                    if self.operation_binding is not None:
                        await self.on_admitted(self.flow_session,
                                               self.operation_binding["lease_epoch"])
                else:
                    deferred = source_stop or confinement_stop
                    try:
                        baseline = await self._evidence.begin()
                    except AcceptanceWorkError as exc:
                        if deferred is None:
                            raise
                        self._evidence = None
                        raise deferred from exc
                    await self._publish(self.flow_session, {"flow_evidence_baseline": baseline})
                    if deferred is not None:
                        raise deferred
            if self.flow_follow is not None and not resume:
                # A `garuda flow follow` round (#1139): its link to the published flow.
                await self._publish(self.flow_session, {"flow_follow": dict(self.flow_follow)})
            if self.on_started is not None:
                try:
                    self.on_started(self.flow_session)
                except Exception:  # noqa: BLE001 - reporting is best-effort (e.g. a closed stderr)
                    logging.getLogger(__name__).debug(
                        "flow %s: on_started callback failed", self.flow_session, exc_info=False)
            if not checked_resume and not crash_resume:
                existing = receipts(self.store, self.flow_session)
            done = [r for r in existing if r.get("status") == "done"]
            completed_steps = {r["step"] for r in done}
            tried = {}
            for r in existing:
                tried[r["step"]] = max(tried.get(r["step"], 0), r.get("attempt", 0))
            if resume:
                # A read-only step's stray change must be gone before anything runs (#1217).
                stray_stop = await _settled_sync(stray_changes.refusal, existing, self.workspace,
                                                 self._stray_next_step())
                if stray_stop is not None:
                    raise stray_stop
            steps = self.steps
            prior_approvals = ((await _settled_sync(self.store.load_meta, self.flow_session))
                               .get("review_approvals") if resume else None)
            self._review_approvals = prior_approvals if isinstance(prior_approvals, dict) else {}
            continuation = (prior or {}).get("flow_continuation") or self._infra_continuation
            if resume:
                # A resume refuses before its next step too; reviewed steps it
                # will never run again (completed, not continued) are skipped.
                resumed = {(continuation or {}).get("build"),
                           ((self.quota_recovery.continuation or {}).get("build")
                            if self.quota_recovery is not None else None)}
                await _settled_sync(self._check_review_independence,
                                    completed_steps - resumed)
            for step in ([] if self.branching else steps):
                if step.get("review") and continuation and continuation.get("build") == step["id"]:
                    await self._review_loop(step, steps[-1], done, lease, tried, checkpoint=continuation)
                    completed_steps.add(steps[-1]["id"])
                    continue
                if step["id"] in completed_steps:
                    # A receipt says the step ran, not that its reviewer approved it.
                    if (step.get("review") and self.quota_recovery is not None
                            and self.quota_recovery.continuation
                            and self.quota_recovery.continuation.get("build") == step["id"]):
                        await self._review_loop(step, steps[-1], done, lease, tried)
                        completed_steps.add(steps[-1]["id"])
                        continue
                    if step.get("review") and not self._review_approved(step, steps[-1], done):
                        raise FlowStopped(
                            "flow.review_unresolved",
                            f"{step['id']} has no approved review; a resume never treats it "
                            "as reviewed, so start a new flow", step=steps[-1]["id"])
                    continue  # completed before a resume: never run again
                if "parallel" in step:
                    attempt = tried.get(step["id"], 0) + 1
                    self._resume_note_pending = False
                    done.append(await self._run_group(step, done, attempt=attempt, lease=lease))
                    continue
                if "signoff" in step:
                    # Re-read on every run and resume; it writes no receipt (#1053).
                    await self._signoff_gate(step, done, lease, tried)
                    continue
                if "orchestrate" in step and step.get("review"):
                    # An orchestrate step with review rounds (#1240).
                    await self._review_loop(step, steps[-1], done, lease, tried)
                    completed_steps.add(steps[-1]["id"])
                    continue
                if "orchestrate" in step:
                    # A lead splits the task across named agents (#1234, #1236).
                    from garuda.flows import orchestrate

                    attempt = tried.get(step["id"], 0) + 1
                    self._resume_note_pending = False
                    done.append(await orchestrate.run(self, step, done, lease, attempt=attempt))
                    continue
                if "delegate" in step and step.get("review"):
                    # An editing delegate step with review rounds (#1136).
                    await self._review_loop(step, steps[-1], done, lease, tried)
                    completed_steps.add(steps[-1]["id"])
                    continue
                if "delegate" in step:
                    from garuda.config.garuda_yaml import is_edit_delegate
                    from garuda.flows.delegate import run_delegate
                    from garuda.flows.delegate_edit import run_edit

                    attempt = tried.get(step["id"], 0) + 1
                    run_step = run_edit if is_edit_delegate(step) else run_delegate
                    self._resume_note_pending = False
                    done.append(await run_step(self, step, done, lease, attempt=attempt))
                    continue
                if step.get("review"):
                    await self._review_loop(step, steps[-1], done, lease, tried)
                    completed_steps.add(steps[-1]["id"])
                    continue
                receipt = await self._run_with_retries(step, done, lease, tried)
                done.append(receipt)
            if self.branching:
                await self._run_branching(done, tried, lease, resume=resume)
            if self.verification_request is not None:
                try:
                    entries, attempts = await _settled_sync(self._checked_history)
                    known = ({(row["step"], row["attempt"]): row for row in done}
                             | self._prior_attempts | self._walked_past)
                    if known != {(row["step"], row["attempt"]): row for row in attempts}:
                        raise FlowStopped("flow.evidence_incomplete", "step attempt coverage is incomplete")
                    coverage = self._evidence_coverage(entries, attempts)
                    reference, manifest = await self._evidence.finalize(coverage)
                    await self._publish(self.flow_session, {
                        "flow_evidence_manifest": reference,
                        "flow_delta_changed": manifest["changed"][:200],
                        "flow_delta_changed_total": len(manifest["changed"]),
                        "flow_delta_changed_complete": len(manifest["changed"]) <= 200,
                        "flow_final_changed": manifest["final_changed"][:200],
                        "flow_final_changed_total": len(manifest["final_changed"]),
                        "flow_final_changed_complete": len(manifest["final_changed"]) <= 200})
                except FlowStopped:
                    await lease.stop_heartbeat()
                    raise
                except Exception as exc:
                    await lease.stop_heartbeat()
                    raise FlowStopped("flow.evidence_unavailable",
                                      "complete parent evidence could not be finalized") from exc
                await self._finalize_verification(lease, reference, manifest)
                result.receipts = receipts(self.store, self.flow_session)
                return result
            await self._publish(self.flow_session, {
                "flow_state": "completed", "status": "completed",
                "state": finished(success=True)})
            await self._release_harnesses()
            if self.quota_recovery is not None:
                await self.quota_recovery.completed(self)
        except FlowStopped as stop:
            if not begun:
                if resume and self.operation_binding is not None:
                    await self._quarantine_unbound(stop, lease)
                raise
            checkpoint = None
            refusal = None
            if (self.verification_cli_checks is not None and self._evidence is not None
                    and not self._verification_quarantined
                    and (stop.code in RESUMABLE_CHECKED_STOPS or stop.settled_refusal)):
                try:
                    checkpoint = await self._stop_checkpoint(lease)
                except FlowStopped as exc:
                    refusal = exc
            failure = refusal or stop
            result.stopped = failure
            await self._publish(self.flow_session, {
                "flow_state": ("quarantined" if self._verification_quarantined
                               or failure.code in QUARANTINE_STOPS else "stopped"),
                "status": "failed", "state": finished(success=False),
                **({"flow_resume_checkpoint": checkpoint} if checkpoint is not None else {}),
                "flow_stop": {"code": failure.code, "step": failure.step, "message": str(failure),
                              **({"refused": True} if failure.settled_refusal else {}),
                              **({"cause": failure.cause} if failure.cause else {})}})
            if refusal is not None:
                raise refusal from refusal.__cause__
            if self.quota_recovery is not None:
                await self.quota_recovery.stopped(self, stop)
        except BaseException as exc:
            # Cancelled or crashed mid-flow: the step that was running has an
            # intent and no receipt, so a resume quarantines it.
            uncertain = isinstance(exc, CleanupUncertain) or self._verification_quarantined
            if uncertain:
                await lease.stop_heartbeat()
            if not begun:
                if resume and self.operation_binding is not None:
                    await self._quarantine_unbound(exc, lease)
                raise
            updates = {
                "flow_state": "quarantined" if uncertain else "interrupted",
                "status": "failed",
                "state": interrupted(cancelled=isinstance(exc, asyncio.CancelledError))}
            if isinstance(exc, CleanupUncertain) and isinstance(getattr(exc, "stop", None), dict):
                # The same quarantine, with its known cause (a supervisor backstop) recorded.
                updates["flow_stop"] = dict(exc.stop)
            if self._interrupted_acceptance_receipts is not None:
                updates["acceptance_receipts"] = self._interrupted_acceptance_receipts
            if isinstance(exc, asyncio.CancelledError) and not uncertain and lineage is not None:
                # SIGTERM or Ctrl-C in an unchecked run: settle the running attempt
                # as stopped when its processes are proved gone, else quarantined.
                # A failure or a second signal leaves the records above, which a
                # resume quarantines.
                try:
                    stop = await self._settle_interruption(lineage)
                except (Exception, asyncio.CancelledError) as settle_exc:
                    logging.getLogger(__name__).warning(
                        "flow %s: the interrupted attempt could not be settled (%s: %s); "
                        "a resume quarantines it", self.flow_session,
                        type(settle_exc).__name__, settle_exc)
                    stop = None
                if stop is not None:
                    updates["flow_state"] = ("stopped" if stop["code"] == INTERRUPTED_STOP
                                             else "quarantined")
                    updates["flow_stop"] = stop
            await self._publish(
                self.flow_session, updates,
                terminal=isinstance(exc, asyncio.CancelledError) and not uncertain)
            if self.quota_recovery is not None:
                await self.quota_recovery.interrupted(self, "flow interrupted; automatic replay refused")
            raise
        finally:
            lineage_stack.close()
            await lease.release()
        result.receipts = receipts(self.store, self.flow_session)
        return result

    async def _settle_interruption(self, lineage) -> dict | None:
        """Settle an unchecked run's interrupted attempts (#1218); the flow's stop, or None.

        Called after the cancellation ran every launcher's cleanup. Each attempt
        with an intent and no receipt gets one receipt: ``stopped`` with
        ``flow.interrupted`` when :func:`garuda.flows.interruption.prove` shows no
        process the run started still lives (``flow resume`` runs it again),
        else ``quarantined`` with why (never replayed). A delegate edit attempt
        that began applying its workers' changes is never proved
        (:func:`garuda.flows.interruption.attempt_proof`). A quarantined receipt
        gets no worktree checkpoint: a survivor may still be writing.
        """
        from garuda.flows import interruption, launches, long_step, orchestrate

        pending = await _settled_sync(unsettled_attempts, self.store, self.flow_session)
        if not pending:
            return None
        proof = await _settled_sync(interruption.prove, lineage, pending)
        entries = await _settled_sync(journal, self.store, self.flow_session)
        first = None
        for step_id, attempt in pending:
            intent = next((e for e in entries if e.get("event") == "intent"
                           and e.get("step") == step_id and e.get("attempt") == attempt), {})
            step = next((s for s in self.steps if s.get("id") == step_id), None) or {}
            launched = await _settled_sync(launches.read, self.dir, step_id, attempt)
            session_id = launched.get("session_id") if isinstance(launched, dict) else None
            here = await _settled_sync(interruption.attempt_proof, proof, self.dir, step_id,
                                       attempt)
            progress = self.dir / "progress" / f"{step_id}-{attempt}.jsonl"
            receipt = {
                "index": intent.get("index"), "step": step_id, "role": step.get("role"),
                "attempt": attempt, "session_id": session_id, "success": False,
                "inputs": [], "outputs": [], "recorded_at": _now(), "role_plan": None,
                "interruption": here,
                **({"progress": f"progress/{progress.name}"} if progress.is_file() else {}),
                **long_step.recovered_fields(progress),
                # An orchestrate step's rounds so far (#1237); nothing for other kinds.
                **orchestrate.recovered_fields(self.dir, step, attempt)}
            if here.get("proved") is True:
                code = INTERRUPTED_STOP
                message = (
                    f"step {step_id} (attempt {attempt}) was interrupted (SIGTERM or Ctrl-C); "
                    "Garuda proved every process it started has exited (no live process carries "
                    "this run's lineage token), so "
                    f"`garuda flow resume {self.flow_session}` runs it again as a new attempt")
                receipt.update(status="stopped",
                               stop=_stop_record(FlowStopped(code, message, step=step_id)))
            else:
                code = "flow.quarantined"
                survivors = here.get("survivors") or []
                stop_them = (f"; stop process(es) {', '.join(str(pid) for pid in survivors)}"
                             if survivors else "")
                message = (
                    f"step {step_id} (attempt {attempt}) was interrupted (SIGTERM or Ctrl-C) and "
                    "Garuda cannot prove every process it started has exited: "
                    f"{here.get('why')}. It is never replayed. Next: make sure nothing from it "
                    f"still runs{stop_them}, inspect the workspace (`git status`), then start a "
                    f"new flow: `garuda flow run {self.name}`")
                receipt.update(status="quarantined", reason=message)
            await self._record_step_receipt(receipt, checkpoint=code == INTERRUPTED_STOP)
            if code == INTERRUPTED_STOP and session_id:
                await _settled_sync(_settle_interrupted_step, self.store, session_id)
            if first is None:
                first = {"code": code, "step": step_id, "message": message}
        return first

    def _rerun_inputs(self):
        """Prove an interrupted check phase may be run again (#772), read only.

        Every step attempt must have settled, the original check request and
        flow definition must be unchanged, the published phase must be the
        durable one (or one a crashed rerun already archived), and it must be
        bound to the flow's committed evidence manifest.
        """
        from garuda.core.acceptance_request import is_digest
        from garuda.runtime.strict_store import CorruptRecord, StorageError

        try:
            prior = self.store.load_meta(self.flow_session)
            records = self._verification_records()
            if not self._same_resume_request(records.saved_request(prior)):
                raise CorruptRecord("the original check authority or flow definition changed")
            if unsettled_attempts(self.store, self.flow_session):
                raise CorruptRecord("a launched step attempt never settled")
            phase, reference = records.current_phase()
            published = prior.get("flow_verification_phase")
            manifest = prior.get("flow_evidence_manifest")
            baseline = (prior.get("flow_evidence_baseline") or {}).get("baseline_digest")
            if (published != reference and not records.superseded(published)) \
                    or not isinstance(manifest, dict) \
                    or phase["evidence_digest"] != manifest.get("manifest_digest") \
                    or not is_digest(baseline) or prior.get("flow_verification_commit") is not None \
                    or prior["workspace"] != self.workspace or prior["task"] != self.task:
                raise CorruptRecord("the interrupted check phase is not bound to this flow")
            entries, attempts = self._checked_history()
            self._prior_attempts = {(row["step"], row["attempt"]): row for row in attempts}
            self._evidence_coverage(entries, attempts)
            return phase, reference, manifest, baseline
        except (StorageError, OSError, ValueError, KeyError, TypeError) as exc:
            raise FlowStopped("flow.verification_reconciliation_required",
                              "the interrupted check phase or its flow evidence could not be "
                              "proved; checks are never replayed past it") from exc

    async def rerun_checks(self) -> FlowResult:
        """Run the check phase again, holding the ``flows.keep_awake`` sleep
        inhibitor (:mod:`garuda.runtime.keep_awake`); see :meth:`_rerun_checks`."""
        from garuda.runtime import keep_awake

        with keep_awake.hold():
            return await self._rerun_checks()

    async def _rerun_checks(self) -> FlowResult:
        """Run the check phase of a flow interrupted during it again (#772).

        Steps never run again. The workspace must still be the exact candidate
        the interrupted phase checked; a fresh phase then supersedes it under a
        newly acquired lease, and only its own terminal receipts decide the
        verdict. Nothing from the interrupted phase is published as a result.
        """
        from garuda.interfaces.run_guard import WorkspaceLeaseGuard
        from garuda.runtime.ownership import current_owner
        from garuda.runtime.process_supervision import CleanupUncertain
        from garuda.runtime.session_state import finished, interrupted, started
        from garuda.workspace.flow_evidence import OwnedFlowEvidence

        try:
            self.protections = protections.recorded(self.store.load_meta(self.flow_session))
        except Exception:  # noqa: BLE001 - unreadable meta is off (fail closed)
            self.protections = False
        phase, reference, manifest_reference, baseline = await _settled_sync(self._rerun_inputs)
        lease = WorkspaceLeaseGuard(self.workspace, self.flow_session, mode="mutating",
                                    ttl_sec=self.lease_ttl)
        lease.acquire()
        lease.start_heartbeat()
        result = FlowResult(self.flow_session)
        begun = False
        try:
            self._evidence = OwnedFlowEvidence(
                self.store.session_dir(self.flow_session), self.flow_session, self.workspace,
                lease, baseline_digest=baseline)
            try:
                manifest = await self._evidence.manifest(manifest_reference["manifest_digest"])
                candidate = await self._evidence.version()
            except CleanupUncertain as exc:
                await lease.stop_heartbeat()
                raise FlowStopped("flow.cleanup_unproved",
                                  "the rerun evidence worker did not settle") from exc
            except Exception as exc:
                raise FlowStopped("flow.verification_reconciliation_required",
                                  "the flow evidence manifest could not be read") from exc
            if candidate != phase["candidate"]:
                raise FlowStopped(
                    "flow.verification_reconciliation_required",
                    "the workspace changed after the interrupted check phase, so its checks "
                    "would not verify the reviewed candidate; start a new flow")
            await self._publish(self.flow_session, {
                "flow_state": "running", "status": "running", "flow_stop": None,
                "state": started(current_owner().to_dict())})
            begun = True
            await self._finalize_verification(lease, manifest_reference, manifest,
                                              supersedes=reference["digest"])
        except FlowStopped as stop:
            result.stopped = stop
            if begun:
                await self._publish(self.flow_session, {
                    "flow_state": "quarantined" if self._verification_quarantined
                    or stop.code == "flow.cleanup_unproved" else "interrupted",
                    "status": "failed", "state": finished(success=False),
                    "flow_stop": {"code": stop.code, "step": None, "message": str(stop)}})
            raise
        except BaseException as exc:
            uncertain = isinstance(exc, CleanupUncertain) or self._verification_quarantined
            if uncertain:
                await lease.stop_heartbeat()
            if begun:
                updates = {"flow_state": "quarantined" if uncertain else "interrupted",
                           "status": "failed",
                           "state": interrupted(cancelled=isinstance(exc, asyncio.CancelledError))}
                if self._interrupted_acceptance_receipts is not None:
                    updates["acceptance_receipts"] = self._interrupted_acceptance_receipts
                await self._publish(self.flow_session, updates,
                                    terminal=isinstance(exc, asyncio.CancelledError) and not uncertain)
            raise
        finally:
            await lease.release()
        result.receipts = receipts(self.store, self.flow_session)
        return result

    async def _run_group(self, step: dict, done: list[dict], *, attempt: int,
                         lease=None) -> dict:
        """A parallel review group on one immutable snapshot (C.8b).

        Every member reviews the same detached snapshot repository, never the
        workspace: native members run ``readonly`` and external ones must be
        ``readonly`` roles, which run only in proven Docker confinement
        (C.8a). Source and snapshot must both be unchanged afterwards. An owned
        flow admitted by ``approvals.owned_shapes`` (#1207) runs each member as an
        owned worker under ``lease`` instead (:mod:`garuda.flows.owned_group`).
        """
        self._resume_note_pending = False
        if self.require_owned:
            if self.owned_shapes:
                from garuda.flows.owned_group import run_owned_group

                return await run_owned_group(self, step, done, lease, attempt=attempt)
            # Members launch in-process, concurrently, outside the owned worker,
            # its closure proof and the approval broker (see .context/decisions.md).
            raise FlowStopped("flow.parallel_verification_unavailable",
                              PARALLEL_OWNED_REASON + f"; run `garuda flow run {self.name}` "
                              "from a terminal without --check, or set approvals.owned_shapes: "
                              "true in your user garuda.yaml and start the flow again",
                              step=step["id"])
        import asyncio

        from garuda.flows import infra_wait
        from garuda.workspace import snapshot_proto as snap
        from garuda.workspace.no_edits import NoEditsGuard

        members = step["parallel"]
        plans = {role: self._role_plan(role, step=step["id"]) for role in members}
        for role, plan in plans.items():
            _check_parallel_member(step, role, plan)
        inputs = await self._inputs(step, done)
        attached = await self._attachments(inputs, done)
        version = await self._version_for_flow()
        target = self.dir / "snapshots" / f"{step['id']}-{attempt}"
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            snapshot = await asyncio.to_thread(snap.detached_repository, self.workspace, target)
        except snap.SnapshotRefused as exc:
            raise FlowStopped("flow.snapshot_unavailable", str(exc), step=step["id"]) from exc
        # The same refusal contract as a standalone or sequential reviewer:
        # every external member's confinement is proven before any launches. A
        # member in the opt-in separated tier (#1137) has no image to prove; it
        # runs on the host against this snapshot instead.
        from garuda.workspace.confined_acp import preflight

        separated = {role for role, plan in plans.items()
                     if self._separated(plan, no_edits=True)}
        for role, plan in plans.items():
            if plan is not None and plan.kind == "acp":
                if role in separated:
                    continue
                try:
                    await asyncio.to_thread(preflight, target,
                                            Confinement.from_config(plan.harness))
                except ConfinementRefused as exc:
                    from garuda.workspace.confined_acp import separated_unsupported

                    why = exc.message
                    if (plan.harness or {}).get("readonly_without_docker"):
                        why = separated_unsupported(plan.harness, plan.runtime_id) or why
                    raise FlowStopped(exc.code, f"{role}: {why}", step=step["id"]) from exc
        _append(self.dir / JOURNAL, {"event": "intent", "index": step["index"],
                                     "step": step["id"], "attempt": attempt, "at": _now()})
        started = (_stamp(), time.monotonic())
        source_guard, snapshot_guard = NoEditsGuard(self.workspace), NoEditsGuard(target)
        sizes: list[dict] = []
        prompt = self._prompt(step, "reviewer", inputs, read_only=True, attached=attached,
                              sizes=sizes)

        limits = step_limits(self.flow, step, protections=self.protections)

        async def one(role):
            return role, await self.launcher(StepLaunch(
                flow_session=self.flow_session, step_id=f"{step['id']}:{role}", role=role,
                role_plan=plans[role], prompt=prompt, workspace=str(target), capability=None,
                attempt=attempt, no_edits=True, store=self.store, limits=limits,
                **({"separated": True} if role in separated else {})))

        results = await asyncio.gather(*(one(role) for role in members), return_exceptions=True)
        outcomes = []
        stop = None
        for role, item in zip(members, results, strict=True):
            if isinstance(item, BaseException):
                if isinstance(item, asyncio.CancelledError):
                    raise item
                if isinstance(item, ConfinementRefused) and stop is None:
                    stop = FlowStopped(item.code, f"{role}: {item.message}", step=step["id"])
                outcomes.append((role, StepResult("", False, f"{type(item).__name__}: {item}")))
            else:
                outcomes.append(item)
        receipt: dict[str, Any] = {
            "index": step["index"], "step": step["id"], "attempt": attempt,
            "snapshot": snapshot.commit, "inputs": [ref.to_dict() for ref, _ in inputs],
            "workspace_version_before": version, "recorded_at": _now(), "members": [],
            "outputs": [],
        }
        source, copy = source_guard.check(), snapshot_guard.check()
        receipt["source_check"], receipt["snapshot_check"] = source.record(), copy.record()
        if not (source.unchanged and copy.unchanged):
            stop = FlowStopped("flow.parallel_changed",
                               "a parallel reviewer changed the source or its snapshot",
                               step=step["id"])
        # One shared cause (#1051): when every failed member failed on an infrastructure
        # error, the group waits once instead of failing (see _infra_stop).
        infra = stop is None and self._infra_wait_on() and any(
            not outcome.success for _, outcome in outcomes)
        failed_members: list[str] = []
        shared = None
        for role, outcome in outcomes:
            member = {"role": role, "session_id": outcome.session_id,
                      "success": outcome.success, "outputs": [],
                      "role_plan": plans[role].record() if plans[role] is not None else None,
                      **({"readonly_tier": "separated"} if role in separated else {})}
            if infra and not outcome.success:
                cause = await _settled_sync(self._step_cause, outcome)
                infra = (outcome.liveness is None and outcome.refusal is None
                         and infra_wait.transient_cause(cause))
                failed_members.append(f"reviewer {role}: {(cause or {}).get('detail') or 'failed'}")
                shared = shared or cause
            if stop is None and not outcome.success:
                cause = await _settled_sync(self._step_cause, outcome)
                stop = _liveness_stop(f"reviewer {role}", outcome, limits, step["id"], cause,
                                      self._resume_hint()) \
                    or FlowStopped("flow.step_failed",
                                   _failed(f"reviewer {role}", outcome, cause, no_edits=True),
                                   step=step["id"], cause=cause)
            produced = {}
            if stop is None:
                try:
                    produced = art.extract(outcome.output)
                except art.ArtifactError as exc:
                    stop = FlowStopped(exc.code, f"reviewer {role}: {exc.message}",
                                       step=step["id"])
            for kind in step.get("outputs", []):
                if stop is not None:
                    break
                if kind not in produced:
                    stop = FlowStopped("flow.output_missing", f"reviewer {role} gave no {kind}",
                                       step=step["id"])
                    break
                try:
                    ref = art.store(self.dir, type=kind, content=produced[kind],
                                    step=f"{step['id']}-{role}", session_id=outcome.session_id,
                                    attempt=attempt, workspace_version=version)
                except art.ArtifactError as exc:
                    stop = FlowStopped(exc.code, f"reviewer {role}: {exc.message}",
                                       step=step["id"])
                    break
                member["outputs"].append(ref.to_dict())
            receipt["members"].append(member)
        if infra and stop is not None and stop.code == "flow.step_failed":
            # Every failed member failed on an infrastructure error: one wait, not N failures.
            stop = await _settled_sync(
                self._infra_stop, step["id"],
                f"group {step['id']} did not complete ({'; '.join(failed_members)})",
                shared) or stop
        if stop is None:
            # The members' ledgers, combined by Garuda, and the opt-in gate (#1174).
            stop = self._group_requirements(step, receipt, version, inputs)
        if stop is None:
            receipt["outputs"] = [o for m in receipt["members"] for o in m["outputs"]]
        receipt["workspace_version_after"] = await self._version_for_flow()
        if separated:
            # A separated member ran on the host against this snapshot: it is a
            # throwaway copy, removed now that both checks are recorded (#1137).
            receipt["readonly_tier"] = "separated"
            receipt["copy_removed"] = await asyncio.to_thread(_remove_copy, target)
        receipt["status"] = "done" if stop is None else "stopped"
        if stop is not None:
            receipt["stop"] = _stop_record(stop)
        receipt.update(_timing(started))
        # One prompt, sent to every member; each member's session is measured (#832).
        receipt["measure"] = measure.attempt(
            self.store, prompt=prompt, parts=sizes,
            session_ids=[outcome.session_id for _, outcome in outcomes],
            duration_ms=receipt.get("duration_ms"), outcomes=[o for _, o in outcomes])
        _write_once(self.dir / "receipts" / _receipt_name(step["id"], attempt), receipt)
        _append(self.dir / JOURNAL, {"event": "receipt", "step": step["id"],
                                     "attempt": attempt, "at": _now()})
        await self._touch()
        await self._checkpoint(step["id"], attempt, receipt["status"])
        if stop is not None:
            raise stop
        return receipt

    def _group_requirements(self, step: dict, receipt: dict, version: str | None,
                            inputs) -> FlowStopped | None:
        """The group's combined requirements table into ``receipt`` (#1174), and the
        result of its ``requirements_gate`` when one is on.

        Read from each member's stored (redacted) ``review`` or ``findings``
        artifact (:mod:`garuda.flows.requirements`). The rows are the ids of the
        ``plan`` the group reads, when it numbers its requirements; otherwise each
        member chose its own ids and the table says so. A group whose members wrote
        no ledger gets no table; without a gate its receipt is unchanged.
        """
        from garuda.flows import requirements as rq

        kinds = [kind for kind in rq.LEDGER_TYPES if kind in step.get("outputs", [])]
        if not kinds:
            return None
        plans = [(ref, content) for ref, content in inputs if ref.type == "plan"]
        plan = None
        if plans:
            ids: list[str] = []
            for _, content in plans:
                ids += [rid for rid in rq.plan_ids(content) if rid not in ids]
            plan = {"sources": [{"step": ref.producer_step, "digest": ref.digest}
                                for ref, _ in plans], "ids": ids}
        members = []
        for member in receipt["members"]:
            source, entries = None, None
            for kind in kinds:
                ref = next((o for o in member["outputs"] if o.get("type") == kind), None)
                if ref is None:
                    continue
                source = source or ref
                try:
                    text = art.load(self.dir, art.ArtifactRef.from_dict(ref),
                                    workspace_version=version)
                except art.ArtifactError:
                    continue  # the next step's input check says why
                found = rq.ledger(text, kind)
                if found is not None:
                    source, entries = ref, found
                    break
            members.append((member["role"], source, entries))
        table = rq.combine(members, plan)
        if table is not None:
            receipt["requirements"] = table
        if not step.get("requirements_gate"):
            return None
        result, reason = rq.gate(table, plan)
        receipt["requirements_gate"] = result
        if reason is not None:
            # The gate could not judge (no numbered plan, no ledger): said, never a stop.
            receipt["requirements_gate_reason"] = reason
        if result != "stopped":
            return None
        return FlowStopped(rq.GATE_STOP, rq.gate_message(step["id"], table, self.flow_session),
                           step=step["id"])

    def _requirement_facts(self, inputs, done: list[dict]) -> dict[str, prompting.Attached]:
        """The combined requirements table (#1174) of each parallel group whose
        ``review`` or ``findings`` the step reads, as a ``[garuda]`` fact, by ``ref.path``.

        The table must match its digest and name only artifacts its group's
        receipt recorded, or the step refuses (``flow.input_forged``).
        """
        from garuda.flows import requirements as rq

        out: dict[str, prompting.Attached] = {}
        for ref, _ in inputs:
            if ref.type not in rq.LEDGER_TYPES:
                continue
            group = next((r for r in done if isinstance(r.get("requirements"), dict)
                          and any(o.get("path") == ref.path and o.get("digest") == ref.digest
                                  for o in r.get("outputs") or [])), None)
            if group is None:
                continue
            table = group["requirements"]
            recorded = {o.get("digest") for o in group.get("outputs") or []}
            read = {i.get("digest") for i in group.get("inputs") or []}
            if not rq.verify(table) or any(
                    s.get("digest") not in recorded for s in table.get("sources") or []
                    if s.get("digest") is not None) or any(
                    s.get("digest") not in read
                    for s in (table.get("plan") or {}).get("sources") or []):
                raise FlowStopped("flow.input_forged",
                                  f"the requirements table of step {group['step']} does not "
                                  "match its digest or its reviewers' artifacts")
            out[ref.path] = prompting.Attached(requirements=rq.fact(group["step"], table))
        return out

    def _independence(self, step: dict, terminal: dict, done: list[dict], spec: dict,
                      reviewed_plan, reviewer_receipt: dict) -> dict:
        """Compare the selected or executed reviewer with recorded reviewed identities.

        Admission supplies the selected plan; approval supplies its actual receipt.
        Both retain the reviewed role's launched, consulted and configured identities.
        """
        from garuda.consult import view
        from garuda.flows import review as rv

        config = self.resolved.config
        reviewer = reviewer_receipt.get("role_plan") or {}
        mine = (reviewer.get("runtime_id"), reviewer.get("model_id"))
        attempts = [r for r in done if r.get("step") == step["id"]]
        if "delegate" in step or "orchestrate" in step:
            # An editing delegate step (#1136) or an orchestrate step (#1240): every session
            # of every attempt (lead turns, workers or agents) is what ran for the
            # reviewed step.
            # A reused lead turn lists all its sessions (its repair too).
            attempts = [{"attempt": a.get("attempt"), "role_plan": m.get("role_plan"),
                         "session_id": sid}
                        for a in attempts for m in a.get("members") or []
                        if isinstance(m, dict)
                        for sid in (m["session_ids"] if isinstance(m.get("session_ids"), list)
                                    and m["session_ids"] else [m.get("session_id")])]
        launched = set()
        consults: list[dict] = []
        for attempt in attempts:
            plan = attempt.get("role_plan") or {}
            if plan.get("runtime_id"):
                launched.add((plan.get("runtime_id"), plan.get("model_id")))
            if attempt.get("session_id"):
                consults.extend(view.entries(self.store, attempt["session_id"]))
        consulted = view.identities(consults)
        identity_error = (None if mine[0] else
                          "cannot prove review independence: reviewer launch identity is missing")
        try:
            configured = set()
            for role, plan in _reviewed_roles(step, reviewed_plan):
                configured |= rv.identities(config, role, plan)
        except rv.IdentityUnresolved as exc:
            configured, identity_error = set(), str(exc)
        shared = mine in configured or mine in launched or mine in consulted
        # Called unbound by stub runners too, so it needs only the store (#1049).
        reported = FlowRunner._reported_models(self.store, reviewer_receipt, attempts, spec)
        if reported["matched"] and reported["verify"]:
            shared = True

        def ident(pair):
            return {"runtime": pair[0], "model_id": pair[1]}

        def ordered(pairs):
            return [ident(p) for p in sorted(pairs, key=lambda p: (str(p[0]), str(p[1])))]

        return {"policy": "required" if spec.get("independent", True) else "waived",
                "decision": "not_independent" if shared else "unknown" if identity_error else "independent",
                **({"identity_error": identity_error} if identity_error else {}),
                "reviewer": {"role": terminal["role"], **ident(mine)},
                "reviewed": {"role": rv.reviewed_role(step), "configured": None if identity_error else ordered(configured),
                             "launched": ordered(launched), "consulted": ordered(consulted)},
                "consults": len(consults), "reported": reported}

    @staticmethod
    def _reported_models(store, reviewer_receipt: dict, attempts: list[dict], spec: dict) -> dict:
        """What the harnesses reported running, compared across the review (#1049).

        Facts are always recorded; only ``review.verify_reported_model`` lets a
        match change the decision. An unknown report never matches.
        """
        from garuda.flows import review as rv

        def side(receipt: dict) -> dict:
            plan = receipt.get("role_plan") or {}
            models = rv.reported_models(store, receipt.get("session_id"))
            configured = plan.get("model_id")
            return {"session_id": receipt.get("session_id"), "runtime": plan.get("runtime_id"),
                    "configured": configured, "reported": models or "unknown",
                    "model_mismatch": bool(configured) and any(
                        not rv.same_model(m, configured) for m in models)}

        reviewer = side(reviewer_receipt)
        reviewed = [{"attempt": a.get("attempt"), **side(a)} for a in attempts]
        matched = []
        for other in reviewed:
            if (reviewer["runtime"] is None or other["runtime"] != reviewer["runtime"]
                    or other["reported"] == "unknown" or reviewer["reported"] == "unknown"):
                continue
            for mine in reviewer["reported"]:
                theirs = next((m for m in other["reported"] if rv.same_model(mine, m)), None)
                if theirs is not None:
                    matched.append({"runtime": reviewer["runtime"], "reviewer_model": mine,
                                    "reviewed_model": theirs, "attempt": other["attempt"]})
                    break
        possible = reviewer["reported"] != "unknown" and any(
            r["reported"] != "unknown" for r in reviewed)
        return {"verify": spec.get("verify_reported_model", False) is True,
                "check": "done" if possible else "not_possible",
                "reviewer": reviewer, "reviewed": reviewed, "matched": matched}

    def _review_approved(self, step: dict, terminal: dict, done: list[dict]) -> bool:
        """A resume needs approval for this exact build attempt and candidate."""
        approval = self._review_approvals.get(step["id"])
        if not isinstance(approval, dict) or approval.get("policy") != step["review"]:
            return False
        build = next((r for r in reversed(done) if r.get("step") == step["id"]), None)
        if build is None:
            return False
        candidate = {"step": step["id"], "session_id": build.get("session_id"),
                     "attempt": build.get("attempt"),
                     "workspace_version": build.get("workspace_version_after"),
                     "workspace_version_before": build.get("workspace_version_before")}
        if approval.get("candidate") != candidate:
            return False
        reviewer = approval.get("reviewer")
        if not isinstance(reviewer, dict) or reviewer.get("step") != terminal["id"]:
            return False
        receipt = next((r for r in done if all(r.get(key) == reviewer.get(key)
                       for key in ("step", "attempt", "session_id"))), None)
        if receipt is None or receipt.get("workspace_version_after") != candidate["workspace_version"]:
            return False
        from garuda.core.acceptance_request import is_digest

        digest = approval.get("packet_digest")
        if not isinstance(digest, str) or not digest.startswith("sha256:") or not is_digest(digest[7:]):
            return False
        history = approval.get("history")
        return (approval.get("status") == "review_approved" and isinstance(history, list)
                and bool(history) and isinstance(history[-1], dict)
                and history[-1].get("approved") is True
                and history[-1].get("packet_digest") == approval.get("packet_digest"))

    async def _review_loop(self, step: dict, terminal: dict, done: list[dict], lease,
                           tried: dict, *, checkpoint=None) -> None:
        """Run ``step`` and its terminal reviewer until approval or the rounds run out."""
        from garuda.context.redact import redact_text
        from garuda.flows import memory
        from garuda.flows import review as rv

        spec = step["review"]
        rounds = spec.get("max_rounds", 1)
        reviewed_plan, reviewer_plan = self._review_plans(step, terminal)
        extra = ""
        if self.follow_feedback:
            # Coder only (#1139): the reviewer gets its packet, never this text.
            extra = prompting.FollowFeedback(self.follow_feedback)
        history = []
        if self.quota_recovery is not None:
            checkpoint = self.quota_recovery.continuation
        start = 0
        pending = step["id"]
        if checkpoint:
            if (checkpoint.get("version") != 1 or checkpoint.get("build") != step["id"]
                    or checkpoint.get("reviewer") != terminal["id"]
                    or type(checkpoint.get("round")) is not int
                    or not 0 <= checkpoint["round"] <= rounds
                    or checkpoint.get("pending") not in {step["id"], terminal["id"]}
                    or len(checkpoint.get("history", [])) != checkpoint["round"]):
                raise FlowStopped("flow.recovery_checkpoint_invalid", "invalid review continuation")
            start, pending = checkpoint["round"], checkpoint["pending"]
            history, extra = checkpoint["history"], prompting.extra_from(checkpoint)

        async def admit_reviewer(plan):
            independence = self._independence(
                step, terminal, done, spec, reviewed_plan,
                {"role_plan": plan.record() if plan is not None else None})
            if independence["policy"] == "required" and independence["decision"] != "independent":
                await self._publish(self.flow_session, {"review": {
                    "status": "review_not_independent", "rounds": len(history), "history": history,
                    "independence": independence}})
                why = independence.get("identity_error") or (
                    "the selected reviewer shares an identity with what actually ran or "
                    "was consulted for the reviewed step")
                raise FlowStopped("flow.review_not_independent", why, step=terminal["id"])

        # An orchestrate step (#1240) applies its work once per round, as an editing
        # delegate step does, so the same rules hold for it.
        edit = "delegate" in step or "orchestrate" in step
        if edit and pending == step["id"]:
            # An editing delegate step's round is never run twice (#1136): when this
            # round's attempt already has a done receipt (the flow stopped after it,
            # before the reviewer's checkpoint), the resume goes on to the reviewer.
            finished = sum(1 for r in done if r.get("step") == step["id"])
            if finished > len(history):
                pending = terminal["id"]
        # An editing delegate step always keeps its checkpoint: a resume must know
        # whether the next thing to run is its reviewer or a new review round.
        keep_checkpoint = (self.quota_recovery is not None
                           or self.verification_cli_checks is not None
                           or self.owned_flow or self._infra_wait_on() or edit)
        tier: dict = {}
        for pair in range(start, rounds + 1):
            for target in (step, terminal):
                if pair == start and pending == terminal["id"] and target is step:
                    continue
                if keep_checkpoint:
                    await self._publish(self.flow_session, {"flow_continuation": {
                        "version": 1, "build": step["id"], "reviewer": terminal["id"],
                        "round": pair, "pending": target["id"], "history": history,
                        **prompting.extra_record(extra)}})
                packet = None
                prompt_extra = extra
                if target is terminal:
                    packet = await self._review_packet(step, terminal, done, spec, reviewer_plan,
                                                       history=history)
                    prompt_extra = prompting.Packet(packet)
                elif history and isinstance(extra, prompting.Findings):
                    # Round 2+: what Garuda recorded of the earlier rounds (#816).
                    prompt_extra = await self._round_brief(step, done, history, extra, rounds)
                tried[target["id"]] = tried.get(target["id"], 0) + 1
                self._resume_note_pending = False  # a review round never gets the resume note
                if edit and target is step:
                    from garuda.flows import orchestrate
                    from garuda.flows.delegate_edit import run_edit

                    run_round = orchestrate.run if "orchestrate" in step else run_edit
                    # A new round only on the recorded changes-requested review of the
                    # previous round's exact candidate (``history[-1]``), never otherwise.
                    receipt = await run_round(
                        self, step, done, lease, attempt=tried[step["id"]],
                        prompt_extra=prompt_extra,
                        review_round={"round": pair + 1, "history": history,
                                      "max_rounds": rounds})
                else:
                    receipt = await self._run_step(
                        target, done, lease, attempt=tried[target["id"]],
                        prompt_extra=prompt_extra,
                        review_admission=admit_reviewer if target is terminal else None)
                done.append(receipt)
            ref = next(art.ArtifactRef.from_dict(o) for o in receipt["outputs"]
                       if o["type"] == "review")
            try:
                parsed = rv.gate(rv.parse(art.load(
                    self.dir, ref, workspace_version=await self._version_for_flow())),
                    spec.get("gate", rv.DEFAULT_GATE))
            except (rv.ReviewInvalid, art.ArtifactError) as exc:
                raise FlowStopped("flow.review_invalid", str(exc), step=terminal["id"]) from exc
            candidate = packet["candidate"]["workspace_version"]
            if candidate is not None and receipt.get("workspace_version_after") != candidate:
                # The reviewer saw a candidate that no longer exists: never an approval.
                raise FlowStopped("flow.review_stale_candidate",
                                  "the workspace changed while the review ran; the review does "
                                  "not describe the current candidate", step=terminal["id"])
            history.append({"round": pair + 1, "verdict": parsed.verdict,
                            "approved": parsed.approved, "findings": parsed.findings,
                            "packet_digest": packet["digest"],
                            "candidate": memory.candidate_record(packet),
                            **({"structured": parsed.structured}
                               if parsed.structured is not None else {}),
                            **({"requirements": [list(r) for r in parsed.requirements]}
                               if parsed.requirements else {}),
                            **({"gate": parsed.gated} if parsed.gated else {})})
            independence = self._independence(step, terminal, done, spec, reviewed_plan,
                                              receipt)
            if independence["policy"] == "required" and independence["decision"] != "independent":
                # an identity only visible after the fact (a fallback or consult that ran)
                await self._publish(self.flow_session, {"review": {
                    "status": "review_not_independent", "rounds": pair + 1, "history": history,
                    "independence": independence}})
                why = independence.get("identity_error") or _reported_match_reason(
                    independence) or (
                    "the reviewer shares an identity with what actually ran or "
                    "was consulted for the reviewed step")
                raise FlowStopped("flow.review_not_independent", why, step=terminal["id"])
            # A reviewer in the opt-in separated tier says so (#1137); never "confined".
            tier = ({"readonly_tier": "separated"}
                    if receipt.get("readonly_tier") == "separated" else {})
            if parsed.approved:
                review = {"status": "review_approved", "rounds": pair + 1, "history": history,
                          "independence": independence, **tier}
                self._review_approvals[step["id"]] = {
                    **review, "candidate": packet["candidate"], "packet_digest": packet["digest"],
                    "coverage": rv.packet_coverage(packet),
                    "policy": dict(spec), "reviewer": {
                        "step": terminal["id"], "session_id": receipt["session_id"],
                        "attempt": receipt["attempt"], **tier}}
                await self._publish(self.flow_session, {
                    "review": review, "review_approvals": dict(self._review_approvals)})
                if self.quota_recovery is not None:
                    self.quota_recovery.continuation = None
                if keep_checkpoint:
                    await self._publish(self.flow_session, {"flow_continuation": None})
                return
            # The review artifact was redacted when stored; redact again so no
            # other path can carry a reviewer's secret to the reviewed step (#812).
            findings = redact_text(parsed.findings_text())[0]
            extra = prompting.Findings(findings)
        await self._publish(self.flow_session, {"review": {
            "status": "review_changes_requested", "rounds": rounds + 1, "history": history,
            "independence": independence, **tier},
            # An editing delegate step's rounds are spent: no resume continues them.
            **({"flow_continuation": None} if edit else {})})
        raise FlowStopped("flow.review_changes_requested",
                          f"the reviewer still requests changes after {rounds + 1} rounds",
                          step=terminal["id"])

    async def _round_brief(self, step: dict, done: list[dict], history: list,
                           findings: prompting.Findings, max_rounds: int) -> prompting.Findings:
        """``findings`` with the round brief for ``step``'s next round (#816).

        Built only from the flow's records: the step's receipts, the review
        ``history`` (which a continuation checkpoint keeps) and the artifacts
        of the candidate the latest round reviewed, so a resume or a quota
        continuation gets the same brief.
        """
        from garuda.flows import memory

        def rows() -> list[dict]:
            try:
                found = [r for r in receipts(self.store, self.flow_session)
                         if r.get("step") == step["id"]]
            except (OSError, ValueError):
                found = []
            return found + [r for r in done if r.get("step") == step["id"]]

        rows = await _settled_sync(rows)
        facts = memory.facts(step=step["id"], round=len(history) + 1, max_rounds=max_rounds,
                             receipts=rows, history=history)
        attempt = facts.rounds[-1].candidate_attempt if facts.rounds else None
        source = None
        for row in rows:  # the reviewed candidate's receipt, else the latest with outputs
            if (row.get("attempt") == attempt if attempt is not None
                    else row.get("outputs") and (source is None
                                                 or row["attempt"] >= source["attempt"])):
                source = row
        notes = []
        for output in (source or {}).get("outputs", []):
            ref = art.ArtifactRef.from_dict(output)
            try:
                # Notes on earlier work: bound to the workspace it described.
                text = art.load(self.dir, ref, workspace_version=ref.workspace_version)
            except art.ArtifactError:
                continue
            notes.append(memory.Note(ref.type, ref.producer_step, ref.attempt, text))
        return prompting.Findings(findings.text,
                                  memory.coder_brief(facts, notes, findings.text))

    def _first_attempt(self, step_id: str, done: list[dict]) -> dict | None:
        """The reviewed step's first attempt in this flow that could have edited.

        Read from the flow's own receipts, so stopped attempts and those loaded
        on resume count (#814); an attempt refused before launch never ran and
        is skipped. None when an earlier attempt has no readable receipt or no
        session record: its edits could not be attributed.
        """
        try:
            rows = {r.get("attempt"): r for r in receipts(self.store, self.flow_session)
                    if r.get("step") == step_id}
        except (OSError, ValueError):
            return None
        rows.update({r.get("attempt"): r for r in done if r.get("step") == step_id})
        attempt = 1
        while attempt in rows:
            row = rows[attempt]
            if not (row.get("status") == "stopped" and row.get("session_id") is None
                    and "started_at" in row and row["started_at"] is None):
                return row if self._first_session(row) else None
            attempt += 1
        return None

    async def _patch_change(self, step_id: str, done: list[dict], receipt: dict) -> str:
        """The settled attempt's ``change`` (#1205): from the step's first attempt's baseline."""
        first = await _settled_sync(self._first_attempt, step_id, [*done, receipt])
        return await _settled_sync(patch_change.measure, self.store,
                                   self._first_session(first), self.workspace)

    @staticmethod
    def _first_session(receipt: dict | None) -> str | None:
        """The first harness session an attempt ran: its baseline is the attempt's start.

        A review packet compares the candidate with the baseline of the first
        session of the reviewed step's first attempt (#814). Today an attempt
        runs one session, its receipt's ``session_id``; an attempt that runs
        several sessions in turn would name its first one here.
        """
        if receipt is None:
            return None
        session = receipt.get("session_id")
        return session if isinstance(session, str) and session else None

    async def _review_packet(self, step: dict, terminal: dict, done: list[dict], spec: dict,
                             reviewer_plan, *, history=()) -> dict:
        """Freeze what the reviewer is shown, from the reviewed step's own records.

        Refuses when the workspace no longer is the candidate the reviewed step
        produced; unknown identities and manifests stay explicitly unknown. A
        candidate version that is unknown, or cannot tell workspaces apart,
        leaves the binding unenforced, which a review that must be independent
        refuses. From round 2 the packet carries the reviewer's own earlier
        findings from ``history`` (#816).
        """
        from garuda.flows import memory
        from garuda.flows import review as rv
        from garuda.flows.review_evidence import config_evidence
        from garuda.workspace.evidence import changed_since_baseline, review_diff_evidence

        reviewed = next((r for r in reversed(done) if r.get("step") == step["id"]), None)
        if reviewed is None:
            raise FlowStopped("flow.review_packet", "no reviewed step receipt to review",
                              step=terminal["id"])
        candidate = reviewed.get("workspace_version_after")
        current = await self._version_for_flow()
        if candidate is not None and current != candidate:
            raise FlowStopped("flow.review_stale_candidate",
                              "the workspace changed after the reviewed step; its candidate is "
                              "no longer what would be reviewed", step=terminal["id"])
        # The candidate is everything the reviewed step changed in this flow:
        # every attempt since the first one's baseline, not one round (#814).
        first = await _settled_sync(self._first_attempt, step["id"], done)
        base = self._first_session(first)
        if base is not None and first is reviewed:
            try:
                meta = self.store.load_meta(base)
            except (OSError, ValueError):
                meta = {}
            changed = meta.get("delta_changed")
            changed = changed if isinstance(changed, list) else None
            recorded_total = meta.get("delta_changed_total")
        else:
            changed = await _settled_sync(changed_since_baseline, self.store, base, self.workspace)
            recorded_total = None if changed is None else len(changed)
        changed_total = None if changed is None else rv.change_list_total(changed, recorded_total)
        changed_complete = rv.change_list_complete(changed, recorded_total)
        # Diff excerpts cover the listed files: bytecode caches are counted in the
        # packet's change list instead (rv.bytecode_cache), never excerpted.
        sources = rv.source_paths(changed)
        bytecode = 0 if changed is None else len(changed) - len(sources)
        packet = rv.build_packet(
            checks=rv.check_commands(self.verification_request),
            task=self.task, step=step, reviewer=terminal, spec=spec,
            candidate={"step": step["id"], "session_id": reviewed.get("session_id"),
                       "attempt": reviewed.get("attempt"), "workspace_version": candidate,
                       "workspace_version_before": reviewed.get("workspace_version_before")},
            changed=changed,
            changed_total=recorded_total,
            attempts={"first": None if first is None else {
                          "attempt": first.get("attempt"), "session_id": first.get("session_id")},
                      "latest": {"attempt": reviewed.get("attempt"),
                                 "session_id": reviewed.get("session_id")},
                      "baseline_session": base},
            earlier_reviews=memory.earlier_reviews(memory.facts(
                step=step["id"], round=len(history) + 1, max_rounds=spec.get("max_rounds", 1),
                receipts=(), history=history)),
            version_binds=candidate is not None and self._version_binds(),
            reviewer_plan=reviewer_plan.record() if reviewer_plan is not None else None,
            no_edits=self._no_edits(terminal, terminal["role"]),
            patch_change=(patch_change.classify(changed) if patch_change.declares_patch(step)
                          and self.protections else None),
            config=await _settled_sync(
                config_evidence, self.workspace, changed, changed_complete=changed_complete),
            diff=await _settled_sync(
                review_diff_evidence, self.store, base, self.workspace, sources,
                changed_total=None if changed_total is None else changed_total - bytecode,
                changed_complete=changed_complete))
        await self._publish(self.flow_session, {"review_packet": {
            "digest": packet["digest"], "candidate": packet["candidate"],
            "binding": packet["binding"], "changed_total": packet["changed"]["total"],
            "changed_complete": packet["changed"]["complete"]}})
        if not packet["binding"]["enforced"] and spec.get("independent", True):
            # Without a candidate version a review cannot be shown to describe
            # what it reviewed; an independent review must not rest on that.
            raise FlowStopped("flow.review_candidate_unknown",
                              "the reviewed step's workspace version is unknown, so the review "
                              "cannot be bound to its candidate", step=terminal["id"])
        return packet

    async def _signoff_gate(self, step: dict, done: list[dict], lease, tried: dict) -> None:
        """Wait for a person's answer on the producer's latest artifact (#1053).

        Only the answer for that artifact's digest is read, so an answer for an
        earlier version is stale. An approval returns; a rejection with a note
        reruns the producer with the note fenced, while rounds remain; any
        other rejection stops the flow. Without an answer the flow stops with
        the resumable wait, or with the expiry once the time limit passed.
        """
        from garuda.config.garuda_yaml import SIGNOFF_DEFAULT_ROUNDS, signoff_producer
        from garuda.flows import signoff

        spec = step["signoff"]
        producer = signoff_producer(self.steps, step)
        while True:
            refs = _input_refs(done, spec["artifact"], producer["id"], None)
            if not refs:
                raise FlowStopped("flow.input_missing",
                                  f"step {producer['id']} has no {spec['artifact']} to sign off on",
                                  step=step["id"])
            ref = refs[0]
            try:
                answer = await _settled_sync(signoff.decision, self.store, self.flow_session,
                                             step["id"], ref.digest)
                if answer is not None and answer.get("decision") == "approved":
                    return
                if answer is not None:
                    note = answer.get("note")
                    sent = await _settled_sync(signoff.returned, self.store, self.flow_session,
                                               step["id"], ref.digest)
                    used = await _settled_sync(signoff.rounds_used, self.store,
                                               self.flow_session, step["id"])
                    # A note is sent back once per rejected digest: the rerun it
                    # asked for either finished (and returned this same text
                    # again, so the rejection stands) or did not (so it runs).
                    answered = sent is not None and any(
                        r.get("step") == producer["id"]
                        and r.get("attempt", 0) >= sent.get("attempt", 0) for r in done)
                    if (not note or answered
                            or (sent is None
                                and used >= spec.get("max_rounds", SIGNOFF_DEFAULT_ROUNDS))):
                        reason = (" without a note" if not note
                                  else "; the rerun returned the same output" if answered
                                  else "; no rejection rounds remain")
                        raise FlowStopped(
                            signoff.REJECTED_STOP,
                            f"{answer.get('by')} rejected the {spec['artifact']} of step "
                            f"{producer['id']}{reason}. Start a new flow: "
                            f"`garuda flow run {self.name}`", step=step["id"])
                    attempt = tried.get(producer["id"], 0) + 1
                    if sent is None:
                        await _settled_sync(signoff.mark_returned, self.store,
                                            self.flow_session, step["id"], ref.digest, attempt)
                else:
                    record = await _settled_sync(signoff.request, self.store, self.flow_session,
                                                 step, ref)
                    if signoff.expired(record):
                        raise FlowStopped(
                            signoff.EXPIRED_STOP,
                            f"nobody signed off on the {spec['artifact']} of step "
                            f"{producer['id']} before {record['expires_at']}; it was not "
                            f"approved. Start a new flow: `garuda flow run {self.name}`",
                            step=step["id"])
                    raise FlowStopped(
                        signoff.WAIT_STOP,
                        f"waiting for a person to sign off on the {spec['artifact']} of step "
                        f"{producer['id']} (sha256 {ref.digest[:12]}); see and answer it with "
                        f"`garuda flow signoff {self.flow_session}`, then "
                        f"`garuda flow resume {self.flow_session}`", step=step["id"])
            except (OSError, ValueError, signoff.SignoffError) as exc:
                raise FlowStopped("flow.signoff_unreadable",
                                  f"the sign-off records could not be read: {exc}",
                                  step=step["id"]) from exc
            receipt = await self._run_step(producer, done, lease, attempt=attempt,
                                           prompt_extra=prompting.SignoffNote(note))
            tried[producer["id"]] = attempt
            done.append(receipt)

    async def _run_with_retries(self, step: dict, done: list[dict], lease, tried: dict,
                                *, extra: str = "") -> dict:
        """Run a plain step, again after a retryable stop, up to ``retries`` (#810).

        Attempts are numbered from the recorded receipts, and the budget is the
        step's total attempts: a resume after the retries ran out runs the step
        once more and never retries it again.
        """
        attempt = tried.get(step["id"], 0) + 1
        # Only the first attempt of a real ``flow resume`` is told the flow was resumed
        # (#1204): never a later retry, a review round or a branching revisit.
        resume_facts = self._resume_note_pending
        while True:
            try:
                return await self._run_step(step, done, lease, attempt=attempt, prompt_extra=extra,
                                            resume_facts=resume_facts)
            except FlowStopped as stop:
                # Only an attempt that launched and settled has a receipt; an
                # input error before launch is never retried.
                launched = (self.dir / "receipts" / _receipt_name(step["id"], attempt)).exists()
                if (stop.code not in RETRYABLE_STOPS or stop.settled_refusal or not launched
                        or attempt - await _settled_sync(self._infra_waits, step["id"])
                        > self._retries(step)):
                    raise
            # The stopped attempt this run walks past stays in the evidence
            # coverage (#1207); without its settled receipt coverage fails closed.
            walked = self._settled_receipts.get((step["id"], attempt))
            if walked is not None:
                self._walked_past[(step["id"], attempt)] = walked
            tried[step["id"]] = attempt
            attempt += 1
            extra = RETRY_NOTE
            resume_facts = False

    def _receipt_order(self) -> dict:
        """``(step, attempt)`` -> the position of its receipt in the journal."""
        order: dict = {}
        for entry in journal(self.store, self.flow_session):
            if entry.get("event") == "receipt":
                order.setdefault((entry.get("step"), entry.get("attempt")), len(order))
        return order

    async def _run_branching(self, done: list[dict], tried: dict, lease, *, resume: bool) -> None:
        """Run a flow that routes on step results (#1054), one visit at a time.

        The cursor, the hop counts and the path taken live in the flow record
        (``flow_branch``), published after every decision and before the next
        intent, so a resume continues where the flow stopped with the same hop
        counts. Every visit is a new attempt through :meth:`_run_step` (its own
        intent, receipt and attempt number); a reviewed step runs its whole
        review loop again, so its approval names the new candidate.

        Results are Garuda's own: ``done`` or a :data:`branching.ROUTABLE_STOPS`
        code from an attempt that launched and settled (never a refusal). A
        route taken past the step's ``max_hops`` stops the flow with
        ``flow.max_hops_reached``; any other stop without a route stops it as
        before.
        """
        from garuda.flows import branching as br

        steps = self.steps
        by_id = {step["id"]: step for step in steps}
        terminal = steps[-1]
        state = br.initial_state(steps)
        settled_rows: list[dict] = []
        if resume:
            meta = await _settled_sync(self.store.load_meta, self.flow_session)
            settled_rows = await _settled_sync(receipts, self.store, self.flow_session)
            # The order attempts settled in, not list order: inputs take the latest.
            order = await _settled_sync(self._receipt_order)
            done.sort(key=lambda r: order.get((r.get("step"), r.get("attempt")), len(order)))
            if settled_rows or meta.get("flow_branch") is not None:
                state = br.load_state(meta.get("flow_branch"), steps)
                if state is None:
                    raise FlowStopped(br.STATE_INVALID_STOP,
                                      "the flow's branch record is missing or does not match its "
                                      "definition; start a new flow")
        await self._publish(self.flow_session, {"flow_branch": state})

        async def publish():
            await self._publish(self.flow_session, {"flow_branch": state})

        while state["next"]["step"] is not None:
            step = by_id[state["next"]["step"]]
            sid = step["id"]
            wanted = state["next"]["attempt"]
            # Resume only: this visit's attempt may already have settled (the flow
            # stopped between its receipt and the decision). Never run it again.
            settled = next((r for r in reversed(settled_rows) if r.get("step") == sid
                            and type(r.get("attempt")) is int and r["attempt"] >= wanted
                            and (r.get("status") == "done" or not step.get("review"))), None)
            settled_rows = []
            result = failure = None
            attempt = None
            if settled is not None:
                code = (settled.get("stop") or {}).get("code")
                if step.get("review"):
                    if not self._review_approved(step, terminal, done):
                        raise FlowStopped(
                            "flow.review_unresolved",
                            f"{sid} has no approved review; a resume never treats it as "
                            "reviewed, so start a new flow", step=terminal["id"])
                    result, attempt = br.DONE, tried.get(sid, settled["attempt"])
                elif settled.get("status") == "done" and br.is_check(step):
                    # A check attempt's result is what Garuda measured, never its status.
                    result = (settled.get("check") or {}).get("result")
                    if result not in br.CHECK_RESULTS:
                        raise FlowStopped(br.STATE_INVALID_STOP,
                                          f"check step {sid} (attempt {settled['attempt']}) has "
                                          "no recorded result; start a new flow", step=sid)
                    attempt = settled["attempt"]
                elif settled.get("status") == "done":
                    result, attempt = br.DONE, settled["attempt"]
                elif (code in br.ROUTABLE_STOPS and code in (step.get("on_result") or {})
                      and not (settled.get("stop") or {}).get("refused")):
                    result, attempt = code, settled["attempt"]
            if result is None:
                if state["next"]["attempt"] != tried.get(sid, 0) + 1:
                    state["next"] = {"step": sid, "attempt": tried.get(sid, 0) + 1}
                    await publish()
                if step.get("review"):
                    await self._review_loop(step, terminal, done, lease, tried)
                    result, attempt = br.DONE, tried[sid]
                else:
                    attempt = tried.get(sid, 0) + 1
                    try:
                        if br.is_check(step):
                            receipt = await self._run_check_step(step, done, attempt=attempt)
                        elif "orchestrate" in step:
                            # On the main line only, so it runs to ``done`` once (#1240).
                            from garuda.flows import orchestrate

                            self._resume_note_pending = False
                            receipt = await orchestrate.run(self, step, done, lease,
                                                            attempt=attempt)
                        else:
                            receipt = await self._run_with_retries(
                                step, done, lease, tried, extra=br.route_note(state, sid))
                    except FlowStopped as stop:
                        launched = (self.dir / "receipts" / _receipt_name(sid, attempt)).exists()
                        if not (stop.code in br.ROUTABLE_STOPS and not stop.settled_refusal
                                and launched and stop.step == sid
                                and stop.code in (step.get("on_result") or {})):
                            if launched and stop.step == sid:
                                # The path keeps the attempt that stopped the flow; a
                                # resume runs the step again as the next attempt.
                                state["path"].append({"step": sid, "attempt": attempt,
                                                      "result": stop.code, "to": None,
                                                      "stop": stop.code})
                                state["next"] = {"step": sid, "attempt": attempt + 1}
                                try:
                                    await publish()
                                except Exception:  # noqa: BLE001 - the step's stop wins
                                    logging.getLogger(__name__).warning(
                                        "flow %s: could not record the branch path",
                                        self.flow_session)
                            raise
                        # The routed failure this run walks past stays in the evidence
                        # coverage (#1207 part 3), as a retried attempt does.
                        walked = self._settled_receipts.get((sid, attempt))
                        if walked is not None:
                            self._walked_past[(sid, attempt)] = walked
                        tried[sid] = attempt
                        result, failure = stop.code, stop
                    else:
                        done.append(receipt)
                        tried[sid] = attempt = receipt["attempt"]
                        result = (receipt["check"]["result"] if br.is_check(step) else br.DONE)
            target = (step.get("on_result") or {}).get(result)
            if target is None and result == br.CHECK_FAILED:
                # A failed check with no route stops the flow after its receipt (#1138);
                # a resume runs the check again as its next attempt.
                state["path"].append({"step": sid, "attempt": attempt, "result": result,
                                      "to": None, "stop": br.CHECK_FAILED_STOP})
                state["next"] = {"step": sid, "attempt": attempt + 1}
                await publish()
                raise FlowStopped(
                    br.CHECK_FAILED_STOP,
                    f"check step {sid} (attempt {attempt}) gave {result} and has no route for "
                    "it; `garuda flow resume` runs the check again", step=sid)
            if target is None:
                # Only a success result reaches here: an unrouted stop was raised above.
                after = br.main_successor(steps, step["index"])
                state["path"].append({"step": sid, "attempt": attempt, "result": result,
                                      "to": after})
                state["next"] = {"step": after,
                                 "attempt": tried.get(after, 0) + 1 if after else 1}
                await publish()
                continue
            hops = state["hops"].get(sid, 0)
            if "max_hops" in step and hops >= step["max_hops"]:
                # A failed attempt runs again on resume (the route stays exhausted); a
                # done one is decided again, so raising max_hops lets it continue.
                state["path"].append({"step": sid, "attempt": attempt, "result": result,
                                      "to": None, "stop": br.MAX_HOPS_STOP})
                state["next"] = {"step": sid,
                                 "attempt": attempt + (0 if br.is_success(result) else 1)}
                await publish()
                raise FlowStopped(
                    br.MAX_HOPS_STOP,
                    f"step {sid} (attempt {attempt}) gave {result}, which routes to {target}, "
                    f"but its max_hops of {step['max_hops']} is used up. "
                    + (("This stop is final in a checked or dashboard flow: raise max_hops "
                        "and start a new flow")
                       if self.require_owned else
                       "`garuda flow resume` "
                       + ("runs it once more" if not br.is_success(result)
                          else "continues once its max_hops is raised")),
                    step=sid, cause=failure.cause if failure is not None else None)
            state["hops"][sid] = hops + 1
            state["path"].append({"step": sid, "attempt": attempt, "result": result,
                                  "to": target, "hop": hops + 1})
            state["next"] = {"step": target, "attempt": tried.get(target, 0) + 1}
            await publish()

    async def _run_check_step(self, step: dict, done: list[dict], *, attempt: int) -> dict:
        """Run a check step's command (#1138): one intent, one receipt, no agent session.

        It runs under the flow's workspace lease, which the runner holds for the
        whole flow, while no agent session is open. An attempt that reached an exit
        status settles ``done`` with its measured result in ``receipt["check"]``
        (``check.passed`` or ``check.failed``) and, when declared, Garuda's own
        ``findings`` record. A timeout or a command that could not start settles
        ``stopped`` with ``flow.check_timeout`` or ``flow.check_unavailable``; a
        cancellation ends the process group and settles ``flow.interrupted``.
        None of them is a result a flow routes on. A check never writes a
        verification record.
        """
        from garuda.config.garuda_yaml import CHECK_STEP_DEFAULT_TIMEOUT_MIN
        from garuda.flows import check_step

        self._resume_note_pending = False
        self._validate_operation_workspace()
        spec = step["check"]
        timeout_min = spec.get("timeout_min", CHECK_STEP_DEFAULT_TIMEOUT_MIN)
        version_before = await self._version_for_flow()
        await _settled_sync(_append, self.dir / JOURNAL,
                            {"event": "intent", "index": step["index"],
                             "step": step["id"], "attempt": attempt, "at": _now()})
        started = (_stamp(), time.monotonic())
        receipt: dict[str, Any] = {
            "index": step["index"], "step": step["id"], "kind": "check", "attempt": attempt,
            "session_id": None, "inputs": [], "outputs": [],
            "workspace_version_before": version_before}
        try:
            outcome = await check_step.run(
                spec, self.workspace, timeout_s=timeout_min * check_step.SECONDS_PER_MINUTE)
        except asyncio.CancelledError:
            # The process group is already ended; settle the intent before propagating.
            stop = FlowStopped(INTERRUPTED_STOP,
                               f"check step {step['id']} was interrupted (SIGTERM or Ctrl-C); its "
                               "command's process group was ended. `garuda flow resume` runs it "
                               "again", step=step["id"])
            receipt.update({"status": "stopped", "success": False, "recorded_at": _now(),
                            "check": {"command": check_step.command_text(spec["run"]),
                                      "cwd": spec.get("cwd", "."), "timeout_min": timeout_min,
                                      "result": None},
                            "stop": _stop_record(stop), **_timing(started)})
            await self._record_step_receipt(receipt)
            raise
        version_after = await self._version_for_flow()
        changed = version_before != version_after
        receipt["workspace_version_after"] = version_after
        receipt["check"] = check_step.record(spec, outcome, timeout_min=timeout_min,
                                             changed=changed)
        stop: FlowStopped | None = None
        if outcome.timed_out:
            stop = FlowStopped(check_step.TIMEOUT_STOP,
                               f"check step {step['id']} (attempt {attempt}) ran past its "
                               f"timeout_min of {timeout_min}; its process group was ended. "
                               "`garuda flow resume` runs it again", step=step["id"])
        elif outcome.unavailable is not None:
            stop = FlowStopped(check_step.UNAVAILABLE_STOP,
                               f"check step {step['id']} (attempt {attempt}) could not run its "
                               f"command: {outcome.unavailable}. Fix the command or its cwd, "
                               "then `garuda flow resume` runs it again", step=step["id"])
        elif "findings" in step.get("outputs", []):
            text = check_step.findings_text(step["id"], attempt, spec, outcome, changed=changed)
            try:
                ref = await _settled_sync(
                    art.store, self.dir, type="findings", content=text, step=step["id"],
                    session_id="", attempt=attempt, workspace_version=version_after)
            except art.ArtifactError as exc:
                stop = FlowStopped(exc.code, str(exc), step=step["id"])
            else:
                receipt["outputs"].append(ref.to_dict())
        receipt["status"] = "done" if stop is None else "stopped"
        receipt["success"] = stop is None and outcome.exit_code == 0
        receipt["recorded_at"] = _now()
        if stop is not None:
            receipt["stop"] = _stop_record(stop)
            receipt["outputs"] = []
        receipt.update(_timing(started))
        await self._record_step_receipt(receipt)
        if stop is not None:
            raise stop
        return receipt

    def _infra_waits(self, step_id: str) -> int:
        """The step's attempts that stopped for an infrastructure wait (#1051): they
        never count against its ``retries``. Always 0 with the wait off."""

        if not self._infra_wait_on():
            return 0
        return sum(1 for r in receipts(self.store, self.flow_session)
                   if r.get("step") == step_id
                   and (r.get("stop") or {}).get("code") == INFRA_WAIT_STOP)

    async def _turn_spec(self, step: dict, plan, attempt: int, long, done: list[dict],
                         prompt_extra=None) -> dict | None:
        """An ACP flow step's turn spec: its one repair turn (#819) when it declares
        outputs, and its turn loop with ``long_run``; None runs it as before.
        With ``flows.protections`` every ACP flow step gets a spec carrying
        ``repeat_watch`` (#1206); a ``repeat_watch`` key on the step, else the flow,
        decides instead (:func:`protections.repeat_watch_on`). Parallel members and
        delegate sessions build their launches without this method and stay unwatched.

        A turn loop's spec also carries what its rotation brief needs beyond the
        attempt's progress file (:func:`garuda.flows.memory.rotation_brief`): the
        step's earlier attempts from its receipts and, in a review round 2+, the
        round the step prompt's round brief describes.
        """
        from garuda.flows import long_step, memory

        if self.launch_kind != "flow" or plan is None or plan.kind != "acp":
            return None
        cut = long is None and self.protections
        watch = protections.repeat_watch_on(self.flow, step, self.protections)
        if long is None and not step.get("outputs") and not cut and not watch:
            return None
        base, earlier, review = None, [], None
        if long is not None and attempt > 1:
            base = self._first_session(await _settled_sync(self._first_attempt, step["id"], done))

            def rows() -> list[dict]:
                try:
                    found = list(receipts(self.store, self.flow_session))
                except (OSError, ValueError):
                    found = []
                return found + list(done)

            earlier = memory.earlier_attempts(await _settled_sync(rows), step=step["id"],
                                              before=attempt)
        if long is not None and isinstance(prompt_extra, prompting.Findings) \
                and isinstance(prompt_extra.brief, memory.CoderBrief):
            review = memory.review_context(prompt_extra.brief.facts)
        return long_step.turn_spec(
            step=step["id"], attempt=attempt, outputs=list(step.get("outputs", [])), run=long,
            progress_path=str((self.dir / "progress" / f"{step['id']}-{attempt}.jsonl").resolve()),
            baseline_session=base, earlier=earlier, review=review, cut_off=cut,
            **({"repeat_watch": True} if watch else {}))

    def _status_path(self, step: dict, plan, attempt: int, limits) -> str | None:
        """An ACP flow step's status file (#856) when it asked for liveness limits or
        ``long_run`` (which always sets a deadline); None otherwise."""
        if self.launch_kind != "flow" or plan is None or plan.kind != "acp" or limits is None:
            return None
        from garuda.flows import live_status

        return str(live_status.path(self.dir, step["id"], attempt).resolve())

    async def _record_step_receipt(self, receipt: dict, *, checkpoint: bool = True) -> None:
        step, attempt = receipt["step"], receipt["attempt"]
        await _settled_sync(_write_once, self.dir / "receipts" / _receipt_name(step, attempt), receipt)
        # As the coverage check reads it back from disk (#1207).
        self._settled_receipts[(step, attempt)] = json.loads(json.dumps(receipt, sort_keys=True))
        await _settled_sync(_append, self.dir / JOURNAL,
                            {"event": "receipt", "step": step, "attempt": attempt, "at": _now()})
        await self._touch()
        if checkpoint:
            await self._checkpoint(step, attempt, receipt.get("status"))

    async def _checkpoint(self, step: str, attempt: int, status) -> None:
        """Checkpoint a worktree flow's workspace once an attempt's receipt is durable.

        Best effort: the receipt is the attempt's record, so a refused
        checkpoint is noted in the checkpoints file and the flow goes on.
        Shared-checkout flows have no checkpoints.
        """
        if self.execution_workspace is None:
            return
        from garuda.flows import checkpoints

        try:
            await _settled_sync(checkpoints.checkpoint, self.dir, self.workspace,
                                f"{step} attempt {attempt}: {status}", step=step, attempt=attempt)
        except Exception as exc:  # noqa: BLE001 - never fail a settled attempt on its checkpoint
            await _settled_sync(checkpoints.record_failure, self.dir, step, attempt, exc)

    async def _quarantine_start_refusal(self, step: dict, attempt: int, role: str, exc,
                                        started: tuple[str, float]) -> FlowStopped:
        """Quarantine an in-process attempt whose launch refused without proof its harness is gone.

        The refusal (``role.start_failed`` after a close that did not prove the
        harness's process group reaped, a confined harness whose container may
        outlive its client, or a launcher that did not say) came after the
        attempt's intent. Its receipt is ``quarantined``, as :func:`recover`
        would write it, but names the start failure; the flow stops with
        ``flow.cleanup_unproved`` and a resume never replays the attempt.
        """
        from garuda.flows.launch import start_refusal

        refusal = start_refusal(exc)
        close_error = getattr(exc, "close_error", None)
        await _settled_sync(_write_once, self.dir / "receipts" / _receipt_name(step["id"], attempt), {
            "index": step["index"], "step": step["id"], "role": role, "attempt": attempt,
            "status": "quarantined", "start_refusal": refusal,
            **({"cleanup": _cleanup_record(close_error)} if close_error else {}),
            "reason": f"the step's harness refused to start ({refusal['code']}) and Garuda "
                      "could not prove its process is gone; it is not replayed — inspect the "
                      "workspace before continuing",
            "recorded_at": _now(), **_timing(started),
        })
        return FlowStopped(
            "flow.cleanup_unproved",
            f"step {step['id']} (attempt {attempt}) refused to start ({refusal['code']}: "
            f"{refusal['message']}), and Garuda could not prove its harness process is gone; "
            "it is never replayed. Make sure nothing from it still runs, inspect the workspace "
            f"(`git status`), then start a new flow: `garuda flow run {self.name}`",
            step=step["id"])

    async def _quarantine_failed_turn(self, step: dict, attempt: int, role: str,
                                      exc: StepCleanupUnproved,
                                      started: tuple[str, float]) -> FlowStopped:
        """Quarantine an in-process attempt whose turn failed and whose close raised.

        Without the close's proof its harness may still run and edit, so the
        attempt is not a failed receipt a resume runs past: its receipt is
        ``quarantined`` and names the failure and the unproved cleanup, and the
        flow stops with ``flow.cleanup_unproved``.
        """
        failure = _cleanup_record(exc.failure)
        cleanup = _cleanup_record(exc.cleanup)
        await _settled_sync(_write_once, self.dir / "receipts" / _receipt_name(step["id"], attempt), {
            "index": step["index"], "step": step["id"], "role": role, "attempt": attempt,
            "status": "quarantined", "session_id": exc.session_id,
            "failure": failure, "cleanup": cleanup,
            "reason": "the step failed and closing its harness failed, so Garuda could not "
                      "prove its process is gone; it is not replayed — inspect the workspace "
                      "before continuing",
            "recorded_at": _now(), **_timing(started),
        })
        return FlowStopped(
            "flow.cleanup_unproved",
            f"step {step['id']} (attempt {attempt}) failed ({failure['message']}), and closing "
            f"its harness failed ({cleanup['message']}), so Garuda could not prove its process "
            "is gone; it is never replayed. Make sure nothing from it still runs, inspect the "
            f"workspace (`git status`), then start a new flow: `garuda flow run {self.name}`",
            step=step["id"])

    async def _settle_unstarted(self, step: dict, attempt: int, role: str, plan, exc,
                                record: dict) -> FlowStopped:
        """Settle an owned attempt the parent refused before its worker started.

        ``prepare_owned_step`` refused it after its intent (the workspace identity
        or an admitted source changed, a read-only role has no confinement
        image): nothing was started, so the attempt is a ``stopped`` receipt with
        the refusal's code and no session, closure or evidence boundary, and
        exactly one receipt follows its intent. The stop is a settled refusal: a
        checked flow keeps its resume checkpoint, and a resume repeats the
        workspace and authority checks before it launches a new attempt.
        """
        from garuda.flows.launch import start_refusal

        refusal = start_refusal(exc)
        stop = FlowStopped(refusal["code"], refusal["message"], step=step["id"])
        stop.settled_refusal = True
        await self._record_step_receipt({
            **record, "index": step["index"], "step": step["id"], "role": role,
            "attempt": attempt, "status": "stopped", "success": False, "session_id": None,
            "outputs": [], "recorded_at": _now(),
            "role_plan": plan.record() if plan is not None else None,
            "stop": _stop_record(stop, refused=True), **_timing(None),
        })
        return stop

    async def _run_step(self, step: dict, done: list[dict], lease, *, attempt: int = 1,
                        prompt_extra: str | prompting.Findings | prompting.Packet = "",
                        review_admission=None, resume_facts: bool = False) -> dict:
        """One attempt of a plain step. ``resume_facts``: this is the first attempt of a
        ``flow resume`` (only :meth:`_run_with_retries` passes it), so with the switch on it
        is told of its previous attempt (#1204)."""
        from garuda.runtime.owned_role import StepInterrupted
        from garuda.runtime.roles import RoleRefused
        from garuda.workspace.no_edits import NoEditsGuard

        self._resume_note_pending = False
        self._validate_operation_workspace()
        if self.quota_recovery is not None:
            try:
                await self.quota_recovery.validate(self)
            except (OSError, ValueError) as exc:
                raise FlowStopped("flow.recovery_changed", str(exc), step=step["id"]) from exc
        from garuda.flows import long_step, memory

        role = step["role"]
        no_edits = self._no_edits(step, role)
        limits = step_limits(self.flow, step, protections=self.protections)
        plan = self._role_plan(role, step=step["id"], no_edits=no_edits)
        long = long_step.long_run(self.flow, step) if self.launch_kind == "flow" else None
        if long is not None and (plan is None or plan.kind != "acp"):
            if "long_run" in step:
                raise FlowStopped(long_step.UNSUPPORTED_STOP,
                                  f"step {step['id']} sets long_run, but its role {role} is not "
                                  "an ACP harness; the turn loop runs ACP steps only",
                                  step=step["id"])
            long = None  # a flow's default applies to its ACP steps only
        if long is not None:
            limits = long_step.with_deadline(limits, long)
        # The terminal reviewer's packet carries the reviewed step's diff (#820).
        reviewer = isinstance(prompt_extra, prompting.Packet)
        inputs = await self._inputs(step, done)
        attached = await self._attachments(
            inputs, done,
            reviewed=prompt_extra.packet.get("candidate", {}).get("step") if reviewer else None)
        version_before = await self._version_for_flow()
        sizes: list[dict] = []
        quota_note = None
        if (self.quota_recovery is not None and self.quota_recovery.record is not None) \
                or self.quota_continued:
            quota_note = QUOTA_NOTE
        retry_note = None
        if long is not None and prompt_extra == RETRY_NOTE:
            # A long step's retry note is its first prompt's only (see below).
            retry_note, prompt_extra = RETRY_NOTE, ""
        facts_note = None
        if long is None and self.protections and attempt > 1 and isinstance(prompt_extra, str):
            if prompt_extra == RETRY_NOTE:
                # A retried plain step is told how its last attempt failed (#1204); an
                # automatic retry from the switch says so rather than "its retries".
                how = "retry" if "retries" in step else "protection_retry"
                facts = await _settled_sync(self._previous_facts, step, attempt, role, how)
                if facts:
                    prompt_extra = RETRY_NOTE + "\n\n" + facts
            elif resume_facts and prompt_extra == "" and not quota_note:
                facts_note = await _settled_sync(self._previous_facts, step, attempt, role,
                                                 "resume")
        prompt = self._prompt(step, role, inputs, extra=prompt_extra, attached=attached,
                              sizes=sizes)
        notes: list[str] = []
        if long is not None:
            # A long step's task prompt ends with the first-turn line; what follows it
            # is this attempt's first prompt only, never sent again when the turn
            # loop starts a fresh harness session (long_step.task_prompt, #866).
            notes.append(long_step.FIRST_TURN_LINE)
            # A new attempt starts from Garuda's records of the earlier ones: why
            # it restarted and how far they got. The brief says so for a quota
            # continuation or a retry, so it replaces that note (one, not two).
            review = None
            if isinstance(prompt_extra, prompting.Findings) \
                    and isinstance(prompt_extra.brief, memory.CoderBrief):
                review = memory.review_context(prompt_extra.brief.facts)
            brief = await _settled_sync(
                self._attempt_brief, step, attempt, review=review,
                how="quota" if quota_note else "retry" if retry_note else "resume")
            if brief:
                quota_note = retry_note = None
            notes += [note for note in (quota_note, retry_note, brief) if note]
        elif quota_note:
            notes.append(quota_note)
        elif facts_note:
            notes.append(facts_note)
        for note in notes:
            prompt += "\n\n" + note
            sizes.append({"part": "note", "chars": len(note) + 2})
        guard = await _settled_sync(NoEditsGuard, self.workspace) if no_edits else None
        capability = lease.delegate(f"{self.flow_session}:{step['id']}:{attempt}")
        started: tuple[str, float] | None = None
        interrupted: StepInterrupted | None = None
        #: The separated tier's throwaway copy, its guard, and what became of it (#1137).
        copy = copy_guard = None
        copy_record: dict | None = None
        copy_removed: bool | None = None
        try:
            if role in self.prepared_fallbacks:
                from garuda.agents.fallback_probe import select_owned

                async def publish(record):
                    self._fallback_probes[f"{step['id']}:{attempt}"] = record
                    await self._publish(self.flow_session, {"fallback_probes": dict(self._fallback_probes)})

                plan = await select_owned(self.prepared_fallbacks[role], self.runtime_catalog,
                                          self.workspace, lease, no_edits=no_edits, publish=publish)
                self.prepared_roles[role] = plan
            self._check_confinement_image(step, plan, no_edits=no_edits)
            if self._separated(plan, no_edits=no_edits):
                # The opt-in separated tier (#1137): the step runs against a throwaway
                # copy of the workspace snapshot, never in the workspace, which is
                # compared afterwards whatever the step's write policy.
                copy, copy_guard = await self._separated_copy(step, attempt)
                if guard is None:
                    guard = await _settled_sync(NoEditsGuard, self.workspace)
            if review_admission is not None:
                await review_admission(plan)
            if self.quota_recovery is not None:
                from garuda.flows.quota_recovery import RecoveryWaiting

                try:
                    await self.quota_recovery.before_launch(self, plan)
                except RecoveryWaiting as exc:
                    raise FlowStopped("flow.quota_wait", str(exc), step=step["id"]) from exc
                except (OSError, ValueError) as exc:
                    raise FlowStopped("flow.recovery_changed", str(exc), step=step["id"]) from exc
            await _settled_sync(_append, self.dir / JOURNAL,
                                {"event": "intent", "index": step["index"],
                                 "step": step["id"], "attempt": attempt, "at": _now()})
            started = (_stamp(), time.monotonic())
            outcome = await self.launcher(StepLaunch(
                flow_session=self.flow_session, step_id=step["id"], role=role, role_plan=plan,
                prompt=prompt, workspace=self.workspace if copy is None else str(copy),
                capability=capability if copy is None else None,
                attempt=attempt, no_edits=no_edits, store=self.store,
                require_owned=self.require_owned, runtime_catalog=self.runtime_catalog,
                approval_handler=self.approval_handler,
                workspace_identity=(self.execution_workspace or self.operation_binding or {}).get(
                    "identity" if self.execution_workspace else "workspace_identity"),
                authority_workspace=(self.execution_workspace or {}).get("source"),
                worktree_plan=self.worktree_plan, authority_sources=self.configuration_sources,
                external_approvals=self.background_admission is not None,
                quota_recovery=self.quota_recovery is not None,
                codex_executable=(self.quota_recovery.admission.get("codex_executable")
                                  if self.quota_recovery and plan and plan.runtime_id == "codex"
                                  else None),
                quota_guard=((lambda: self.quota_recovery.before_launch(self, plan))
                             if self.quota_recovery and plan and plan.runtime_id == "codex"
                             else None),
                limits=limits,
                turns=await self._turn_spec(step, plan, attempt, long, done, prompt_extra),
                status_path=self._status_path(step, plan, attempt, limits),
                **({"separated": True} if copy is not None else {})))
        except ConfinementRefused as exc:
            stop = FlowStopped(exc.code, exc.message, step=step["id"])
            # This refusal precedes agent start. Settle the intent so recovery
            # can distinguish it from an interrupted launch.
            await self._record_step_receipt({
                "index": step["index"], "step": step["id"], "role": role, "attempt": attempt,
                "status": "stopped", "success": False, "session_id": None,
                "inputs": [ref.to_dict() for ref, _ in inputs], "outputs": [],
                "workspace_version_before": version_before, "recorded_at": _now(),
                "role_plan": plan.record() if plan is not None else None,
                "stop": {"code": stop.code, "message": str(stop)},
                **_timing(started),
                "measure": measure.attempt(self.store, prompt=prompt, parts=sizes,
                                           session_ids=[], duration_ms=None),
            })
            raise stop from exc
        except RoleRefused as exc:
            if started is None:
                raise FlowStopped(exc.code, str(exc), step=step["id"]) from exc
            if self.require_owned and exc.harness_closed is True and isinstance(exc.result, StepResult):
                # The parent refused the attempt after its worker tree was proved
                # closed (flow.authority_changed): settled below like a worker's
                # own refusal, with its closure and evidence boundary.
                outcome = exc.result
            elif self.require_owned and exc.harness_closed is True:
                # Refused before its worker started (prepare_owned_step): one
                # stopped receipt with the refusal's code, no closure, no evidence.
                stop = await self._settle_unstarted(step, attempt, role, plan, exc, {
                    "inputs": [ref.to_dict() for ref, _ in inputs],
                    "workspace_version_before": version_before,
                    "measure": measure.attempt(self.store, prompt=prompt, parts=sizes,
                                               session_ids=[], duration_ms=None)})
                raise stop from exc
            else:
                # The launch refused after its intent, and nothing proved its harness
                # gone (a proved start refusal comes back as a failed result): it is
                # quarantined now, naming the start failure, and never replayed.
                if self.require_owned:
                    await lease.stop_heartbeat()
                stop = await self._quarantine_start_refusal(step, attempt, role, exc, started)
                raise stop from exc
        except StepCleanupUnproved as exc:
            if self.require_owned:
                await lease.stop_heartbeat()
            stop = await self._quarantine_failed_turn(step, attempt, role, exc, started)
            raise stop from exc
        except StepInterrupted as exc:
            # The owned worker tree and its confinement closed under a signal
            # (#760). A checked flow with its evidence, or a dashboard-owned flow
            # without checks, settles that attempt as a resumable stop; any other
            # caller keeps the cancellation.
            if not (self.require_owned and (
                    (self.verification_cli_checks is not None and self._evidence is not None)
                    or (self.owned_flow and self.verification_request is None))):
                await self._settle_closed_interruption(exc.result, step, attempt, plan)
                raise
            interrupted = exc
            outcome = exc.result
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()  # settled here; nothing else is cancelled
        finally:
            lease.revoke(capability)
            if copy is not None:
                # The launch is over (finished, failed or refused): the copy's state
                # is final. Record whether the step changed it, then delete it.
                try:
                    copy_record = copy_guard.check().record()
                except Exception as exc:  # never read as unchanged
                    copy_record = {"result": "changed", "error": type(exc).__name__}
                copy_removed = _remove_copy(copy)
        closure = None
        if self.quota_recovery is not None:
            closure = outcome.closure
        boundary = None
        if self.require_owned:
            from garuda.runtime.process_supervision import CleanupUncertain

            try:
                closure = self._closed_step(outcome, step, attempt, plan.record() if plan else None,
                                            interrupted=interrupted is not None)
            except FlowStopped:
                await lease.stop_heartbeat()
                raise
            if self._evidence is not None:
                try:
                    boundary = await self._evidence.boundary(self._evidence_count, step["id"], attempt)
                    self._evidence_count += 1
                except CleanupUncertain:
                    await lease.stop_heartbeat()
                    raise
                except Exception as exc:
                    # The cleanup is proved, but evidence publication is not. No
                    # later candidate may be verified from this attempt.
                    await lease.stop_heartbeat()
                    raise FlowStopped("flow.evidence_unavailable",
                                      "complete attempt evidence could not be published",
                                      step=step["id"]) from exc
        try:
            await self._publish(outcome.session_id, {"flow_step": {
                "flow_session": self.flow_session, "step": step["id"], "attempt": attempt}})
        except Exception:
            pass  # a launcher without a session record (tests) has nothing to mark
        if interrupted is not None:
            await _settled_sync(_settle_interrupted_step, self.store, outcome.session_id)
        receipt: dict[str, Any] = {
            "index": step["index"], "step": step["id"], "role": role, "attempt": attempt,
            "session_id": outcome.session_id, "success": outcome.success,
            "inputs": [ref.to_dict() for ref, _ in inputs],
            "workspace_version_before": version_before, "recorded_at": _now(), "outputs": [],
            "role_plan": plan.record() if plan is not None else None,
            **({"limits": limits.record()} if limits is not None else {}),
            **({"closure": closure} if closure is not None else {}),
            **({"evidence_boundary": boundary} if boundary is not None else {}),
        }
        cleanup = await _settled_sync(_tree_cleanup_record, self.store, outcome.session_id)
        if cleanup is not None:
            receipt["tree_cleanup"] = cleanup
        stop: FlowStopped | None = None
        if interrupted is not None:
            if self.operation_binding is None:
                again = "`garuda flow resume` runs it again under the original checks"
            else:
                again = (f"{self._resume_hint()} runs it again"
                         + (" under the original checks"
                            if self.verification_request is not None else ""))
            stop = FlowStopped(INTERRUPTED_STOP,
                               f"step {step['id']} was interrupted (SIGTERM or Ctrl-C) after its "
                               f"worker and every descendant were proved closed; {again}",
                               step=step["id"])
        if copy is not None:
            receipt["readonly_tier"] = "separated"
            receipt["copy_check"] = copy_record
            receipt["copy_removed"] = copy_removed
        if guard is not None:
            check = await _settled_sync(guard.check)
            receipt["no_edits"] = check.record()
            if not check.unchanged:
                stop = FlowStopped("flow.no_edits_changed",
                                   stray_changes.stop_message(check, self.workspace,
                                                              self._stray_next_step()),
                                   step=step["id"])
        if stop is None and copy is not None and (copy_record or {}).get("result") != "unchanged":
            # A separated step that changed its own copy fails closed like a parallel
            # member that changed its snapshot: its output is withheld (#1137).
            stop = FlowStopped("flow.no_edits_changed",
                               "the separated step changed its throwaway copy of the workspace "
                               "(the workspace itself is unchanged); its output is withheld",
                               step=step["id"])
        version_after = await self._version_for_flow()
        receipt["workspace_version_after"] = version_after
        receipt.update(long_step.receipt_fields(outcome.turns))
        if interrupted is not None and "turns" not in receipt:
            # An interrupted loop never reported its counts: the last known ones,
            # marked as recovered from the attempt's progress records.
            progress = self.dir / "progress" / f"{step['id']}-{attempt}.jsonl"
            recovered = long_step.recovered_fields(progress)
            if recovered:
                receipt.setdefault("progress", f"progress/{progress.name}")
                receipt.update(recovered)
        loop_stop = (outcome.turns or {}).get("stop")
        if stop is None and isinstance(loop_stop, dict) and loop_stop.get("code") in long_step.RECORDED_STOPS:
            # The step's own turn loop paused it (no progress, max_hours, max_turns)
            # or stopped it on a refusal: resumable, never retried. A cut-off stop
            # (flow.step_cut_off, #1205) is resumable and retried by ``retries``.
            cause = await _settled_sync(self._step_cause, outcome) if not outcome.success else None
            stop = FlowStopped(loop_stop["code"], str(loop_stop.get("message") or ""),
                               step=step["id"], cause=cause)
        if stop is None and outcome.refusal is not None:
            # The owned worker refused the role (logged-out harness, model not
            # offered, ...), or an in-process harness refused to start and was
            # proved gone: the attempt closed and is bounded like any failed
            # step, so it stops with the role's own code (#738).
            stop = FlowStopped(outcome.refusal["code"], outcome.refusal["message"], step=step["id"])
            stop.settled_refusal = True
        if stop is None and not outcome.success:
            # The step session's own cause is kept for checked (owned worker) and
            # unchecked launches alike; the stop code is unchanged (#749).
            cause = await _settled_sync(self._step_cause, outcome)
            paused = outcome.quota_wait or self._limit_pause(plan, cause)
            failed = _failed(f"step {step['id']}", outcome, cause,
                             no_edits=self._read_only(step, role))
            stop = (None if paused
                    else _liveness_stop(f"step {step['id']}", outcome, limits, step["id"], cause,
                                        self._resume_hint())
                    or await _settled_sync(self._infra_stop, step["id"], failed, cause)) \
                or FlowStopped("flow.quota_wait" if paused else "flow.step_failed", failed,
                               step=step["id"], cause=cause)
        if stop is None:
            try:
                produced = art.extract(outcome.output)
            except art.ArtifactError as exc:
                stop = FlowStopped(exc.code, exc.message, step=step["id"])
        if stop is None:
            for kind in step.get("outputs", []):
                if kind not in produced:
                    stop = FlowStopped("flow.output_missing",
                                       f"step {step['id']} gave no {kind} block", step=step["id"])
                    break
                try:
                    ref = art.store(self.dir, type=kind, content=produced[kind], step=step["id"],
                                    session_id=outcome.session_id, attempt=attempt,
                                    workspace_version=version_after)
                except art.ArtifactError as exc:
                    stop = FlowStopped(exc.code, str(exc), step=step["id"])
                    break
                receipt["outputs"].append(ref.to_dict())
        if stop is None and await self._refused_turn(outcome, plan):
            # A refused reply is never the step's work, even with its blocks (#1216).
            stop = FlowStopped(REFUSED_STOP,
                               f"step {step['id']}: the model refused the task; a refusal is "
                               f"never continued. {self._resume_hint()} runs the step again",
                               step=step["id"])
            receipt["outputs"] = []
        receipt["status"] = "done" if stop is None else "stopped"
        if stop is not None:
            receipt["stop"] = _stop_record(stop, **({"refused": True} if stop.settled_refusal else {}))
            receipt["outputs"] = [] if receipt.get("no_edits", {}).get("result") == "changed" \
                else receipt["outputs"]
        if stop is None and patch_change.declares_patch(step) and self.protections:
            # Garuda's measure (#1205); any failure is ``unknown``, never a lost receipt.
            try:
                receipt["change"] = await self._patch_change(step["id"], done, receipt)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - an unmeasurable change is unknown
                receipt["change"] = patch_change.UNKNOWN
        receipt.update(_timing(started))
        # What the attempt cost and how much context it used (#832); additive.
        receipt["measure"] = await _settled_sync(
            measure.attempt, self.store, prompt=prompt, parts=sizes,
            session_ids=[outcome.session_id], duration_ms=receipt.get("duration_ms"),
            outcomes=[outcome])
        await self._record_step_receipt(receipt)
        if stop is not None:
            raise stop
        return receipt


def _check_parallel_member(step: dict, role: str, plan) -> None:
    if plan is not None and plan.kind == "acp" and plan.permissions != "readonly":
        raise FlowStopped("flow.parallel_reviewer_not_readonly",
                          f"{role} is an external role without permissions: readonly; "
                          "a parallel reviewer must be confined", step=step["id"])


def _remove_copy(path) -> bool:
    """Delete a separated step's throwaway copy (#1137); whether it is gone."""
    import shutil

    path = Path(path)
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def _input_refs(done: list[dict], kind: str, source: str | None,
                member: str | None) -> list[art.ArtifactRef]:
    """The artifact refs one ``inputs`` entry resolves to, in member order.

    A plain type: the latest receipt holding that type supplies it; a parallel
    group's receipt holds one per member, and every member's is delivered (#809).
    ``{type, from: STEP}`` (#817): the latest attempt's receipt of that step
    (a reviewed or retried step has several), every member's for a group;
    ``from: GROUP:ROLE`` takes that member's only.
    """
    if source is None:
        receipt = next((r for r in reversed(done)
                        if any(o["type"] == kind for o in r.get("outputs", []))), None)
    else:
        receipt = next((r for r in reversed(done) if r.get("step") == source), None)
    if receipt is None:
        return []
    outputs = receipt.get("outputs", [])
    if member is not None:
        outputs = next((m.get("outputs", []) for m in receipt.get("members", [])
                        if m.get("role") == member), [])
    refs = [art.ArtifactRef.from_dict(o) for o in outputs if o["type"] == kind]
    return refs if "members" in receipt else refs[:1]
