"""A parallel group's attempt in an owned flow (#1207 part 2: ``approvals.owned_shapes``).

An unowned flow runs a group's members in-process on a detached snapshot
(:meth:`garuda.flows.engine.FlowRunner._run_group`). A checked CLI flow or a
dashboard flow start admitted by ``approvals.owned_shapes`` runs each member as
its own owned worker instead, concurrently, through the shared owned launcher:

- launch id ``<step>:<role>``, its own capability
  ``lease.delegate("<flow>:<step>:<role>:<attempt>")`` (revoked on every exit),
  ``no_edits``, no approval handler (every ask is denied, as the in-process
  group's ``deny_all``), in the flow's workspace itself (an owned worker's
  control channel requires the workspace its capability lends). The flow holds
  the workspace's mutating lease exclusively and every member is read-only; the
  source guard, taken before the first launch, stops the step with
  ``flow.parallel_changed`` if anything changed it anyway.
- each member's closure is verified (``_closed_step`` with ``member``) as soon as
  its launch returns and before its reply is read; the attempt's one evidence
  boundary is taken after every member closed and after the source check.
- a member whose closure is unproved, or whose launch raised without proof,
  stops the lease heartbeat at once and stops the flow ``flow.cleanup_unproved``
  with the attempt's intent unsettled: no receipt, a quarantined flow.
- a member refused for harness capacity before its worker started waits like a
  delegate session (:class:`garuda.flows.delegate._CapacityWait`), then fails as
  a member without a session; it never quarantines.
- a SIGTERM or Ctrl-C while members run settles the attempt as
  ``flow.interrupted`` once every launched member's closure is proved (as
  :func:`garuda.flows.delegate._settles_interruption` admits); a resume runs the
  whole group again. Otherwise the cancellation stands.

One intent and one receipt per attempt; members never journal.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from garuda.flows import artifacts as art
from garuda.flows import measure


def _settles_interruption(runner) -> bool:
    """A checked flow with its evidence, or a dashboard flow without checks
    (:func:`garuda.flows.delegate._settles_interruption`'s rule, for a group)."""
    return ((runner.verification_cli_checks is not None and runner._evidence is not None)
            or (runner.owned_flow and runner.verification_request is None))


async def run_owned_group(runner, step: dict, done: list[dict], lease, *, attempt: int) -> dict:
    """Run one attempt of a parallel ``step`` as owned workers; its receipt, or raise its stop."""
    from garuda.flows import delegate, infra_wait
    from garuda.flows.engine import (
        INTERRUPTED_STOP,
        JOURNAL,
        FlowStopped,
        StepLaunch,
        StepResult,
        _append,
        _failed,
        _liveness_stop,
        _now,
        _settle_interrupted_step,
        _settled_sync,
        _stamp,
        _stop_record,
        _timing,
        step_limits,
    )
    from garuda.flows.launch import start_refusal
    from garuda.runtime.capacity import CapacityUnavailable
    from garuda.runtime.owned_role import StepInterrupted
    from garuda.runtime.roles import RoleRefused
    from garuda.workspace.no_edits import NoEditsGuard

    step_id = step["id"]
    runner._validate_operation_workspace()
    members = step["parallel"]
    plans = {role: runner._role_plan(role, step=step_id) for role in members}
    for role, plan in plans.items():
        if plan is not None and plan.kind == "acp" and plan.permissions != "readonly":
            raise FlowStopped("flow.parallel_reviewer_not_readonly",
                              f"{role} is an external role without permissions: readonly; "
                              "a parallel reviewer must be confined", step=step_id)
    for plan in plans.values():
        if plan is not None and plan.kind == "acp":
            # An owned run never uses the separated tier: Docker confinement is required.
            runner._check_confinement_image(step, plan, no_edits=True)
    inputs = await runner._inputs(step, done)
    attached = await runner._attachments(inputs, done)
    version = await runner._version_for_flow()
    # The attempt's own launch record names it a group's (its members each write
    # their own under ``<step>:<role>``), so a crashed flow's proof
    # (:func:`garuda.flows.crash.prove`) refuses it for what it is. Best effort:
    # without it the proof still refuses, for want of a launch record.
    from garuda.flows import launches

    await _settled_sync(launches.write, runner.dir, step_id, attempt,
                        {"kind": launches.GROUP_KIND, "members": list(members)})
    await _settled_sync(_append, runner.dir / JOURNAL,
                        {"event": "intent", "index": step["index"], "step": step_id,
                         "attempt": attempt, "at": _now()})
    started = (_stamp(), time.monotonic())
    source_guard = await _settled_sync(NoEditsGuard, runner.workspace)
    sizes: list[dict] = []
    prompt = runner._prompt(step, "reviewer", inputs, read_only=True, attached=attached,
                            sizes=sizes)
    limits = step_limits(runner.flow, step, protections=runner.protections)
    budget = delegate.CAPACITY_WAIT_SEC
    if limits is not None and limits.deadline_sec:
        budget = min(budget, limits.deadline_sec)
    wait = delegate._CapacityWait(budget)  # one budget for the attempt, from its first refusal
    workspace_identity = (runner.execution_workspace or runner.operation_binding or {}).get(
        "identity" if runner.execution_workspace else "workspace_identity")
    authority_workspace = (runner.execution_workspace or {}).get("source")

    #: Each member's outcome (None: it never returned one) and verified closure entry.
    outcomes: dict[str, Any] = {}
    closures: dict[str, dict] = {}
    #: Members that ended without a proved closure; the first such stop decides.
    unproved: list[FlowStopped] = []
    unproved_roles: set[str] = set()
    #: Members whose launch was called (a capacity refusal takes a member out again):
    #: each must end with an outcome or as unproved, never as "not started".
    launched: set[str] = set()
    #: The exception each member's task ended with, for an unaccounted member's stop.
    errors: dict[str, BaseException] = {}
    #: Members that failed before their launch was called (no worker, nothing to close).
    not_launched: dict[str, BaseException] = {}
    #: An interrupted member's own exception, when the attempt itself was not cancelled.
    interruptions: list[BaseException] = []

    async def lose(role: str, stop: FlowStopped) -> None:
        unproved_roles.add(role)
        unproved.append(stop)
        await lease.stop_heartbeat()  # nothing proves this member's harness gone

    def unproved_stop(role: str, exc: BaseException) -> FlowStopped:
        return FlowStopped("flow.cleanup_unproved",
                           f"parallel member {role} of step {step_id} (attempt {attempt}) ended "
                           f"without a proved closure ({type(exc).__name__}); the attempt stays "
                           "quarantined and is never replayed", step=step_id)

    async def prove(role: str, outcome, *, interrupted: bool = False) -> bool:
        """Verify and record a member's bound closure; unproved, the heartbeat stops."""
        plan = plans[role]
        try:
            if not isinstance(outcome, StepResult):
                raise FlowStopped("flow.cleanup_unproved",
                                  "step ended without bound descendant closure", step=step_id)
            closure = runner._closed_step(outcome, step, attempt,
                                          plan.record() if plan is not None else None,
                                          interrupted=interrupted,
                                          session_step=f"{step_id}:{role}", member=True)
        except FlowStopped as stop:
            await lose(role, stop)
            return False
        except Exception as exc:  # noqa: BLE001 - a malformed closure proves nothing
            await lose(role, unproved_stop(role, exc))
            return False
        closures[role] = {"label": role, "session_id": outcome.session_id, "closure": closure,
                          **({"interrupted": True} if interrupted else {})}
        return True

    async def one(role: str) -> None:
        try:
            await run_member(role)
        except BaseException as exc:
            errors[role] = exc
            raise

    async def run_member(role: str) -> None:
        plan = plans[role]
        capability = None
        try:
            capability = lease.delegate(f"{runner.flow_session}:{step_id}:{role}:{attempt}")
            launch = StepLaunch(
                flow_session=runner.flow_session, step_id=f"{step_id}:{role}", role=role,
                role_plan=plan, prompt=prompt, workspace=runner.workspace,
                capability=capability, attempt=attempt, no_edits=True, store=runner.store,
                require_owned=True, runtime_catalog=runner.runtime_catalog,
                approval_handler=None, workspace_identity=workspace_identity,
                authority_workspace=authority_workspace, worktree_plan=runner.worktree_plan,
                authority_sources=runner.configuration_sources, limits=limits)
        except Exception as exc:  # noqa: BLE001 - nothing launched, nothing to close
            not_launched[role] = exc
            if capability is not None:
                lease.revoke(capability)
            return
        try:
            while True:
                launched.add(role)
                try:
                    outcome = await runner.launcher(launch)
                except CapacityUnavailable:
                    # Refused before its worker started: nothing to close.
                    launched.discard(role)
                    left = wait.left()
                    if left <= 0:
                        runtime = getattr(plan, "runtime_id", None) or role
                        outcomes[role] = StepResult("", False, "", error=(
                            f"no {runtime} capacity became free before the wait for capacity "
                            "ended"), error_code=delegate.CAPACITY_CODE)
                        return
                    await delegate._sleep(min(delegate.CAPACITY_POLL_SEC, max(left, 0.0)))
                    continue
                except StepInterrupted as exc:
                    # Its worker tree closed under the signal: kept for an interrupted receipt.
                    if await prove(role, exc.result, interrupted=True):
                        outcomes[role] = exc.result
                        # Its session record reads cancelled, not running, whether the
                        # attempt then settles or the cancellation stands.
                        await _settled_sync(_settle_interrupted_step, runner.store,
                                            exc.result.session_id, complete_on_cancel=True)
                    interruptions.append(exc)
                    raise
                except RoleRefused as exc:
                    if exc.harness_closed is not True:
                        await lose(role, unproved_stop(role, exc))
                        raise
                    result = getattr(exc, "result", None)
                    if not isinstance(result, StepResult):
                        # Refused before its worker started (prepare_owned_step): no session.
                        refusal = start_refusal(exc)
                        outcomes[role] = StepResult(
                            "", False, "", error=f"{refusal['code']}: {refusal['message']}",
                            refusal=refusal)
                        return
                    # Refused after its worker tree was proved closed (flow.authority_changed).
                    outcome = result
                except BaseException as exc:
                    # StepCleanupUnproved, CleanupUncertain, a bare cancellation, anything else.
                    await lose(role, unproved_stop(role, exc))
                    raise
                if await prove(role, outcome):
                    outcomes[role] = outcome
                return
        finally:
            lease.revoke(capability)

    cancelled: asyncio.CancelledError | None = None
    try:
        await asyncio.gather(*(one(role) for role in members), return_exceptions=True)
    except asyncio.CancelledError as exc:
        # Every member has finished by now (gather waits for its cancelled children).
        cancelled = exc
    for role in members:
        # A launched member with neither an outcome nor a recorded loss (an error after its
        # launch returned, outside the paths above) is unproved too: fail closed.
        if role in launched and role not in outcomes and role not in unproved_roles:
            await lose(role, unproved_stop(role, errors.get(role) or RuntimeError("no outcome")))
    stop: FlowStopped | None = None
    # A member interrupted on its own (its launcher raised StepInterrupted while this
    # attempt was not cancelled) is settled the same way: every member is proved closed
    # first, the attempt stops resumable as flow.interrupted, and a resume reruns the group.
    if cancelled is not None or interruptions:
        if unproved or not _settles_interruption(runner):
            # The cancellation stands; the intent stays unsettled.
            if cancelled is not None:
                raise cancelled
            if unproved:
                raise unproved[0]
            raise interruptions[0]
        if cancelled is not None:
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()  # settled here; nothing else is cancelled
        checks = " under the original checks" if runner.verification_request is not None else ""
        stop = FlowStopped(INTERRUPTED_STOP,
                           f"step {step_id} was interrupted (SIGTERM or Ctrl-C) after its "
                           "members and every descendant were proved closed; "
                           f"{runner._resume_hint()} runs the whole group again{checks}",
                           step=step_id)
    elif unproved:
        raise unproved[0]

    receipt: dict[str, Any] = {
        "index": step["index"], "step": step_id, "attempt": attempt,
        "inputs": [ref.to_dict() for ref, _ in inputs],
        "workspace_version_before": version, "recorded_at": _now(), "members": [],
        "outputs": [], "owned": True,
    }
    check = await _settled_sync(source_guard.check)
    receipt["source_check"] = check.record()
    if not check.unchanged:
        if stop is not None and stop.code == INTERRUPTED_STOP:
            # A read-only member changed the workspace and then the attempt was
            # interrupted: the change is never resumed past (flow.parallel_changed is
            # final in a checked or dashboard flow), and the receipt keeps saying the
            # attempt was interrupted, as its members' closures do (_group_closures).
            receipt["interrupted"] = True
        stop = FlowStopped("flow.parallel_changed", "a parallel reviewer changed the source",
                           step=step_id)
    # The attempt's one evidence boundary, after every member closed and the source check.
    boundary = await delegate._owned_boundary(runner, lease, step_id, attempt)
    receipt["closures"] = [closures[role] for role in members if role in closures]
    if boundary is not None:
        receipt["evidence_boundary"] = boundary
    def unstarted(role: str):
        exc = not_launched.get(role)
        error = ("interrupted before its worker started" if exc is None
                 else f"could not be launched ({type(exc).__name__}: {exc})")
        return StepResult("", False, "", error=error)

    results = [(role, outcomes.get(role) or unstarted(role)) for role in members]
    # One shared cause (#1051): when every failed member failed on an infrastructure
    # error, the group waits once instead of failing (see _infra_stop).
    infra = stop is None and runner._infra_wait_on() and any(
        not outcome.success for _, outcome in results)
    failed_members: list[str] = []
    shared = None
    for role, outcome in results:
        member = {"role": role, "session_id": outcome.session_id or None,
                  "success": outcome.success, "outputs": [],
                  "role_plan": plans[role].record() if plans[role] is not None else None}
        if infra and not outcome.success:
            cause = await _settled_sync(runner._step_cause, outcome)
            infra = (outcome.liveness is None and outcome.refusal is None
                     and infra_wait.transient_cause(cause))
            failed_members.append(f"reviewer {role}: {(cause or {}).get('detail') or 'failed'}")
            shared = shared or cause
        if stop is None and not outcome.success:
            cause = await _settled_sync(runner._step_cause, outcome)
            stop = _liveness_stop(f"reviewer {role}", outcome, limits, step_id, cause,
                                  runner._resume_hint()) \
                or FlowStopped("flow.step_failed",
                               _failed(f"reviewer {role}", outcome, cause, no_edits=True),
                               step=step_id, cause=cause)
        produced = {}
        if stop is None:
            try:
                produced = art.extract(outcome.output)
            except art.ArtifactError as exc:
                stop = FlowStopped(exc.code, f"reviewer {role}: {exc.message}", step=step_id)
        for kind in step.get("outputs", []):
            if stop is not None:
                break
            if kind not in produced:
                stop = FlowStopped("flow.output_missing", f"reviewer {role} gave no {kind}",
                                   step=step_id)
                break
            try:
                ref = await _settled_sync(
                    art.store, runner.dir, type=kind, content=produced[kind],
                    step=f"{step_id}-{role}", session_id=outcome.session_id, attempt=attempt,
                    workspace_version=version)
            except art.ArtifactError as exc:
                stop = FlowStopped(exc.code, f"reviewer {role}: {exc.message}", step=step_id)
                break
            member["outputs"].append(ref.to_dict())
        receipt["members"].append(member)
    if infra and stop is not None and stop.code == "flow.step_failed":
        # Every failed member failed on an infrastructure error: one wait, not N failures.
        stop = await _settled_sync(
            runner._infra_stop, step_id,
            f"group {step_id} did not complete ({'; '.join(failed_members)})",
            shared) or stop
    if stop is None:
        # The members' ledgers, combined by Garuda, and the opt-in gate (#1174).
        stop = runner._group_requirements(step, receipt, version, inputs)
    if stop is None:
        receipt["outputs"] = [o for m in receipt["members"] for o in m["outputs"]]
    # As a delegate receipt: coverage accepts a done attempt only with ``success``.
    receipt["success"] = stop is None
    receipt["workspace_version_after"] = await runner._version_for_flow()
    receipt["status"] = "done" if stop is None else "stopped"
    if stop is not None:
        receipt["stop"] = _stop_record(stop)
    receipt.update(_timing(started))
    # One prompt, sent to every member; each member's session is measured (#832).
    receipt["measure"] = await _settled_sync(
        measure.attempt, runner.store, prompt=prompt, parts=sizes,
        session_ids=[outcome.session_id for _, outcome in results if outcome.session_id],
        duration_ms=receipt.get("duration_ms"), outcomes=[o for _, o in results])
    await runner._record_step_receipt(receipt)
    if stop is not None:
        raise stop
    return receipt
