"""Shared flow orchestration for the CLI and other in-process callers.

The engine owns admission, workspace leases, step receipts and recovery.
This facade resolves the effective flow and refuses missing roles before
passing execution to that owner. Its opt-in check path freezes authority before
admission; the engine remains the sole acceptance owner.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from garuda.config.garuda_yaml import FLOW_ISOLATION, load_effective
from garuda.core.sessions import SessionStore
from garuda.flows import engine, packaged


def _refuse_unresumable_stop(meta: dict, records_dir) -> None:
    """Name a settled pre-check stop that a resume does not continue (#761).

    A checked flow that stopped at a step before its checks began, with a stop
    code outside :data:`engine.RESUMABLE_CHECKED_STOPS`, has no resume
    checkpoint and no check phase. That is not missing or corrupt check
    records: say the stop is not resumable instead.
    """
    from pathlib import Path

    from garuda.flows.verification_records import COMMIT, PHASE

    stop = meta.get("flow_stop")
    if (meta.get("flow_state") != "stopped" or meta.get("status") != "failed"
            or not isinstance(stop, dict) or not isinstance(stop.get("code"), str)
            or meta.get("flow_resume_checkpoint") is not None
            or any(key in meta for key in ("flow_verification_phase", "flow_verification_commit",
                                           "acceptance_receipts", "flow_evidence_manifest"))
            or any(Path(records_dir, name).exists() or Path(records_dir, name).is_symlink()
                   for name in (PHASE, COMMIT))):
        return
    raise engine.FlowStopped(
        "flow.stop_not_resumable",
        f"the checked flow stopped with {stop['code']} before its checks ran; that stop is "
        "not resumable, so start a new flow")


@dataclass(frozen=True)
class FlowExecutionResult:
    """Engine outcome and recorded review/state evidence; no inferred verification."""

    flow: engine.FlowResult
    review: dict | None
    state: dict | None


def _bound_root(workspace) -> str:
    """The flow workspace as recorded: an absolute, resolved path."""
    return str(Path(workspace).resolve())


_PLAN_KEYS = ("isolation", "worktree", "branch", "source_repo", "source_head",
              "dirty_source", "dirty_fingerprint")


def _flow_source(meta: dict) -> str:
    """The checkout a flow was started from; a worktree flow records it apart."""
    execution = meta.get("flow_execution_workspace")
    if isinstance(execution, dict) and isinstance(execution.get("source"), str):
        return execution["source"]
    return meta["workspace"]


def _recorded_worktree(meta: dict) -> tuple[dict | None, dict | None]:
    """A resumed worktree flow goes back to the same worktree, proved by identity."""
    execution = meta.get("flow_execution_workspace")
    if execution is None:
        return None, None
    if (not isinstance(execution, dict) or set(execution) != {"source", "path", "identity"}
            or meta.get("isolation") != "worktree" or meta.get("worktree") != execution["path"]
            or type(execution.get("identity")) is not list):
        raise engine.FlowStopped("flow.workspace_changed",
                                 "the flow's recorded worktree is inconsistent")
    try:
        info = os.stat(execution["path"])
    except OSError as exc:
        raise engine.FlowStopped("flow.workspace_changed",
                                 f"the flow's worktree {execution['path']} is gone") from exc
    if [info.st_dev, info.st_ino] != execution["identity"]:
        raise engine.FlowStopped("flow.workspace_changed",
                                 f"the flow's worktree {execution['path']} was replaced")
    return dict(execution), {key: meta.get(key) for key in _PLAN_KEYS}


class FlowExecutionService:
    def __init__(self, store: SessionStore | None = None):
        self.store = store if store is not None else SessionStore()
        #: Whether the current run or resume waits out a flow.infra_wait stop in this
        #: process (wait_for_quota, not quota recovery); handed to each runner (#1203).
        self._infra_waiter = False
        #: Passed to each flow runner this service starts (``FlowRunner.on_started``):
        #: called with the flow session id before the flow's first step (#981).
        self.on_started = None

    async def run(self, name: str, task: str, workspace: str, *,
                  starter_record: dict | None = None,
                  checks: tuple[str, ...] | None = None,
                  isolation: str | None = None, wait_for_quota: bool = False,
                  on_quota_wait=None, follow: dict | None = None,
                  trigger: dict | None = None) -> FlowExecutionResult:
        """Run a flow; ``isolation`` overrides the flow's own (default ``shared``).

        With ``wait_for_quota`` (the CLI's checked runs), a checked flow stopped by a
        Claude usage limit waits here for the reported reset and then continues under
        its original checks (:mod:`garuda.flows.checked_quota`); ``on_quota_wait`` is
        called with each :class:`~garuda.flows.checked_quota.Pause` before it waits.

        ``follow`` (``garuda flow follow`` only, #1139) is ``{"origin", "round",
        "feedback"}``: the new flow records its link and its reviewed step's first
        attempt gets the fenced feedback. None is every other run, unchanged.

        ``trigger`` (:mod:`garuda.triggers.runner` only, #1279) names the trigger and
        event that started the flow; the session records it. With ``docker_only: True`` in
        it the flow is refused, now and on a resume, unless all of it runs in Docker
        (:mod:`garuda.flows.docker_only`, #1280). Nothing else changes.
        """
        # Only a run that waits out its stops here has a process behind flow.infra_wait.
        self._infra_waiter = bool(wait_for_quota)
        outcome = await self._execute(name, task, workspace, starter_record=starter_record,
                                      checks=checks, isolation=isolation,
                                      **({"follow": follow} if follow is not None else {}),
                                      **({"trigger": trigger} if trigger is not None else {}))
        if not wait_for_quota:
            return outcome
        return await self._quota_waits(outcome.flow.flow_session, outcome, on_quota_wait)

    async def run_prepared(self, plan, context, *, flow_session: str,
                           operation_binding: dict, on_admitted, approval_handler,
                           permission_mode: str,
                           checks: tuple[str, ...] | None = None) -> FlowExecutionResult:
        """Execute the exact starter objects admitted by the dashboard gateway.

        This path never reloads the flow, role bindings or runtime registry. The
        caller has already persisted launch authorization; the engine still owns
        the workspace lease, strict parent publication and every child lifetime.
        """
        from garuda.scenarios.compile import LaunchContext
        from garuda.scenarios.types import LaunchPlan

        if (not isinstance(plan, LaunchPlan) or not isinstance(context, LaunchContext)
                or plan.kind != "flow" or context.kind != "flow"
                or context.flow is None or plan.flow != context.flow
                or plan.target != context.target):
            raise engine.FlowStopped("flow.prepared_invalid",
                                     "the admitted starter plan and flow context disagree")
        return await self._run_owned(
            plan, context, flow=context.flow, name=plan.target, flow_session=flow_session,
            operation_binding=operation_binding, on_admitted=on_admitted,
            approval_handler=approval_handler, permission_mode=permission_mode,
            checks=checks)

    async def resume_prepared(self, plan, context, *, flow_session: str, start_binding: dict,
                              operation_binding: dict, on_admitted, approval_handler,
                              permission_mode: str,
                              checks: tuple[str, ...] | None = None,
                              crash: dict | None = None) -> FlowExecutionResult:
        """Resume a dashboard-owned flow under the authority its start admitted.

        The owned gateway recompiled ``plan`` from the start's record and proved its
        digest and authority equal the start's (under the start's server epoch);
        this repeats the authority comparison, then runs the engine's owned resume:
        a checked flow from its resume checkpoint under its original checks, a flow
        without checks from its settled stop. The engine owns the lease and proves
        the stop resumable again under it. Never a new parent, never a replay.

        ``crash`` is the gateway's full proof (:func:`garuda.flows.crash.prove`,
        ``owned=True``) that a hard-killed dashboard's crashed attempt left no
        process behind: the engine settles that attempt as a stopped
        ``flow.interrupted`` attempt under the lease, then continues as for a
        crashed checked CLI flow (checked) or a settled stop (without checks).
        """
        from garuda.runtime.strict_store import StorageError
        from garuda.scenarios.compile import LaunchContext
        from garuda.scenarios.types import LaunchPlan

        if (not isinstance(plan, LaunchPlan) or not isinstance(context, LaunchContext)
                or plan.kind != "flow" or context.kind != "flow"
                or context.flow is None or plan.flow != context.flow
                or plan.target != context.target):
            raise engine.FlowStopped("flow.prepared_invalid",
                                     "the resumed starter plan and flow context disagree")
        owner = start_binding.get("owner") if isinstance(start_binding, dict) else None
        if not isinstance(owner, dict):
            raise engine.FlowStopped("flow.resume_record_mismatch",
                                     "the resumed flow's start binding is invalid")
        self._validate_owned(plan, context, name=plan.target, flow_session=flow_session,
                             operation_binding=operation_binding, on_admitted=on_admitted,
                             approval_handler=approval_handler, permission_mode=permission_mode,
                             authority_epoch=owner.get("epoch"))
        if any(start_binding.get(key) != operation_binding[key]
               for key in ("plan_digest", "authority_digest", "workspace_identity")):
            raise engine.FlowStopped("flow.resume_record_mismatch",
                                     "the resume binding disagrees with the flow's start")
        try:
            meta = await asyncio.to_thread(self.store.load_meta, flow_session)
        except StorageError as exc:
            raise engine.FlowStopped("flow.verification_reconciliation_required",
                                     "protected flow metadata is unavailable") from exc
        if meta.get("flow_operation") != start_binding:
            raise engine.FlowStopped("flow.resume_record_mismatch",
                                     "the flow's recorded start operation changed")
        saved = await asyncio.to_thread(engine.owned_resume_check, self.store, flow_session, meta,
                                        crash=crash)
        request = permissions = None
        if checks is not None:
            from garuda.core.permissions import PermissionEngine

            self._validate_checks(checks)
            permissions = PermissionEngine(mode=permission_mode,
                                           workspace_root=_bound_root(plan.workspace))
            request = self._freeze_checks(
                context.resolved, plan.workspace, context.configuration_sources, permissions)
            if request is None:
                request = permissions = None
        if (saved is not None) != (request is not None):
            raise engine.FlowStopped(
                "flow.verification_reconciliation_required",
                "the resumed flow's checks changed since it started; checks are never replayed "
                "or dropped on a resume")
        if context.flow.get("isolation", "shared") != "shared":
            raise engine.FlowStopped("flow.isolation_unsupported",
                                     "a dashboard flow resumes only in the shared checkout")
        await _refuse_missing_docker(request)
        from garuda.flows.launch import launch_step

        runner = engine.FlowRunner(
            self.store, plan.workspace, plan.target, context.flow, context.resolved,
            task=plan.task, launcher=launch_step, flow_session=flow_session,
            verification_request=request, verification_permissions=permissions,
            verification_cli_checks=checks if request is not None else None,
            prepared_roles=context.role_plans, runtime_catalog=context.catalog,
            authority_sources=context.source_facts,
            configuration_sources=context.configuration_sources,
            operation_binding=operation_binding, on_admitted=on_admitted,
            approval_handler=approval_handler, prepared_fallbacks=context.fallback_plans)
        # Continuing a usage-limit pause: its steps get the quota note or brief, as
        # a checked CLI flow's continuation after its wait does.
        runner.quota_continued = (meta.get("flow_stop") or {}).get("code") == engine.QUOTA_WAIT_STOP
        result = await runner.run(
            resume=True, crash=crash,
            checked_checkpoint=(meta["flow_resume_checkpoint"]
                                if request is not None and crash is None else None))
        meta = self.store.load_meta(result.flow_session)
        return FlowExecutionResult(result, meta.get("review"), meta.get("state"))

    def _validate_owned(self, plan, context, *, name: str, flow_session: str,
                        operation_binding: dict, on_admitted, approval_handler,
                        permission_mode: str, authority_epoch) -> None:
        """Refuse an owned operation whose plan, binding, ceiling or authority disagree.

        ``authority_epoch`` is the server epoch the admitted authority was digested
        under: a start's own owner, or for a resume the start it continues.
        """
        import sys

        binding_fields = {"version", "operation_id", "request_digest", "plan_digest",
                          "authority_digest", "workspace_identity", "owner"}
        owner = operation_binding.get("owner") if isinstance(operation_binding, dict) else None
        try:
            operation_uuid = uuid.UUID(operation_binding.get("operation_id"))
            session_uuid = uuid.UUID(flow_session)
        except (ValueError, TypeError, AttributeError):
            operation_uuid = session_uuid = None
        if (plan.bindings != {name: role.record()
                             for name, role in context.role_plans.items()}
                or plan.provenance.get("fallback_candidates", {}) != {
                    name: [candidate.record() for candidate in choices]
                    for name, choices in context.fallback_plans.items()}
                or not isinstance(operation_binding, dict)
                or set(operation_binding) != binding_fields
                or operation_binding.get("version") != 1
                or operation_binding.get("plan_digest") != plan.digest
                or operation_binding.get("workspace_identity")
                != plan.provenance.get("workspace_identity")
                or type(operation_binding.get("workspace_identity")) is not list
                or len(operation_binding["workspace_identity"]) != 2
                or any(type(part) is not int or part < 0
                       for part in operation_binding["workspace_identity"])
                or operation_uuid is None or operation_uuid.version != 4
                or str(operation_uuid) != operation_binding.get("operation_id")
                or session_uuid is None or session_uuid.version != 4
                or str(session_uuid) != flow_session
                or any(not isinstance(operation_binding.get(name), str)
                       or re.fullmatch(r"[0-9a-f]{64}", operation_binding[name]) is None
                       for name in ("request_digest", "plan_digest", "authority_digest"))
                or not isinstance(owner, dict)
                or set(owner) != {"pid", "identity", "pgid", "epoch"}
                or type(owner.get("pid")) is not int or owner["pid"] <= 0
                or type(owner.get("pgid")) is not int or owner["pgid"] <= 0
                or not isinstance(owner.get("identity"), str) or not owner["identity"]
                or not isinstance(owner.get("epoch"), str)
                or re.fullmatch(r"[0-9a-f]{32}", owner["epoch"]) is None
                or not callable(on_admitted) or not callable(approval_handler)
                or not isinstance(authority_epoch, str)):
            raise engine.FlowStopped("flow.prepared_invalid",
                                     "the admitted role or operation binding disagrees")
        if permission_mode not in {"readonly", "smart", "auto", "yolo"}:
            raise engine.FlowStopped("flow.permission_ceiling_invalid",
                                     "the dashboard permission ceiling is unsupported")
        if sys.platform != "linux":
            raise engine.FlowStopped("flow.ownership_unavailable",
                                     "owned dashboard flows require the Linux supervisor")
        from garuda.scenarios.authority import start_authority

        authority = start_authority(
            plan, context, max_permission=permission_mode,
            server_epoch=authority_epoch, backend_available=True,
            approval_available=True)
        if (not authority["can_start"]
                or authority["digest"] != operation_binding["authority_digest"]):
            raise engine.FlowStopped("flow.authority_invalid",
                                     "the prepared start exceeds or disagrees with its authority")

    async def _run_owned(self, plan, context, *, flow: dict, name: str, flow_session: str,
                         operation_binding: dict, on_admitted, approval_handler,
                         permission_mode: str, checks: tuple[str, ...] | None,
                         launch_kind: str = "flow",
                         session_name: str | None = None, background_admission=None) -> FlowExecutionResult:
        """The one owned parent path for dashboard flow and role-run starts."""
        from garuda.flows.launch import launch_step

        owner = operation_binding.get("owner") if isinstance(operation_binding, dict) else None
        self._validate_owned(plan, context, name=name, flow_session=flow_session,
                             operation_binding=operation_binding, on_admitted=on_admitted,
                             approval_handler=approval_handler, permission_mode=permission_mode,
                             authority_epoch=owner.get("epoch") if isinstance(owner, dict) else None)
        if background_admission is not None:
            from garuda.scenarios.background import BackgroundAdmission

            if (type(background_admission) is not BackgroundAdmission
                    or background_admission.session_id != flow_session
                    or background_admission.operation["binding"] != operation_binding):
                raise engine.FlowStopped("flow.background_invalid", "background admission disagrees")
            background_admission.validate()
        elif plan.options.get("bg"):
            raise engine.FlowStopped("flow.background_invalid", "background runs require their queue owner")
        request = permissions = None
        if checks is not None:
            from garuda.core.permissions import PermissionEngine

            self._validate_checks(checks)
            # The check ceiling is bound to the flow's workspace, never to the
            # server process's current directory (#768).
            permissions = PermissionEngine(mode=permission_mode,
                                           workspace_root=_bound_root(plan.workspace))
            request = self._freeze_checks(
                context.resolved, plan.workspace, context.configuration_sources, permissions)
            if request is None:
                request = permissions = None
        await _refuse_missing_docker(request)

        from garuda.agents.run_workspace import run_workspace

        if launch_kind == "flow" and flow.get("isolation", "shared") != "shared":
            # A dashboard flow's admitted authority binds the shared checkout;
            # it is never silently moved into a worktree.
            raise engine.FlowStopped(
                "flow.isolation_unsupported",
                f"flow {name} sets isolation: {flow['isolation']}, which dashboard flow starts "
                f"do not support; run it with `garuda flow run {name}`")
        isolation = plan.options.get("isolation", "shared") if launch_kind == "run" else "shared"
        async with run_workspace(self.store, plan.workspace, flow_session, isolation,
                                 reserved_background=background_admission is not None) as selected:
            workspace, worktree, identity = selected
            execution = ({"source": plan.workspace, "path": workspace, "identity": identity}
                         if workspace != plan.workspace else None)
            runner = engine.FlowRunner(
                self.store, workspace, name, flow, context.resolved,
                task=plan.task, launcher=launch_step, flow_session=flow_session,
                starter_record=plan.launch_metadata(), verification_request=request,
                verification_permissions=permissions, prepared_roles=context.role_plans,
                runtime_catalog=context.catalog, authority_sources=context.source_facts,
                configuration_sources=context.configuration_sources,
                verification_cli_checks=(checks if request is not None and launch_kind == "flow"
                                         and background_admission is None else None),
                operation_binding=operation_binding, on_admitted=on_admitted,
                approval_handler=approval_handler, launch_kind=launch_kind,
                session_name=session_name, execution_workspace=execution, worktree_plan=worktree,
                prepared_fallbacks=context.fallback_plans, background_admission=background_admission)
            result = await runner.run()
        meta = self.store.load_meta(result.flow_session)
        return FlowExecutionResult(result, meta.get("review"), meta.get("state"))

    @staticmethod
    def _freeze_checks(resolved, workspace, source_facts, permissions):
        from garuda.core.acceptance import checks_with_authority
        from garuda.core.acceptance_request import freeze_resolved_checks

        if not checks_with_authority(resolved):
            return None
        try:
            return freeze_resolved_checks(resolved, workspace, source_facts, permissions)
        except ValueError as exc:
            raise engine.FlowStopped("flow.check_request_invalid",
                                     "the effective checks or their frozen source authority "
                                     "are invalid or exceed the bounded check request") from exc

    @classmethod
    def _original_check_authority(cls, resolved, workspace, source_facts, permissions, request, saved):
        """Return the check authority that equals the one the stopped flow saved.

        The request binds the exact bytes of the configuration files its checks
        were resolved from, so any edit to them refuses (the design's source
        identity); the refusal names the file that changed (#661).

        Requests saved before #768 bound the check ceiling to the directory the
        flow was started from. Such a flow resumes only from that same directory,
        where the same request is reproduced exactly; any other difference is a
        changed check authority and is refused.
        """
        from garuda.core.permissions import PermissionEngine

        if request.identity == saved["request"]:
            return permissions, request
        if os.path.abspath(os.getcwd()) != workspace:
            legacy_permissions = PermissionEngine(mode="smart")
            legacy = cls._freeze_checks(resolved, workspace, source_facts, legacy_permissions)
            if legacy is not None and legacy.identity == saved["request"]:
                return legacy_permissions, legacy
        binding = saved.get("binding")
        if not isinstance(binding, dict):
            # Saved before the request kept its parts: the cause cannot be named,
            # and the flow may predate the #768 workspace binding.
            raise engine.FlowStopped(
                "flow.verification_reconciliation_required",
                "the stopped flow's check request changed (its checks, their configuration "
                "sources or the check permission ceiling). A checked flow started before checks "
                "were bound to the flow workspace resumes only from the directory it was "
                "started in")
        changes = request.changes_since(binding) or ["its check request changed"]
        raise engine.FlowStopped(
            "flow.verification_reconciliation_required",
            "the stopped flow's checks run only under the configuration they started with, "
            f"and since then {'; '.join(changes)}. Restore what changed and run `garuda flow "
            "resume` again, or start the flow again to run it under the new configuration")

    @staticmethod
    def _validate_checks(checks: tuple[str, ...]) -> None:
        if (not isinstance(checks, tuple) or len(checks) > 16
                or any(not isinstance(check, str) or not check.strip()
                       or len(check) > 2048 or "\0" in check for check in checks)):
            raise engine.FlowStopped("flow.check_request_invalid",
                                     "select at most 16 bounded check commands")

    async def resume(self, flow_session: str, *, recovery_record=None,
                     recovery_root=None, wait_for_quota: bool = False,
                     on_quota_wait=None) -> FlowExecutionResult:
        """Resume a stopped flow. With ``wait_for_quota`` (as for :meth:`run`) a checked
        flow stopped by a Claude usage limit whose reset has not passed waits for it
        first, and a limit hit again waits again."""
        self._infra_waiter = bool(wait_for_quota) and recovery_record is None
        if not wait_for_quota or recovery_record is not None:
            return await self._resume(flow_session, recovery_record=recovery_record,
                                      recovery_root=recovery_root)
        return await self._quota_waits(flow_session, None, on_quota_wait)

    async def _quota_waits(self, flow_session: str, outcome: FlowExecutionResult | None,
                           notify) -> FlowExecutionResult:
        """Wait out each settled checked usage-limit stop, then continue the flow.

        ``outcome`` is the run that stopped, or ``None`` for a resume not started yet.
        Each continuation is exactly ``garuda flow resume`` (the settled checkpoint, the
        original checks), marked as a quota continuation for its prompts. A stop that
        does not qualify (:func:`checked_quota.pending`) is returned as it is.
        """
        from garuda.flows import checked_quota, infra_wait
        from garuda.runtime import keep_awake

        after = None
        while True:
            if (outcome is not None and outcome.flow.stopped is not None
                    and outcome.flow.stopped.code == infra_wait.STOP):
                # A network, provider or harness-crash stop in a flow that turned the
                # wait on (#1051): wait out its backoff, then continue as a resume does.
                # A capped or unsettled stop is returned as it is.
                waiting = await asyncio.to_thread(infra_wait.pending, self.store, flow_session)
                if waiting is None:
                    return outcome
                # Like the usage-limit wait below, the backoff timer needs the machine
                # awake, so it holds the flows.keep_awake inhibitor too (#1050).
                with keep_awake.hold():
                    waited = await infra_wait.wait(self.store, waiting, notify)
                if not waited:
                    return outcome
                outcome = await self._resume(flow_session)
                continue
            if outcome is not None and (outcome.flow.stopped is None
                                        or outcome.flow.stopped.code != checked_quota.QUOTA_STOP):
                return outcome
            if outcome is None:
                try:
                    meta = await asyncio.to_thread(self.store.load_meta, flow_session)
                except Exception:
                    meta = {}  # the resume itself says why the flow cannot be read
                _refuse_beside_waiter(meta)
            pause = await asyncio.to_thread(checked_quota.pending, self.store, flow_session,
                                            after=after)
            if pause is None:
                if outcome is not None:
                    return outcome
                # Nothing to wait for (yet): resume now; a limit it hits is waited out.
                outcome = await self._resume(flow_session)
                continue
            # The auto-resume timer needs the machine awake, so the wait holds
            # the flows.keep_awake inhibitor too.
            with keep_awake.hold():
                waited = await checked_quota.wait(self.store, pause, notify)
            if not waited:
                # Stopped while waiting, or continued elsewhere: the settled stop stays.
                return outcome if outcome is not None else self._recorded(flow_session)
            after = pause.reset_at
            outcome = await self._resume(flow_session, quota_continued=True)

    def _recorded(self, flow_session: str) -> FlowExecutionResult:
        """The flow as recorded, with its recorded stop."""
        meta = self.store.load_meta(flow_session)
        stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else None
        stopped = (engine.FlowStopped(str(stop.get("code")), str(stop.get("message") or ""),
                                      step=stop.get("step"), cause=stop.get("cause"))
                   if stop is not None and meta.get("flow_state") != "completed" else None)
        return FlowExecutionResult(
            engine.FlowResult(flow_session, engine.receipts(self.store, flow_session), stopped),
            meta.get("review"), meta.get("state"))

    async def _resume(self, flow_session: str, *, recovery_record=None,
                      recovery_root=None, quota_continued: bool = False) -> FlowExecutionResult:
        from garuda.runtime.strict_store import StorageError

        try:
            meta = self.store.load_meta(flow_session)
        except StorageError as exc:
            raise engine.FlowStopped("flow.verification_reconciliation_required",
                                     "protected flow metadata is unavailable") from exc
        policy = meta.get("publication_policy")
        if ((isinstance(policy, dict) and policy.get("kind") == "owned-flow")
                or isinstance(meta.get("flow_operation"), dict)):
            raise engine.FlowStopped(
                "flow.operation_managed",
                f"flow {flow_session} was started from the dashboard, so only the dashboard's "
                "owned flow gateway resumes it, under the authority its start admitted: press "
                "Resume on its session page, or POST /api/scenarios/resume with "
                f'{{"operation_id": "<new UUIDv4>", "session_id": "{flow_session}"}} to the '
                "write-mode dashboard that serves its workspace")
        _refuse_beside_waiter(meta)
        if (isinstance(policy, dict) and policy.get("kind") == "flow-verification"
                and meta.get("flow_verification_phase") is None
                and meta.get("flow_verification_commit") is None):
            from garuda.flows import crash as crashed

            # A parent that died hard mid-step: continue only on proof that the
            # attempt's whole process tree is gone (garuda/flows/crash.py).
            proof = await asyncio.to_thread(crashed.prove, self.store, flow_session, meta)
            if proof is not None:
                if recovery_record is not None:
                    raise engine.FlowStopped("flow.recovery_claim_invalid",
                                             "checked flows require an explicit resume")
                from garuda.flows.verification_records import FlowVerificationRecords

                try:
                    request = FlowVerificationRecords(
                        self.store.session_dir(flow_session), flow_session).saved_request(meta)
                except (StorageError, OSError, ValueError) as exc:
                    raise engine.FlowStopped(
                        "flow.verification_reconciliation_required",
                        "the crashed flow's original check request is missing or changed; "
                        "checks are never replayed without it") from exc
                return await self._execute(meta["flow"]["name"], meta["task"], _flow_source(meta),
                                           flow_session=flow_session,
                                           checks=tuple(request["checks"]),
                                           saved_request=request, crash=proof)
            _refuse_unsettled_checked(self.store, flow_session, meta)
        if policy is not None:
            from garuda.flows.verification_records import FlowVerificationRecords

            reference = meta.get("flow_verification_commit")
            if reference is not None:
                try:
                    records = FlowVerificationRecords(self.store.session_dir(flow_session), flow_session)
                    commit = records.committed(
                        reference, meta.get("acceptance_receipts"),
                        meta.get("flow_verification_phase"))
                except (StorageError, OSError, ValueError) as exc:
                    raise engine.FlowStopped(
                        "flow.verification_reconciliation_required",
                        "protected flow publication disagrees with its durable check records; "
                        "steps and checks are never replayed automatically") from exc
                state = meta.get("state")
                evidence = meta.get("flow_evidence_manifest")
                if (meta.get("flow_state") != "completed"
                        or meta.get("status") != "completed"
                        or not isinstance(evidence, dict)
                        or evidence.get("manifest_digest") != commit["evidence_digest"]
                        or not isinstance(state, dict)
                        or state.get("verification") != commit["verification"]):
                    raise engine.FlowStopped(
                        "flow.verification_reconciliation_required",
                        "protected flow final metadata is not bound to its check commitment; "
                        "steps and checks are never replayed automatically")
                return FlowExecutionResult(
                    engine.FlowResult(flow_session, engine.receipts(self.store, flow_session)),
                    meta.get("review"), meta.get("state"))
            try:
                records = FlowVerificationRecords(self.store.session_dir(flow_session), flow_session)
                request = records.resume_request(meta)
                if request is None:
                    _refuse_unresumable_stop(meta, records.path)
                    recovery = records.reconcile_unfinished()
            except (StorageError, OSError, ValueError) as exc:
                raise engine.FlowStopped(
                    "flow.verification_reconciliation_required",
                    "protected flow check records are missing or corrupt; checks are never "
                    "replayed automatically") from exc
            if request is not None:
                if recovery_record is not None:
                    raise engine.FlowStopped("flow.recovery_claim_invalid",
                                             "checked flows require an explicit resume")
                return await self._execute(meta["flow"]["name"], meta["task"], _flow_source(meta),
                                           flow_session=flow_session,
                                           checks=tuple(request["checks"]),
                                           checked_checkpoint=meta["flow_resume_checkpoint"],
                                           saved_request=request, quota_continued=quota_continued)
            classification = recovery["classification"]
            if classification != "uncertain" and meta.get("flow_verification_phase") is not None:
                rerun = self._rerun_request(flow_session, meta, records)
                if rerun is not None:
                    return await self._execute(meta["flow"]["name"], meta["task"], _flow_source(meta),
                                               flow_session=flow_session,
                                               checks=tuple(rerun["checks"]),
                                               saved_request=rerun, rerun_checks=True)
            code = ("flow.verification_uncertain" if classification == "uncertain" else
                    "flow.verification_publication_incomplete" if classification in {
                        "commit-unpublished", "terminal-unpublished"} else
                    "flow.verification_interrupted")
            states = ", ".join(
                f"{row['index']}:{row['classification']}" for row in recovery["checks"])
            raise engine.FlowStopped(
                code, f"protected flow check phase is {classification}"
                      f"{f' ({states})' if states else ''}; checks are never replayed automatically")
        from garuda.flows.quota_recovery import FlowRecovery, project, publish

        recovery = FlowRecovery(self.store,
                                root=recovery_root or meta.get("quota_recovery_root"),
                                record=recovery_record)
        pending = recovery.records.get(flow_session)
        if pending is not None:
            if recovery_record is None:
                recovery_record = recovery.records.claim(flow_session)
                recovery.record = recovery_record
            elif (pending.get("token") != recovery_record.get("token")
                  or pending.get("state") != "dispatch-reserved"):
                raise engine.FlowStopped("flow.recovery_claim_invalid", "continuation claim changed")
            running = recovery.records.update(flow_session, {"state": "running",
                "dispatches": pending.get("dispatches", 0) + 1}, token=recovery_record["token"])
            publish(running)
        elif recovery_record is not None:
            raise engine.FlowStopped("flow.recovery_claim_invalid", "continuation claim is missing")
        try:
            return await self._execute(meta["flow"]["name"], meta["task"], _flow_source(meta),
                                       flow_session=flow_session,
                                       recovery=recovery if pending is not None else None)
        except Exception as exc:
            if pending is not None:
                row = recovery.records.get(flow_session)
                if row["state"] in {"running", "dispatch-reserved"}:
                    row = recovery.records.update(flow_session, {"state": "blocked", "reason": str(exc)},
                                                  token=recovery_record["token"])
                    self.store.update_meta(flow_session, {"quota_recovery": project(row)})
            raise

    @staticmethod
    def _rerun_request(flow_session: str, meta: dict, records) -> dict | None:
        """The original request of a check phase that may run again (#772).

        Only a CLI checked flow recorded ``interrupted`` whose phase owner is
        proved dead qualifies: that owner settled the stop itself, or
        ``garuda runtime recover`` proved it dead and released its workspace. One still ``running`` or ``quarantined``
        names that command. Any other state keeps the read-only refusal.
        """
        from garuda.runtime.strict_store import StorageError

        state = meta.get("flow_state")
        if state in {"running", "quarantined"}:
            raise engine.FlowStopped(
                "flow.recovery_required",
                f"checked flow {flow_session} is {state} in its check phase; run "
                f"`garuda runtime recover --session {flow_session}` first, which proves its "
                "process and every check process gone and releases the workspace")
        if state != "interrupted" or meta.get("flow_operation") is not None:
            return None
        from garuda.runtime.ownership import owner_liveness

        try:
            phase, _reference = records.current_phase()
            owner = phase["owner"]
            if owner_liveness({key: owner[key] for key in ("pid", "identity", "pgid")}) is not False:
                # The process that ran the phase is still alive (an in-process
                # caller): never rerun beside it; keep the read-only refusal.
                return None
            return records.saved_request(meta)
        except (StorageError, OSError, ValueError) as exc:
            raise engine.FlowStopped(
                "flow.verification_reconciliation_required",
                "the original check request of the interrupted flow is missing or changed; "
                "checks are never replayed without it") from exc

    async def _execute(self, name: str, task: str, workspace: str, *,
                       flow_session: str | None = None,
                       starter_record: dict | None = None,
                       checks: tuple[str, ...] | None = None,
                       recovery=None, checked_checkpoint=None,
                       saved_request=None, rerun_checks: bool = False,
                       isolation: str | None = None, crash: dict | None = None,
                       quota_continued: bool = False,
                       follow: dict | None = None,
                       trigger: dict | None = None) -> FlowExecutionResult:
        from garuda.config_sources import SourceCapture
        from garuda.flows.launch import launch_step
        from garuda.flows.quota_recovery import FlowRecovery

        # One spelling of the workspace for the configuration reads, the frozen
        # check sources and the check ceiling, whichever directory runs us (#768).
        workspace = _bound_root(workspace)
        request = permissions = None
        with SourceCapture() as capture:
            if checks is None:
                resolved = load_effective(workspace)
            else:
                self._validate_checks(checks)
                resolved = load_effective(workspace, cli_checks=checks)
        if checks is not None:
            from garuda.core.permissions import PermissionEngine

            permissions = PermissionEngine(mode="smart", workspace_root=workspace)
            request = self._freeze_checks(resolved, workspace, capture.facts(), permissions)
            if saved_request is not None and request is not None:
                permissions, request = self._original_check_authority(
                    resolved, workspace, capture.facts(), permissions, request, saved_request)
        flows = packaged.available(resolved)
        if name not in flows:
            raise engine.FlowStopped("flow.unknown", f"no flow named {name!r} "
                                     f"(have: {', '.join(sorted(flows))})")
        flow, source = flows[name]
        if saved_request is not None:
            # A checked flow resumes with the packaged definition it started
            # with, even after a Garuda upgrade changed that flow (#818).
            flow = packaged.recorded(name, flow, source, saved_request.get("flow"))
        missing = packaged.missing_roles(flow, resolved)
        if missing:
            raise engine.FlowStopped(
                "flow.missing_roles", f"flow {name} needs the roles "
                f"{', '.join(packaged.required_roles(flow))}; define "
                f"{', '.join(missing)} in garuda.yaml (`garuda init` proposes them)")
        if request is not None and request.checks:
            import sys

            if sys.platform != "linux":
                raise engine.FlowStopped(
                    "flow.verification_unavailable",
                    "owned flow checks require the Linux supervisor on this host")
        else:
            request = permissions = None
        resumed = flow_session is not None
        mode = isolation if isolation is not None else flow.get("isolation", "shared")
        if mode not in FLOW_ISOLATION:
            raise engine.FlowStopped("flow.isolation_invalid",
                                     f"isolation must be one of {', '.join(FLOW_ISOLATION)}")
        if resumed and isolation is not None:
            raise engine.FlowStopped("flow.isolation_resume",
                                     "a resumed flow keeps the workspace it ran in")
        if not rerun_checks:  # a check phase run again launches no step; its checks ask
            await _refuse_missing_docker(request)

        started_by = trigger if not resumed else self.store.load_meta(flow_session).get("trigger")
        docker_only = isinstance(started_by, dict) and started_by.get("docker_only") is True

        async def execute(path, session, execution, worktree):
            runner = engine.FlowRunner(self.store, path, name, flow, resolved, task=task,
                                       launcher=launch_step, flow_session=session,
                                       starter_record=starter_record,
                                       verification_request=request,
                                       verification_permissions=permissions,
                                       verification_cli_checks=checks if request is not None else None,
                                       configuration_sources=capture.facts(),
                                       execution_workspace=execution, worktree_plan=worktree)
            # A checked flow continued after its in-process quota wait: its prompts
            # carry the quota note or brief, as a quota recovery continuation's do.
            runner.quota_continued = quota_continued
            runner.infra_waiter = self._infra_waiter
            runner.on_started = self.on_started
            runner.trigger_record = trigger
            if follow is not None and not resumed:
                runner.flow_follow = {"origin": follow["origin"], "round": follow["round"]}
                runner.follow_feedback = follow["feedback"]
            if recovery is not None:
                runner.quota_recovery = recovery
            elif not resumed:
                candidate = FlowRecovery(self.store)
                if candidate.records.settings().get("enabled") is True:
                    if request is not None or any("parallel" in step or "delegate" in step
                                                  or "signoff" in step or step.get("retries")
                                                  or "on_result" in step or "check" in step
                                                  or "orchestrate" in step
                                                  for step in flow["steps"]):
                        # A branching flow (#1054, or with a check step, #1138) says so,
                        # and so does a flow with an orchestrate step (#1234); every
                        # other flow keeps today's text.
                        branching = any("on_result" in step or "check" in step
                                        for step in flow["steps"])
                        runner.quota_recovery_status = {"state": "unsupported", "reason":
                            "quota recovery does not support orchestrate steps yet"
                            if any("orchestrate" in step for step in flow["steps"]) else
                            "quota recovery does not support protected/check-enabled, parallel, "
                            + ("delegate, retrying or branching flows" if branching
                               else "delegate, signoff or retrying flows"
                               if any("signoff" in step for step in flow["steps"])
                               else "delegate or retrying flows")}
                    else:
                        runner.quota_recovery = candidate
            if docker_only:  # a fork's pull request (#1280), on a resume too
                from garuda.flows.docker_only import require_docker

                await asyncio.to_thread(require_docker, runner, request)
            if rerun_checks:
                if request is None:
                    raise engine.FlowStopped("flow.verification_reconciliation_required",
                                             "the interrupted flow's checks are no longer selected")
                return await runner.rerun_checks()
            return await runner.run(resume=resumed, checked_checkpoint=checked_checkpoint,
                                    **({"crash": crash} if crash is not None else {}))

        if resumed:
            execution, worktree = _recorded_worktree(self.store.load_meta(flow_session))
            path = execution["path"] if execution is not None else workspace
            result = await execute(path, flow_session, execution, worktree)
        elif mode == "shared":
            result = await execute(workspace, None, None, None)
        else:
            result = await self._execute_in_worktree(workspace, resolved, execute)
        meta = self.store.load_meta(result.flow_session)
        return FlowExecutionResult(result, meta.get("review"), meta.get("state"))

    async def _execute_in_worktree(self, workspace: str, resolved, execute):
        """Run a new flow in its own worktree from the checkout's HEAD.

        The starter machinery selects it (`run_workspace`): a worktree the
        flow never admitted is discarded; an admitted one is kept for
        `garuda sessions merge` and `garuda flow rollback`.
        """
        from garuda.agents.run_workspace import run_workspace
        from garuda.flows import checkpoints
        from garuda.workspace.worktrees import WorktreeError

        keep_days = (resolved.config.get("sessions") or {}).get("keep_days")
        try:
            await engine._settled_sync(checkpoints.prune_expired, workspace, keep_days)
        except (OSError, checkpoints.CheckpointError):
            pass  # pruning old refs never blocks a new flow
        flow_session = str(uuid.uuid4())
        try:
            async with run_workspace(self.store, workspace, flow_session, "worktree") as selected:
                path, worktree, identity = selected
                path = _bound_root(path)
                execution = {"source": workspace, "path": path, "identity": identity}
                worktree = {**worktree, "worktree": path}
                return await execute(path, flow_session, execution, worktree)
        except WorktreeError as exc:
            raise engine.FlowStopped(exc.code, str(exc)) from exc


async def _refuse_missing_docker(request) -> None:
    """Refuse a flow whose ``mode: docker`` checks cannot run, before any step does.

    Otherwise every step would run (and spend quota) only for the check phase
    to find Docker or the image missing. Each check still asks again when it
    runs: Docker can go away during the flow.
    """
    from garuda.core.acceptance import DEFAULT_CHECK_IMAGE, docker_checks_refusal

    images = [check.image or DEFAULT_CHECK_IMAGE for check in
              (request.checks if request is not None else ()) if check.mode == "docker"]
    if images:
        refused = await asyncio.to_thread(docker_checks_refusal, images)
        if refused is not None:
            raise engine.FlowStopped(*refused)


def _refuse_beside_waiter(meta: dict) -> None:
    """Refuse a resume while another process waits to continue this flow itself."""
    from garuda.flows import checked_quota, infra_wait

    waiting = infra_wait.live_waiter(meta)
    if waiting is not None:
        import datetime as _dt

        at = waiting.get("resume_at")
        when = (_dt.datetime.fromtimestamp(at, _dt.timezone.utc).isoformat(timespec="seconds")
                if isinstance(at, (int, float)) else "its next try")
        raise engine.FlowStopped(
            infra_wait.STOP,
            f"process {waiting['owner'].get('pid')} is waiting out an infrastructure failure "
            f"and runs the step again at {when}; stop that process to resume it now",
            step=waiting.get("step") if isinstance(waiting.get("step"), str) else None)
    waiter = checked_quota.live_waiter(meta)
    if waiter is None:
        return
    from garuda.acp.protocol import reset_time_text

    reset = waiter.get("reset_at")
    when = reset_time_text(int(reset)) if type(reset) is int else "its reset"
    raise engine.FlowStopped(
        checked_quota.QUOTA_STOP,
        f"process {waiter['owner'].get('pid')} is waiting for the usage limit to reset at "
        f"{when} and continues this flow then; stop that process to resume it now",
        step=waiter.get("step") if isinstance(waiter.get("step"), str) else None)


def _refuse_unsettled_checked(store, flow_session: str, meta: dict) -> None:
    """Say why a checked flow stopped before its check phase cannot resume (#760).

    A settled stop (``stopped`` with its checkpoint) resumes. A flow still
    recorded ``running`` needs its dead owner recovered first; one that was
    interrupted or killed with a launched step that never settled has no
    provable check evidence for that attempt, so it is never resumed.
    """
    state = meta.get("flow_state")
    if state == "running":
        raise engine.FlowStopped(
            "flow.recovery_required",
            f"checked flow {flow_session} is still recorded running; if its process was "
            f"killed, run `garuda runtime recover --session {flow_session}` first, which proves "
            f"its processes gone and releases the workspace, then `garuda flow resume {flow_session}`")
    if state not in {"interrupted", "quarantined"}:
        return
    pending = engine.unsettled_attempts(store, flow_session)
    if not pending:
        return
    step, attempt = pending[0]
    name = (meta.get("flow") or {}).get("name") or "NAME"
    raise engine.FlowStopped(
        "flow.interrupted_unsettled",
        f"checked flow {flow_session} was {state} while step {step} (attempt {attempt}) was "
        "running and that attempt never settled, so its check evidence cannot be proved; "
        "checks are never replayed past it. Next: inspect the workspace (`git status`) and "
        f"start a new flow: `garuda flow run {name} --check ...`", step=step)

