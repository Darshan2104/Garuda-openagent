"""Start one flow step as its own session (plan task C.6a, #158).

A native step runs through ``run_agent_task`` with the role's profile, exact
model, effort and permissions; an ACP step through ``run_acp_task`` with the
role's proven options. Both borrow the flow's lease through the step's
capability, so neither takes or keeps the workspace itself. A ``no-edits``
step runs native ``readonly`` or in ACP Docker confinement.

A step with ``limits`` (#828) passes its deadline to the launcher's own
deadline and, for ACP, asks the adapter's silence watchdog to watch the turn;
the step's result names which one stopped it (``liveness``). A step without
``limits`` launches exactly as before.

An ACP step whose role has ``approvals.allow`` (#861) passes it to
``run_acp_task``, so allow-listed shell commands run without a person; a
no-edits step or a read-only role never does.

An ACP step whose role has ``consult`` targets (#927) passes them as
``consult_unattached``: a flow step attaches no consult host, so the step
session records the grant as inert (``consult.transport_unsupported``) and the
flow CLI reports it once per attempt. Consulting from a flow step stays off.

An ACP step whose harness refuses to start (``RoleRefused`` from
``run_acp_task``) returns a failed result with that ``refusal`` when the
refusal says its harness is proved gone (``harness_closed``), so the engine
writes a settled receipt; otherwise the refusal propagates and the engine
quarantines the attempt. A failed turn (``AcpError``) is a failed result, unless
closing its harness raised (``close_error``): then it raises
:class:`~garuda.flows.engine.StepCleanupUnproved` and the engine quarantines the
attempt (``flow.cleanup_unproved``).

An ACP step with a turn spec (``launch.turns``: declared outputs or
``long_run``) passes :class:`garuda.flows.long_step.StepTurns` as
``run_acp_task``'s ``after_turn`` hook: one repair turn for bad output blocks
(#819) and, with ``long_run``, the turn loop. The step's output is then the
reply the hook chose, and its result carries the hook's record (``turns``).

A delegate session (:mod:`garuda.flows.delegate`) sets ``harness_mode`` (the
harness's ask-before-change mode, which replaces the role's own before
``run_acp_task`` checks and sets it) and, for a worker, ``approve_kinds``
(passed as ``approvals_allow_kinds``). Every other launch leaves both unset and
launches exactly as before.
"""

from __future__ import annotations

import time

from garuda.flows.engine import StepCleanupUnproved, StepLaunch, StepResult


async def launch_step(launch: StepLaunch) -> StepResult:
    if launch.require_owned:
        from garuda.runtime.owned_role import launch_owned_step

        return await launch_owned_step(launch)
    from garuda.runtime import lineage_scope

    plan = launch.role_plan
    if plan is not None and plan.kind == "acp":
        with lineage_scope.launch_scope(launch.step_id, launch.attempt, "acp"):
            return await _acp(launch)
    with lineage_scope.launch_scope(launch.step_id, launch.attempt, "native"):
        lineage_scope.note_unscanned(
            "a native step's tool processes do not carry the run's lineage token")
        return await _native(launch)


def _link(launch: StepLaunch, store, session_id: str) -> dict | None:
    """Link the flow to this attempt's step session before its receipt exists.

    Writes the attempt's launch record (:mod:`garuda.flows.launches`) and
    returns the ``flow_step`` record the step session carries from its
    creation. A session of a parallel group, delegate or orchestrate step
    (``step:label``) gets its launch record only, so the dashboard's flow picture
    can look its role and usage up while it runs; its receipt links it afterwards.
    """
    import datetime as _dt

    from garuda.flows import launches

    if not launch.flow_session:
        return None
    try:
        flow_dir = store.session_dir(launch.flow_session) / "flow"
    except (OSError, ValueError, AttributeError, TypeError):
        return None  # a store without session directories (tests): nothing to link
    launches.write(flow_dir, launch.step_id, launch.attempt, {
        "session_id": session_id,
        "started_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")})
    if ":" in launch.step_id:
        return None
    return {"flow_step": {"flow_session": launch.flow_session, "step": launch.step_id,
                          "attempt": launch.attempt}}


async def _acp(launch: StepLaunch) -> StepResult:
    import uuid

    from garuda.acp.protocol import AcpError
    from garuda.core.sessions import SessionStore
    from garuda.flows.quota_recovery import RecoveryWaiting
    from garuda.interfaces.runtime_cli import run_acp_task
    from garuda.runtime.managed_harnesses import launching
    from garuda.runtime.roles import RoleRefused
    from garuda.workspace.no_edits import deny_all

    plan = launch.role_plan
    if launch.harness_mode is not None:
        from dataclasses import replace

        # The mode is part of the role plan run_acp_task checks, sets and records.
        plan = replace(plan, harness_mode=launch.harness_mode)
    store = launch.store or SessionStore()
    session_id = str(uuid.uuid4())
    linked = _link(launch, store, session_id)
    hook, repeat = None, {}
    if launch.turns is not None:
        from garuda.flows.long_step import StepTurns, repeat_kw

        hook = StepTurns(launch.turns, step_prompt=launch.prompt, store=store,
                         workspace=launch.workspace, session_id=session_id)
        repeat = repeat_kw(launch.turns)
    try:
        with launching(store, launch.flow_session):
            summary = await run_acp_task(
                launch.prompt, runtime_id=plan.runtime_id, workspace=launch.workspace,
                approval=deny_all if launch.no_edits else None, emit=lambda *_a: None,
                role_plan=plan, lease_capability=launch.capability, store=store,
                no_edits=launch.no_edits, session_id=session_id,
                require_cleanup=launch.quota_recovery,
                codex_executable=launch.codex_executable,
                before_prompt=launch.quota_guard,
                **acp_limits(launch.limits),
                **({"after_turn": hook} if hook is not None else {}),
                **repeat,
                **({"session_record": linked} if linked is not None else {}),
                **status_report(getattr(launch, "status_path", None)),
                **allow_list(launch),
                **({"approvals_allow_kinds": tuple(launch.approve_kinds)}
                   if launch.approve_kinds else {}),
                **consult_grant(plan),
                **({"separated": True} if launch.separated else {}),
            )
    except RecoveryWaiting as exc:
        return StepResult(session_id, False, "", error=_redacted(exc), quota_wait=True,
                          closure={"status": "closed"})
    except RoleRefused as exc:
        if exc.harness_closed is not True:
            raise  # its harness may still run: the flow quarantines the attempt
        # The harness refused to start (logged out, adapter mismatch, options not
        # proven, ...) and is proved gone: a settled, failed attempt with the
        # refusal's own code, which `flow resume` runs again as a new attempt.
        refusal = start_refusal(exc)
        return StepResult(session_id, False, "", error=f"{refusal['code']}: {refusal['message']}",
                          refusal=refusal,
                          closure={"status": "closed"} if launch.quota_recovery else None)
    except AcpError as exc:
        if getattr(exc, "close_error", None):
            # Closing the harness after the failed turn raised: nothing proves its
            # process gone, so the attempt is quarantined, never a failed receipt
            # that a resume runs past.
            raise StepCleanupUnproved(session_id, _redacted(exc),
                                      _redacted(exc.close_error)) from exc
        # The agent stopped (ended its turn, exited, timed out): a failed step
        # with its reason, not an interrupted flow. The reason (remote error
        # data, stderr tail) is agent-supplied and lands in the step receipt,
        # so it is redacted here too (#729).
        return StepResult(session_id, False, "", error=_redacted(exc),
                          closure={"status": "closed"} if launch.quota_recovery else None,
                          liveness=liveness_of(exc, launch.limits),
                          stop_reason=getattr(exc, "acp_stop_reason", None),
                          turns=hook.record() if hook is not None else None)
    if hook is None:
        return StepResult(summary["session_id"], summary.get("status") == "completed",
                          str(summary.get("reply") or ""),
                          closure={"status": "closed"} if launch.quota_recovery else None,
                          stop_reason=summary.get("stop_reason"))
    return StepResult(summary["session_id"],
                      summary.get("status") == "completed" and hook.stop is None, hook.output,
                      closure={"status": "closed"} if launch.quota_recovery else None,
                      error=(hook.stop or {}).get("message", ""),
                      stop_reason=summary.get("stop_reason"), turns=hook.record())


def start_refusal(exc) -> dict:
    """A role refusal as a step's ``{"code", "message"}``: redacted, one line, bounded."""
    from garuda.runtime.role_control import MAX_REFUSAL_MESSAGE

    message = str(exc).removeprefix(f"{exc.code}: ")
    return {"code": exc.code,
            "message": " ".join(_redacted(message).splitlines())[:MAX_REFUSAL_MESSAGE]}


def allow_list(launch: StepLaunch) -> dict:
    """``run_acp_task`` keywords for the role's ``approvals.allow`` (#861): none for a
    no-edits step, a read-only role or a role without one, so such a step launches
    exactly as before."""
    from garuda.runtime.roles import step_allow_list

    allow = step_allow_list(launch.role_plan, no_edits=launch.no_edits)
    return {"approvals_allow": allow} if allow else {}


def consult_grant(plan) -> dict:
    """``run_acp_task`` keywords for the role's inert ``consult`` grant (#927); none
    without consult targets, so such a step launches exactly as before."""
    targets = tuple(getattr(plan, "consult_targets", ()) or ())
    return {"consult_unattached": targets} if targets else {}


def acp_limits(limits) -> dict:
    """``run_acp_task`` keywords for a step's limits (#828); none without limits."""
    if limits is None:
        return {}
    return {**({"deadline_sec": limits.deadline_sec} if limits.deadline_sec else {}),
            **({"silence_watchdog": limits.watchdog} if limits.watchdog else {})}


def status_report(status_path) -> dict:
    """``run_acp_task``'s ``status_report`` for a step's status file (#856); none without one."""
    if not isinstance(status_path, str) or not status_path:
        return {}
    from garuda.flows.live_status import StatusWriter

    return {"status_report": StatusWriter(status_path)}


def liveness_of(exc: BaseException, limits) -> str | None:
    """``"deadline"`` or ``"silence"`` when the step's own limit ended its run (#828)."""
    kind = getattr(exc, "liveness", None)
    return kind if limits is not None and kind in ("deadline", "silence") else None


def _redacted(exc: BaseException) -> str:
    from garuda.context.redact import redact_text

    return redact_text(str(exc))[0]


async def _native(launch: StepLaunch) -> StepResult:
    from garuda.agents import role_agent
    from garuda.agents.setup import prepare_agent_run
    from garuda.core.events import EventStore
    from garuda.interfaces.runner import run_agent_task

    plan = launch.role_plan
    permissions = "readonly" if launch.no_edits else (plan.permissions if plan else None)
    prepared = await prepare_agent_run(
        (role_agent.native_spec(plan, launch.workspace) if plan and plan.profile else "build"),
        workspace=launch.workspace,
        model=plan.model_id if plan else None,
        permission_mode=permissions,
        reasoning_effort=plan.effort if plan else None,
        # An orchestrate session in the flow's own copy (#1238); every other launch
        # prepares exactly as before.
        **({"copy_of": launch.copy_of} if launch.copy_of is not None else {}),
        **({"extra_tools": list(launch.extra_tools)} if launch.extra_tools else {}),
    )
    if launch.reply_ends_turn:
        prepared.config.reply_ends_turn = True
    deadline = launch.limits.deadline_sec if launch.limits is not None else None
    if deadline:
        prepared.config.deadline_sec = min(prepared.config.deadline_sec or deadline, deadline)
    events = EventStore()
    from garuda.core.sessions import SessionStore

    linked = _link(launch, launch.store or SessionStore(), events.session_id)
    started = time.monotonic()
    try:
        result = await run_agent_task(
            task=launch.prompt, model=prepared.reasoning, agent=prepared.agent,
            tools=prepared.tools, config=prepared.config, permissions=prepared.permissions,
            workspace=launch.workspace, events=events, mcp_manager=prepared.mcp_manager,
            lease_capability=launch.capability, store=launch.store,
            session_record=({**({"role": plan.record()} if plan else {}), **(linked or {})}
                            or None),
            collection_model=prepared.collection, collection_policy=prepared.collection_policy,
        )
    except BaseException:
        # A run refused before its session started (no capacity, a lease conflict) never
        # reached its own teardown: its MCP servers must not outlive it. Closing twice
        # is harmless.
        if prepared.mcp_manager is not None:
            await prepared.mcp_manager.close()
        raise
    return StepResult(events.session_id, bool(result.success), result.final_message or "",
                      liveness=native_liveness(result.success, started, deadline),
                      native_end=None if result.success else native_end(events))


def native_end(events) -> str | None:
    """Why a failed native session ended, from its last ``session_end`` event."""
    for event in reversed(events.get_all()):
        if event.get("type") == "session_end":
            reason = (event.get("payload") or {}).get("reason")
            return reason if isinstance(reason, str) else None
    return None


def native_liveness(success, started: float, deadline: float | None) -> str | None:
    """The native loop stops at its deadline with a failed result; name it (#828)."""
    return "deadline" if deadline and not success and time.monotonic() - started >= deadline else None
