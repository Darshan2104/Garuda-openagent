"""Shared Linux-owned native and ACP execution for callers retaining a parent lease."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from garuda.config_sources import SourceCapture, SourceFact, record_digest
from garuda.runtime.capacity import CapacityPolicy
from garuda.runtime.process_supervision import CleanupUncertain, LinuxProcessSupervisor, ProcessRequest
from garuda.runtime.role_control import RoleControl
from garuda.runtime.role_request import encode_document, freeze_acp, freeze_native, freeze_role


@dataclass(frozen=True)
class OwnedRoleRequest:
    """Already resolved role values. The JSON contains no lease authority."""

    workspace: str
    capacity_key: str
    payload: str
    session_id: str
    timeout: float = 3600
    # Immutable configuration only; the parent validates editable task inputs
    # once under its lease before the first step.
    sources: tuple[SourceFact, ...] = ()
    capacity_policy: CapacityPolicy | None = None

    @property
    def digest(self):
        return hashlib.sha256(encode_document({"payload": self.payload, "sources": [asdict(source) for source in self.sources], "capacity": asdict(self.capacity_policy) if self.capacity_policy else None}).encode()).hexdigest()


#: The supervisor's process timeout for a step without a deadline.
DEFAULT_TIMEOUT = 3600
#: How long past its own deadline a step's worker may take to stop cleanly (#828).
DEADLINE_MARGIN = 600


def owned_timeout(limits) -> float:
    """The supervisor's backstop for one owned step (#828).

    The worker enforces the step's deadline itself and exits with a typed
    result; the supervisor only kills a worker that has not stopped by
    deadline + :data:`DEADLINE_MARGIN`. Without a deadline it is unchanged.
    """
    deadline = getattr(limits, "deadline_sec", None)
    return deadline + DEADLINE_MARGIN if deadline else DEFAULT_TIMEOUT


class StepBackstopExceeded(CleanupUncertain):
    """The supervisor's backstop timeout killed an owned step's worker.

    Still :class:`CleanupUncertain`, so the step is quarantined exactly as
    before; ``stop`` is the reason a flow records (``flow_stop``) so that
    ``flow show`` says why, and what to set, instead of a bare quarantine.
    """

    CODE = "flow.step_backstop"

    def __init__(self, step: str, timeout: float, deadline: float | None):
        if deadline:
            message = (f"the step's worker did not stop within {DEADLINE_MARGIN} s of its "
                       f"{deadline:g} s deadline (limits.deadline_min); the supervisor's "
                       f"{timeout:g} s backstop killed it")
        else:
            message = (f"the step ran past the supervisor's {timeout:g} s backstop for a checked "
                       "step without a deadline and was killed; a checked step that may run "
                       "longer than that must set limits.deadline_min")
        super().__init__(message)
        self.stop = {"code": self.CODE, "step": step, "message": f"{self.CODE}: {message}"}


class StepInterrupted(asyncio.CancelledError):
    """A cancelled owned step whose worker tree and confinement are proved closed (#760).

    Still a cancellation everywhere; ``result`` carries the bound closure of
    the interrupted attempt (outcome ``cancelled``) so a checked flow can
    record it as a settled, resumable stop.
    """

    def __init__(self, result):
        super().__init__("owned role step interrupted")
        self.result = result


def prepare_owned_step(launch, *, timeout=None) -> OwnedRoleRequest:
    """Resolve an owned step's request; nothing is started here.

    A role refusal raised here (``flow.workspace_changed``,
    ``workspace.readonly_unenforced``, ``flow.authority_changed``, ...) is marked
    ``harness_closed``: no worker or harness process exists, so a flow settles
    the attempt with a receipt instead of leaving its intent unsettled.
    """
    from garuda.model.config import ConfigError
    from garuda.runtime.roles import RoleRefused

    try:
        return _prepare_admitted(launch, timeout=timeout)
    except RoleRefused as exc:
        exc.harness_closed = True  # refused before any worker was started
        raise
    except ConfigError as exc:
        if getattr(launch, "copy_of", None) is None:
            raise
        # A native orchestrate session its configuration refuses fails alone (#1238), here
        # too (#1247): nothing was started.
        from garuda.flows.orchestrate_native import START_REFUSED, refused_message

        refused = RoleRefused(START_REFUSED, refused_message(exc))
        refused.harness_closed = True
        raise refused from exc


def _prepare_admitted(launch, *, timeout) -> OwnedRoleRequest:
    if timeout is None:
        timeout = owned_timeout(getattr(launch, "limits", None))
    with SourceCapture() as capture:
        if launch.role_plan is not None and launch.role_plan.agent_spec is not None:
            for source in launch.role_plan.agent_spec.resolved().chain:
                if source.path is not None:
                    record_digest(source.path, source.digest)
        request = _prepare_owned_step(launch, timeout=timeout)
        facts = {fact.path: fact for fact in capture.facts()}
        for admitted in launch.authority_sources:
            if admitted.path in facts and admitted.digest != facts[admitted.path].digest:
                from garuda.runtime.roles import RoleRefused

                raise RoleRefused("flow.authority_changed", "role preparation read a different admitted source")
            facts[admitted.path] = admitted
        return replace(request, sources=tuple(facts[path] for path in sorted(facts)))


def _prepare_owned_step(launch, *, timeout) -> OwnedRoleRequest:
    from garuda.agents import role_agent
    from garuda.agents.setup import plan_agent_run, prepare_runtime_catalog
    from garuda.core.sessions import SessionStore
    from garuda.runtime import roles

    workspace = os.path.realpath(launch.workspace)
    authority_workspace = launch.authority_workspace or workspace
    info = os.stat(workspace)
    identity = [info.st_dev, info.st_ino]
    delegate = bool(getattr(launch, "delegate_session", False))
    session_identity = None
    if delegate:
        # An owned delegate session (#1172) runs in its scratch directory, but its
        # request and closure are bound to the workspace its capability lends (for a
        # dashboard flow, the operation's admitted workspace): a scratch directory
        # has no admitted identity. The scratch's own identity is bound beside it.
        session_identity = identity
        lent = os.stat(os.path.realpath(launch.capability.workspace))
        identity = [lent.st_dev, lent.st_ino]
    if launch.workspace_identity is not None and identity != launch.workspace_identity:
        raise roles.RoleRefused(
            "flow.workspace_changed",
            "the admitted workspace identity changed before owned role preparation")
    role = launch.role_plan
    if (
        role is not None and role.kind == "acp"
        and roles.acp_permission(role, no_edits=launch.no_edits) == "readonly"
    ):
        from garuda.workspace.confined_acp import Confinement

        if Confinement.from_config(role.harness) is None:
            raise roles.RoleRefused("workspace.readonly_unenforced", "this harness has no confinement image configured")
        role = replace(role, permissions="readonly")
    store = launch.store or SessionStore()
    session_id = str(uuid.uuid4())
    payload = {"version": 1, "workspace": workspace, "workspace_identity": identity, "prompt": launch.prompt,
               "session_id": session_id, "sessions_root": str(store.root.resolve()),
               "role": freeze_role(role), "no_edits": launch.no_edits,
               "external_approvals": launch.external_approvals,
               "flow": {"flow_session": launch.flow_session, "step": launch.step_id,
                        "attempt": launch.attempt}}
    if getattr(launch, "limits", None) is not None:  # absent: the request as before (#828)
        payload["limits"] = launch.limits.record()
    if getattr(launch, "turns", None) is not None:  # an ACP step's repair turn / turn loop
        payload["turns"] = launch.turns
    if getattr(launch, "status_path", None) is not None:  # its live status file (#856)
        payload["status_path"] = launch.status_path
    if delegate:
        # An owned delegate session (#1172): it runs in its scratch directory, not the
        # workspace its capability lends, with the delegate's approved tool kinds.
        payload["delegate_session"] = True
        payload["session_workspace_identity"] = session_identity
        if getattr(launch, "operation_id", None) is not None:
            payload["operation_id"] = launch.operation_id
        if launch.approve_kinds:
            payload["approve_kinds"] = list(launch.approve_kinds)
        if getattr(launch, "copy_of", None) is not None:
            # A native orchestrate session (#1247): whose MCP grants cover its copy.
            payload["copy_of"] = os.path.realpath(launch.copy_of)
        if getattr(launch, "lead_reply", None) is not None:
            payload["lead_reply"] = launch.lead_reply
        if getattr(launch, "confine", None) is not None:
            # Locked to its own copy (#1183): its harness runs under this confinement.
            payload["confine"] = launch.confine
    if launch.worktree_plan is not None:
        from garuda.interfaces.session_service import plan_meta

        payload["workspace_plan"] = plan_meta(launch.worktree_plan)
        payload["workspace_owner"] = launch.flow_session
    if role is not None and role.kind == "acp":
        catalog = launch.runtime_catalog or prepare_runtime_catalog(workspace)
        manifest = freeze_acp(catalog, role.runtime_id)
        payload.update(kind="acp", manifest=manifest)
        capacity_key = manifest["runtime_id"]
    else:
        native = plan_agent_run(
            role_agent.native_spec(role, authority_workspace) if role and role.profile else "build",
            workspace=authority_workspace, model=role.model_id if role else None,
            permission_mode="readonly" if launch.no_edits else (role.permissions if role else None),
            reasoning_effort=role.effort if role else None,
            **({"copy_of": payload["copy_of"]} if "copy_of" in payload else {}))
        if getattr(launch, "reply_ends_turn", False):
            native = replace(native, config=replace(native.config, reply_ends_turn=True))
        frozen = freeze_native(native, copy_of=payload.get("copy_of"))
        frozen["workspace"] = workspace
        payload.update(kind="native", native=frozen)
        capacity_key = "native"
    return OwnedRoleRequest(workspace, capacity_key, encode_document(payload), session_id, timeout,
                            capacity_policy=CapacityPolicy.resolve(capacity_key))


async def execute_owned_role(request: OwnedRoleRequest, capability, *, approval=None):
    """Return a step only after the actual worker and all descendants are reaped.

    The issued borrowed guard remains parent-owned. Cancellation closes the
    subtree before returning; lost closure, an incomplete normal result, or
    a worker-requested quarantine retains the same parent and child
    reservation. A worker that dies without a result after the subreaper's
    ECHILD receipt is a failed step whose holdings are released (#723).
    """
    from garuda.flows.engine import StepResult
    from garuda.workspace.confined_acp import ConfinementRefused

    payload = json.loads(request.payload)
    if (payload.get("workspace") != request.workspace or payload.get("session_id") != request.session_id
            or request.capacity_key != ("native" if payload.get("kind") == "native"
                                        else payload["manifest"]["runtime_id"])):
        raise ValueError("owned role request binding differs")
    confinement = None
    if payload.get("kind") == "acp" and payload.get("role", {}).get("permissions") == "readonly":
        from garuda.workspace.confined_acp import Confinement
        from garuda.workspace.owned_confinement import DockerRoleOwner

        try:
            confinement = DockerRoleOwner(
                request.workspace, request.session_id,
                Confinement.from_config(payload["role"]["harness"]), payload["manifest"]["command"])
        except ConfinementRefused as exc:
            if not payload.get("delegate_session"):
                raise
            raise _unstarted(exc) from exc
    readonly = confinement is not None or (payload.get("kind") == "native" and payload.get("no_edits") is True
                and payload.get("native", {}).get("config", {}).get("permission_mode") == "readonly")
    flow = payload["flow"]
    session_workspace = _delegate_scratch(payload, request) if payload.get("delegate_session") else None
    if "confine" in payload:
        _check_confinement(payload["confine"], session_workspace)
    if "copy_of" in payload and (session_workspace is None or payload["copy_of"]
                                 != os.path.realpath(capability.workspace)):
        raise ValueError("a session's copy is of the workspace its capability lends")
    control = RoleControl(capability, capability.workspace if session_workspace else request.workspace,
                          request.capacity_key, approval=approval,
                          capacity_policy=request.capacity_policy, readonly=readonly,
                          session_workspace=session_workspace)

    def bound_closure(terminal) -> dict:
        """The closure the parent verifies: this request, step and parent owner, and
        the worker's terminal record."""
        return {"version": 1, "request_digest": request.digest,
                "session_id": request.session_id, "parent_id": flow["flow_session"],
                "step_id": flow["step"], "attempt": flow["attempt"],
                "workspace_identity": payload["workspace_identity"],
                "parent_owner": {key: control.parent_snapshot["lease"][key]
                                 for key in ("pid", "identity", "pgid", "epoch")},
                "process": asdict(terminal),
                # An owned delegate session (#1172 part 3): its scratch directory and
                # the dashboard operation it ran under, beside the lent workspace.
                **({"session_workspace_identity": payload["session_workspace_identity"],
                    **({"operation_id": payload["operation_id"]}
                       if "operation_id" in payload else {})}
                   if session_workspace else {})}

    expected_child = f"{flow['flow_session']}:{flow['step']}:{flow['attempt']}"
    if flow["flow_session"] != capability._parent.session_id or expected_child != capability.session_id:
        raise ValueError("owned role request belongs to another parent or step")
    from garuda.core.acceptance_work import AcceptanceWorkError, owned_call
    from garuda.runtime.roles import RoleRefused

    async def validate_sources():
        info = os.stat(request.workspace)
        if session_workspace:
            # A delegate session: its scratch directory, and the workspace its
            # capability lends, are both the ones its request was bound to.
            lent = os.stat(capability.workspace)
            if ([info.st_dev, info.st_ino] != payload["session_workspace_identity"]
                    or [lent.st_dev, lent.st_ino] != payload["workspace_identity"]):
                raise ValueError("owned delegate session workspace identity changed")
        elif [info.st_dev, info.st_ino] != payload["workspace_identity"]:
            raise ValueError("owned role workspace identity changed")
        await owned_call("admitted-sources", {"sources": [asdict(source) for source in request.sources]})

    def untrusted_refusal(exc):
        """A source below a folder other users can write to or own (#1230): its own
        stop code and a message naming the folder, not a bare worker error."""
        if str(exc) != "UntrustedAncestor":
            return None
        from garuda.config_sources import (
            UNTRUSTED_SOURCE_STOP,
            untrusted_source_folder,
            untrusted_source_message,
        )

        message = untrusted_source_message(
            untrusted_source_folder([asdict(source) for source in request.sources]))
        refused = RoleRefused(UNTRUSTED_SOURCE_STOP, message)
        refused.message = message
        return refused

    try:
        await control.guard.race(validate_sources())
    except CleanupUncertain:
        await control.guard.stop_heartbeat()
        raise
    except AcceptanceWorkError as exc:
        refused = untrusted_refusal(exc)
        if refused is None:
            raise
        # Refused before the worker started: nothing to close, so the flow
        # settles the attempt with a stopped receipt and records the stop.
        refused.harness_closed = True
        raise refused from exc
    process = await LinuxProcessSupervisor().prepare()
    launch_record = _launch_recorder(payload, request, control)
    launch_record(phase="prepared", supervisor=dict(process.supervisor))
    started = False
    activation_attempted = False
    normal_result = False
    try:
        try:
            endpoint = await control.start(process)
            started = True
            if confinement is not None:
                from garuda.core.sessions import SessionStore

                await control.guard.race(confinement.persist(
                    SessionStore(payload["sessions_root"]), flow["flow_session"], control.parent_snapshot))
                if session_workspace:
                    await control.guard.race(confinement.require_image())
                payload["owned_container"] = await control.guard.race(confinement.prepare())
                payload["owned_docker"] = confinement.docker
                await control.guard.race(validate_sources())
            bootstrap = ("import runpy,sys;sys.path.insert(0,sys.argv[1]);"
                         "runpy.run_module('garuda.runtime.role_worker',run_name='__main__')")
            command = (sys.executable, "-I", "-c", bootstrap, str(Path(__file__).resolve().parents[2]))
            execution = ProcessRequest(command, request.workspace, timeout=request.timeout,
                                       input_data=encode_document({"request": payload, "control": endpoint}),
                                       purpose="role")
            # Recorded before activation: a crash after this point leaves a record
            # whose missing command identity keeps the attempt quarantined.
            launch_record(phase="activating")
            activation_attempted = True
            await control.guard.race(process.activate(execution))
            launch_record(phase="active", command=dict(process.command) if process.command else None)
            control.activated()
            terminal = await control.guard.race(process.wait())
            result = control.result
            if terminal.outcome == "timeout":
                # Quarantined as any incomplete close; the recorded stop says why.
                raise StepBackstopExceeded(flow["step"], request.timeout,
                                           (payload.get("limits") or {}).get("deadline_sec"))
            if terminal.outcome != "exited" or (result is not None and result["session_id"] != request.session_id):
                raise CleanupUncertain("owned role closed without a complete bound result")
            if control.quarantine_requested and (result is None or "refusal" in result):
                # The worker itself asked to retain ownership (its own cleanup was
                # unproved) before it died or refused; that request stands.
                raise CleanupUncertain("owned role requested quarantine and closed without a complete result")
            # A worker that died without reporting (killed, crashed, lost its
            # channel) is a failed step, not unproved cleanup: process.wait()
            # returned only on the subreaper's ECHILD receipt, so nothing in its
            # tree can still write. Daemon-held confinement is closed below as on
            # any other exit (#723).
            # A settled policy refusal does not undo proved process closure. Reject
            # changed configuration, but release this closed child's capacity after
            # any separately owned daemon resources have also been removed below.
            try:
                await control.guard.race(validate_sources())
            except AcceptanceWorkError as exc:
                # This domain refusal arrives only after the source helper itself
                # has proved closure. CleanupUncertain must retain quarantine.
                normal_result = True
                # Still flow.authority_changed when a source's folder became untrusted
                # during the step (#1230): the authority the attempt was admitted
                # with changed mid-flow. Only the message names the folder.
                untrusted = untrusted_refusal(exc)
                message = "owned role configuration changed during execution"
                if untrusted is not None:
                    message = f"{message}: {untrusted.message}"
                refused = RoleRefused("flow.authority_changed", message)
                # The worker tree is proved closed: the refusal carries the attempt's
                # bound closure so the flow settles it with a receipt (the closing
                # below still runs; a failure there replaces this refusal).
                closure = bound_closure(terminal)
                if confinement is not None:
                    closure["confinement"] = await confinement.close()
                refused.harness_closed = True
                refused.result = StepResult(
                    request.session_id, False, "", closure=closure, error=str(refused),
                    refusal={"code": refused.code,
                             "message": message})
                raise refused from exc
            normal_result = True
            closure = bound_closure(terminal)
            if confinement is not None:
                closure["confinement"] = await confinement.close()
            if result is None:
                return StepResult(request.session_id, False, "", closure=closure,
                                  error=f"the role worker exited without a result (exit code {terminal.exit_code})")
            if "refusal" in result:
                # A typed role refusal (#738): a failed step with proved closure, whose
                # stop keeps the role's own code instead of a result-less exit.
                refusal = result["refusal"]
                return StepResult(result["session_id"], False, "", closure=closure,
                                  error=f"{refusal['code']}: {refusal['message']}", refusal=dict(refusal))
            failure = result.get("failure") or {}
            return StepResult(result["session_id"], bool(result["success"] and terminal.exit_code == 0),
                              result["output"], closure=closure,
                              error=failure.get("detail") or "",
                              error_code=failure.get("code") or "",
                              stop_reason=failure.get("stop_reason"),
                              liveness=failure.get("liveness") if payload.get("limits") else None,
                              turns=result.get("turns") if payload.get("turns") else None,
                              **({"native_end": native["end"], "reply": native["reply"]}
                                 if (native := result.get("native")) and "copy_of" in payload
                                 else {}))
        except asyncio.CancelledError:
            await process.close()
            # Local closure and the separate Docker cleanup below must both settle;
            # no successful result is claimed for cancellation.
            normal_result = process.result is not None
            raise
        finally:
            control.activated()
            try:
                await process.close()
            finally:
                try:
                    if confinement is not None:
                        try:
                            await confinement.close()
                        except BaseException:
                            normal_result = False
                            if started:
                                await control.guard.stop_heartbeat()
                            raise
                finally:
                    if started:
                        no_child = (not activation_attempted and process.result is not None
                                    and process.result.command is None)
                        await control.close(closed=(normal_result or no_child) and process.result is not None)
    except ConfinementRefused as exc:
        # Raised only while the container is prepared, and only after the closing above
        # proved every container absent (it raises CleanupUncertain otherwise). An
        # orchestrate session (#1253) then fails alone, as one refused before it started.
        if session_workspace and _never_activated(started, activation_attempted, control, process):
            raise _unstarted(exc) from exc
        raise
    except asyncio.CancelledError as exc:
        if (session_workspace and confinement is not None and confinement.creations_answered()
                and _never_activated(started, activation_attempted, control, process)):
            await confinement.close()  # the settled evidence: raises when it is unproved
            exc.nothing_started = True
            raise
        # Cancelled (SIGTERM/Ctrl-C of a checked flow, #760) after the whole
        # subtree and any confinement closed above: report the proved closure
        # so the parent can settle the attempt instead of losing it.
        if (not started or not activation_attempted or control.quarantine_requested
                or process.result is None or process.result.command is None
                or process.result.outcome not in {"cancelled", "exited"}):
            raise
        terminal = process.result
        closure = bound_closure(terminal)
        if confinement is not None:
            closure["confinement"] = await confinement.close()  # the settled evidence
        raise StepInterrupted(StepResult(
            request.session_id, False, "", closure=closure,
            error="the step was interrupted before it finished")) from exc


def _never_activated(started, activation_attempted, control, process) -> bool:
    """Whether a session's worker was never started and its supervisor is proved closed."""
    return bool(started and not activation_attempted and not control.quarantine_requested
                and process.result is not None and process.result.command is None)


def _unstarted(exc):
    """A confinement refusal of a session whose worker never started, with nothing left of it."""
    from garuda.runtime.roles import RoleRefused

    refused = RoleRefused(exc.code, exc.message)
    refused.harness_closed = True
    return refused


def _delegate_scratch(payload, request) -> str:
    """An owned delegate session's directory (#1172): only its own scratch directory,
    ``<flow>/delegate/<step>-<attempt>/<label>`` for the launch ``<step>:<label>``
    of that attempt, or, for an editing step's session, its own copy
    ``<flow>/copies/<32 hex>/work`` that the attempt's progress file records for that
    session; never the workspace its capability lends nor another of the flow's
    directories (its receipts, evidence or another session's directory)."""
    from garuda.core.sessions import SessionStore

    native = payload.get("kind") == "native"
    if "workspace_plan" in payload or (
            # A native orchestrate session (#1247) runs in its recorded copy, never locked to
            # it; a read-only one under Garuda's readonly rules.
            ("copy_of" not in payload or "confine" in payload
             or type(payload.get("no_edits")) is not bool) if native else
            (payload.get("kind") != "acp" or payload.get("no_edits") is not False
             or "copy_of" in payload or "lead_reply" in payload)):
        raise ValueError("an owned delegate session is an ACP session without no-edits, or a "
                         "native one in a copy, and has no worktree")
    identity = payload.get("session_workspace_identity")
    if (not isinstance(identity, list) or len(identity) != 2
            or any(type(value) is not int or value < 0 for value in identity)
            or not isinstance(payload.get("operation_id", ""), str)):
        raise ValueError("an owned delegate session request is not bound to its scratch directory")
    flow_root = Path(os.path.realpath(
        SessionStore(payload["sessions_root"]).session_dir(payload["flow"]["flow_session"]) / "flow"))
    scratch = Path(os.path.realpath(request.workspace))
    step, _, label = str(payload["flow"].get("step") or "").rpartition(":")
    attempt = payload["flow"].get("attempt")
    expected = (flow_root / "delegate" / f"{step}-{attempt}" / label
                if step and label and type(attempt) is int else None)
    if expected is not None and (scratch != expected or native):  # a native one: a copy only
        if "confine" in payload:
            # Locked to copies (#1183): the request's own confinement names the copy
            # Garuda made for it; the progress file is not read, so nothing written
            # there (or padded into it) can refuse a sibling's launch.
            expected = _confined_copy(flow_root, scratch, payload["confine"])
        else:
            expected = _delegate_copy(flow_root, scratch, step, label, attempt)
    if expected is None or scratch != expected or not scratch.is_dir():
        raise ValueError("an owned delegate session runs only in its own scratch directory "
                         "inside its flow's private directory")
    return str(scratch)


def _confined_copy(flow_root: Path, scratch: Path, spec):
    """A confined editing session's copy, ``<flow>/copies/<name>/work``, when its
    confinement names that copy's holder; else None."""
    import re as _re

    from garuda.runtime import copy_confinement

    copies = flow_root / "copies"
    holder = scratch.parent
    if (scratch.name != "work" or holder.parent != copies
            or not _re.fullmatch(r"[0-9a-f]{32}", holder.name)
            or not copy_confinement.valid_spec(spec, str(holder))):
        return None
    return copies / holder.name / "work"


def _check_confinement(spec, session_workspace) -> None:
    """A confined session (#1183) is an editing session whose confinement names its own
    holder (``<flow>/copies/<name>``, the parent of its copy); else ValueError."""
    from garuda.runtime import copy_confinement

    work = Path(session_workspace) if session_workspace else None
    if (work is None or work.name != "work" or work.parent.parent.name != "copies"
            or not copy_confinement.valid_spec(spec, str(work.parent))):
        raise ValueError("an owned delegate session's confinement does not name its own copy")


def _delegate_copy(flow_root: Path, scratch: Path, step: str, label: str, attempt: int):
    """An editing step's session copy, ``<flow>/copies/<name>/work``, when the attempt's
    progress file records ``<name>`` as that session's copy; else None."""
    import re as _re

    copies = flow_root / "copies"
    if (scratch.name != "work" or scratch.parent.parent != copies
            or not _re.fullmatch(r"[0-9a-f]{32}", scratch.parent.name)):
        return None
    progress = flow_root / "progress" / f"{step}-{attempt}.delegate.jsonl"
    try:
        with open(progress, "rb") as handle:
            raw = handle.read(16 * 1024 * 1024 + 1)
    except OSError:
        return None
    if len(raw) > 16 * 1024 * 1024:
        return None
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("event") == "copy" and row.get("label") == label
                and row.get("attempt") == attempt and row.get("dir") == scratch.parent.name):
            return copies / scratch.parent.name / "work"
    return None


def _launch_recorder(payload, request, control):
    """Write the attempt's launch record (:mod:`garuda.flows.launches`) as it advances.

    It names the step session, the subreaper supervisor, the worker command and
    the parent lease owner with their start identities: what a ``flow resume``
    after a hard crash of the parent needs to prove the attempt's tree gone.
    Best effort; a record that could not be written only proves nothing.
    """
    import datetime as _dt

    from garuda.core.sessions import SessionStore
    from garuda.flows import launches
    from garuda.runtime.ownership import host_identity

    flow = payload["flow"]
    try:
        flow_dir = SessionStore(payload["sessions_root"]).session_dir(flow["flow_session"]) / "flow"
    except (OSError, ValueError):
        return lambda **_fields: False
    base = {"session_id": request.session_id, "backend": "linux-subreaper",
            "host": host_identity(),
            "started_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "parent_owner": {key: control.parent_snapshot["lease"][key]
                             for key in ("pid", "identity", "pgid", "epoch")}}

    def record(**fields):
        return launches.write(flow_dir, flow["step"], flow["attempt"], {**base, **fields})

    return record


async def launch_owned_step(launch):
    """Flow adapter for the owned role facade; public verification is enabled separately."""
    request = prepare_owned_step(launch)
    return await execute_owned_role(
        request, launch.capability, approval=launch.approval_handler)
