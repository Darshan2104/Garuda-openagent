"""Every launched flow attempt settles with a receipt, or is quarantined naming why.

Owned (checked or dashboard) flows: a refusal the parent raises after the
attempt's intent (``prepare_owned_step``: ``flow.workspace_changed``,
``workspace.readonly_unenforced``, ``flow.authority_changed``; or
``flow.authority_changed`` after the worker tree was proved closed) gets a
``stopped`` receipt with the refusal's code, so the flow stops with that reason,
a checked flow keeps exactly two journal entries per attempt and its resume
checkpoint, and a resume runs a new attempt once the change is undone.

Unchecked flows: a failed ACP turn whose ``runtime.close()`` raised is
quarantined at once (``flow.cleanup_unproved``) with a receipt naming the
failure and the unproved cleanup; with a clean close it is a failed receipt as
before.
"""

from __future__ import annotations

import sys
import uuid

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.flows.engine import StepResult
from garuda.runtime.roles import RoleRefused
from garuda.workspace.lease import LeaseStore
from tests.test_checked_flow_prestart import _holdings_free, _run, _shim, _stopped
from tests.test_checked_flow_prestart import harness as harness  # noqa: F401 - fixture
from tests.test_owned_retries import RESUME, _attempts, _block, _closure, _flow, _start
from tests.test_run_flow_starter import _write_config
from tests.test_run_flow_starter import write_context as write_context  # noqa: F401 - fixture
from tests.test_web_flow_starts import _body, _call, _status

linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flows require Linux")

ONE = "version: 1\nroles:\n  gone: {harness: fakeout}\nflows:\n  one:\n    steps:\n    - {id: only, role: gone}\n"


def _events(store, flow_id):
    return [(e["event"], e["attempt"]) for e in engine.journal(store, flow_id)]


# --- checked flows: the real owned worker on the fake ACP agent ---------------------------


@linux
@pytest.mark.parametrize("code", [*sorted(engine.PARENT_REFUSALS), "role.model_unavailable"])
def test_a_checked_attempt_refused_before_its_worker_starts_settles_and_resumes(
    harness, monkeypatch, capsys, code
):
    from garuda.runtime import owned_role

    workspace, bin_dir = harness
    _shim(bin_dir / "out-shim", "success")
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ONE)
    prepare = owned_role._prepare_owned_step
    refusals = []

    def refuse_once(launch, **kw):
        if not refusals:
            refusals.append(launch.attempt)
            raise RoleRefused(code, "changed under the flow (test)")
        return prepare(launch, **kw)

    monkeypatch.setattr(owned_role, "_prepare_owned_step", refuse_once)
    rc, out = _run(
        monkeypatch, capsys, "run", "one", "-t", "say hi", "--workspace", str(workspace), "--check", "true"
    )

    assert rc == 3, out
    stopped = _stopped(out)
    assert stopped["state"] == "stopped" and stopped["code"] == code, out
    flow_id = stopped["flow_session"]
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "stopped" and meta["flow_stop"]["code"] == code
    assert isinstance(meta["flow_resume_checkpoint"], dict)
    (receipt,) = engine.receipts(store, flow_id)
    assert receipt["status"] == "stopped" and receipt["success"] is False
    assert receipt["session_id"] is None and receipt["started_at"] is None
    assert receipt["stop"]["code"] == code and receipt["stop"]["refused"] is True
    assert "changed under the flow" in receipt["stop"]["message"]
    assert "closure" not in receipt and "evidence_boundary" not in receipt
    assert _events(store, flow_id) == [("intent", 1), ("receipt", 1)]
    assert engine.unsettled_attempts(store, flow_id) == []
    _holdings_free(workspace, "fakeout")

    # Nothing changed any more: the resume runs a new attempt under the original
    # check, and the evidence still covers every attempt.
    rc, out = _run(monkeypatch, capsys, "resume", flow_id)
    assert rc == 0, out
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["state"]["verification"] == {"status": "passed", "authority": "user-request"}
    assert [(r["step"], r["attempt"], r["status"]) for r in engine.receipts(store, flow_id)] == [
        ("only", 1, "stopped"),
        ("only", 2, "done"),
    ]
    assert _events(store, flow_id) == [("intent", 1), ("receipt", 1), ("intent", 2), ("receipt", 2)]
    _holdings_free(workspace, "fakeout")


@linux
def test_a_checked_attempt_whose_configuration_changed_while_it_ran_settles(harness, monkeypatch, capsys):
    """flow.authority_changed after the worker tree closed: a settled receipt with
    its closure and evidence; resume refuses until the configuration is restored."""
    from garuda.runtime.role_control import RoleControl

    workspace, bin_dir = harness
    _shim(bin_dir / "out-shim", "success")
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ONE)
    activated = RoleControl.activated
    edits = []

    def edit_config_while_running(control):
        if not edits:
            edits.append(True)
            gy.user_path().write_text(ONE + "# edited while the step ran\n")
        return activated(control)

    monkeypatch.setattr(RoleControl, "activated", edit_config_while_running)
    rc, out = _run(
        monkeypatch, capsys, "run", "one", "-t", "say hi", "--workspace", str(workspace), "--check", "true"
    )

    assert rc == 3, out
    stopped = _stopped(out)
    assert stopped["code"] == "flow.authority_changed", out
    flow_id = stopped["flow_session"]
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "stopped"
    assert isinstance(meta["flow_resume_checkpoint"], dict)
    (receipt,) = engine.receipts(store, flow_id)
    assert receipt["status"] == "stopped" and receipt["stop"]["code"] == "flow.authority_changed"
    assert receipt["stop"]["refused"] is True
    assert isinstance(receipt["session_id"], str)
    assert receipt["closure"]["process"]["outcome"] == "exited"
    assert receipt["evidence_boundary"]["boundary_digest"]
    assert _events(store, flow_id) == [("intent", 1), ("receipt", 1)]
    _holdings_free(workspace, "fakeout")

    # The configuration still differs: the resume refuses before any attempt.
    rc, out = _run(monkeypatch, capsys, "resume", flow_id)
    assert rc != 0, out
    assert "garuda.yaml" in out, out
    assert _events(store, flow_id) == [("intent", 1), ("receipt", 1)]
    # Restored: the resume runs the step as a new attempt and the check passes.
    gy.user_path().write_text(ONE)
    rc, out = _run(monkeypatch, capsys, "resume", flow_id)
    assert rc == 0, out
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["state"]["verification"] == {"status": "passed", "authority": "user-request"}
    assert _events(store, flow_id) == [("intent", 1), ("receipt", 1), ("intent", 2), ("receipt", 2)]


# --- dashboard-owned flows without checks: the engine's contract with its launcher --------


@linux
async def test_a_dashboard_attempt_refused_before_its_worker_starts_settles(write_context, monkeypatch):
    ctx = write_context
    _write_config(flows={"retry": _flow(retries=0)}, agent="owned-flow")
    workspace = ctx.allowed_workspaces[0]
    refuse = True
    launches = []

    async def launch_step(launch):
        launches.append(launch)
        if refuse:
            exc = RoleRefused("workspace.readonly_unenforced", "no confinement image (test)")
            exc.harness_closed = True  # as prepare_owned_step marks it: nothing started
            raise exc
        session = str(uuid.uuid4())
        return StepResult(session, True, _block("plan", "p"), _closure(launch, session, workspace))

    monkeypatch.setattr("garuda.flows.launch.launch_step", launch_step)
    _preview, terminal = await _start(ctx)
    assert terminal["status"] == "terminal" and terminal["outcome"] == "stopped", terminal
    session = terminal["session_id"]
    meta = ctx.store.load_meta(session)
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == "workspace.readonly_unenforced"
    assert _attempts(ctx, session) == [("plan", 1, "stopped", "workspace.readonly_unenforced")]
    assert _events(ctx.store, session) == [("intent", 1), ("receipt", 1)]

    refuse = False
    operation = str(uuid.uuid4())
    response = await _call(
        ctx, RESUME, method="POST", body={"operation_id": operation, "session_id": session}
    )
    assert response.status in {201, 202}, _body(response)
    resumed = await _status(ctx, operation, {"terminal", "refused", "uncertain"})
    assert resumed["outcome"] == "completed", resumed
    assert [launch.attempt for launch in launches] == [1, 2]
    assert _events(ctx.store, session) == [("intent", 1), ("receipt", 1), ("intent", 2), ("receipt", 2)]


@linux
async def test_a_dashboard_attempt_refused_after_its_worker_closed_keeps_its_closure(
    write_context, monkeypatch
):
    ctx = write_context
    _write_config(flows={"retry": _flow(retries=2)}, agent="owned-flow")
    workspace = ctx.allowed_workspaces[0]
    launches = []

    async def launch_step(launch):
        launches.append(launch)
        session = str(uuid.uuid4())
        exc = RoleRefused("flow.authority_changed", "owned role configuration changed (test)")
        exc.harness_closed = True
        exc.result = StepResult(
            session,
            False,
            "",
            _closure(launch, session, workspace),
            error=str(exc),
            refusal={"code": exc.code, "message": "changed"},
        )
        raise exc

    monkeypatch.setattr("garuda.flows.launch.launch_step", launch_step)
    _preview, terminal = await _start(ctx)
    assert terminal["outcome"] == "stopped", terminal
    session = terminal["session_id"]
    assert ctx.store.load_meta(session)["flow_stop"]["code"] == "flow.authority_changed"
    (receipt,) = engine.receipts(ctx.store, session)
    assert receipt["status"] == "stopped" and receipt["stop"]["refused"] is True
    assert receipt["closure"]["attempt"] == 1 and isinstance(receipt["session_id"], str)
    # A settled refusal is never retried, whatever the step's retries.
    assert [launch.attempt for launch in launches] == [1]
    assert _events(ctx.store, session) == [("intent", 1), ("receipt", 1)]


@linux
async def test_a_dashboard_refusal_without_proof_is_quarantined_with_a_receipt(write_context, monkeypatch):
    ctx = write_context
    _write_config(flows={"retry": _flow(retries=2)}, agent="owned-flow")

    async def launch_step(launch):
        raise RoleRefused("flow.authority_changed", "nobody proved the worker closed (test)")

    monkeypatch.setattr("garuda.flows.launch.launch_step", launch_step)
    _preview, terminal = await _start(ctx)
    assert terminal["status"] == "quarantined", terminal
    session = terminal["session_id"]
    meta = ctx.store.load_meta(session)
    assert meta["flow_state"] == "quarantined"
    assert meta["flow_stop"]["code"] == "flow.cleanup_unproved"
    (receipt,) = engine.receipts(ctx.store, session)
    assert receipt["status"] == "quarantined"
    assert receipt["start_refusal"]["code"] == "flow.authority_changed"
    # Quarantined, never resumed.
    with pytest.raises(engine.FlowStopped) as refused:
        engine.owned_resume_check(ctx.store, session, meta)
    assert refused.value.code == "flow.quarantined"


# --- dashboard-owned flows without checks: a settled refusal resumes ----------------------
#
# A flow without checks that stopped on a settled refusal (the role's own code, or a
# PARENT_REFUSALS code outside RESUMABLE_CHECKED_STOPS) resumes from the dashboard as a
# checked flow in the same state does: proved from the step's settled receipt, never from
# its stop code alone.


async def _resume_completes(ctx, session, launches, refusal):
    from garuda.core.read_model import dashboard_operation, resume_check

    meta = ctx.store.load_meta(session)
    assert meta["flow_state"] == "stopped"
    assert engine.owned_resume_check(ctx.store, session, meta) is None
    # Proved from the step's receipt: a stop recorded without its `refused` mark
    # (an older Garuda) resumes too.
    unmarked = dict(meta, flow_stop={k: v for k, v in meta["flow_stop"].items() if k != "refused"})
    assert engine.owned_resume_check(ctx.store, session, unmarked) is None
    assert meta["flow_stop"]["refused"] is True
    assert resume_check(ctx.store, session, meta)["available"] is True
    assert dashboard_operation(meta)["resumable_stop"] is True
    # The stop code alone never makes a flow resumable: a recorded stop that is not
    # the stopped step's settled refusal is refused.
    forged = dict(meta, flow_stop={**meta["flow_stop"], "code": "role.other_refusal"})
    with pytest.raises(engine.FlowStopped) as refused:
        engine.owned_resume_check(ctx.store, session, forged)
    assert refused.value.code == "flow.stop_not_resumable"

    refusal.clear()
    operation = str(uuid.uuid4())
    response = await _call(ctx, RESUME, method="POST", body={"operation_id": operation, "session_id": session})
    assert response.status in {201, 202}, _body(response)
    resumed = await _status(ctx, operation, {"terminal", "refused", "uncertain"})
    assert resumed["outcome"] == "completed", resumed
    assert [launch.attempt for launch in launches] == [1, 2]
    assert [row[:3] for row in _attempts(ctx, session)] == [("plan", 1, "stopped"), ("plan", 2, "done")]
    assert _events(ctx.store, session) == [("intent", 1), ("receipt", 1), ("intent", 2), ("receipt", 2)]
    meta = ctx.store.load_meta(session)
    assert meta["flow_state"] == "completed" and meta["flow_stop"] is None


@linux
@pytest.mark.parametrize("code", ["flow.workspace_changed", "flow.authority_changed",
                                  "flow.source_folder_untrusted", "role.model_unavailable"])
async def test_a_dashboard_flow_without_checks_resumes_an_unstarted_refusal(write_context, monkeypatch, code):
    ctx = write_context
    _write_config(flows={"retry": _flow(retries=0)}, agent="owned-flow")
    workspace = ctx.allowed_workspaces[0]
    refusal = [code]
    launches = []

    async def launch_step(launch):
        launches.append(launch)
        if refusal:
            exc = RoleRefused(code, "refused before its worker started (test)")
            exc.harness_closed = True  # as prepare_owned_step marks it: nothing started
            raise exc
        session = str(uuid.uuid4())
        return StepResult(session, True, _block("plan", "p"), _closure(launch, session, workspace))

    monkeypatch.setattr("garuda.flows.launch.launch_step", launch_step)
    _preview, terminal = await _start(ctx)
    assert terminal["outcome"] == "stopped", terminal
    session = terminal["session_id"]
    assert ctx.store.load_meta(session)["flow_stop"]["code"] == code
    (receipt,) = engine.receipts(ctx.store, session)
    assert receipt["session_id"] is None and receipt["started_at"] is None
    assert receipt["stop"]["code"] == code and receipt["stop"]["refused"] is True
    await _resume_completes(ctx, session, launches, refusal)


@linux
async def test_a_dashboard_flow_without_checks_resumes_its_workers_role_refusal(write_context, monkeypatch):
    ctx = write_context
    _write_config(flows={"retry": _flow(retries=2)}, agent="owned-flow")
    workspace = ctx.allowed_workspaces[0]
    refusal = ["role.model_unavailable"]
    launches = []

    async def launch_step(launch):
        launches.append(launch)
        session = str(uuid.uuid4())
        if refusal:
            # The owned worker refused the role and its tree was proved closed.
            return StepResult(session, False, "", _closure(launch, session, workspace),
                              error="model not offered (test)",
                              refusal={"code": refusal[0], "message": "model not offered (test)"})
        return StepResult(session, True, _block("plan", "p"), _closure(launch, session, workspace))

    monkeypatch.setattr("garuda.flows.launch.launch_step", launch_step)
    _preview, terminal = await _start(ctx)
    assert terminal["outcome"] == "stopped", terminal
    session = terminal["session_id"]
    assert ctx.store.load_meta(session)["flow_stop"]["code"] == "role.model_unavailable"
    (receipt,) = engine.receipts(ctx.store, session)
    assert isinstance(receipt["session_id"], str) and receipt["stop"]["refused"] is True
    assert receipt["closure"]["attempt"] == 1
    # A settled refusal is never retried, whatever the step's retries.
    assert [launch.attempt for launch in launches] == [1]
    await _resume_completes(ctx, session, launches, refusal)


# --- unchecked flows: a failed turn whose harness close raised -----------------------------

TWO = (
    "version: 1\nroles:\n  coder: {harness: fakeacp}\n"
    "flows:\n  one:\n    steps:\n      - {id: work, role: coder}\n"
)


@pytest.mark.parametrize("close", ["clean", "failed"])
def test_a_failed_turn_is_quarantined_only_when_its_harness_close_failed(
    tmp_path, monkeypatch, capsys, close
):
    from garuda.acp.adapter import AcpRuntime
    from tests.test_flow_start_refusal import _flow_id
    from tests.test_runtime_cli import _git_workspace, _install_shim, _main, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="remote-error")
    _trusted_settings(tmp_path, monkeypatch)
    repo = _git_workspace(tmp_path)
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(TWO)
    if close == "failed":
        original = AcpRuntime.close

        async def close_then_fail(self):
            await original(self)  # the test's harness is gone; its proof is not
            raise RuntimeError("process group survived (test)")

        monkeypatch.setattr(AcpRuntime, "close", close_then_fail)

    code, out = _main(monkeypatch, capsys, "flow", "run", "one", "-t", "do it", "--workspace", str(repo))
    assert code != 0, out
    flow_id = _flow_id()
    store = SessionStore()
    meta = store.load_meta(flow_id)
    (receipt,) = engine.receipts(store, flow_id)
    assert engine.unsettled_attempts(store, flow_id) == []
    assert LeaseStore().holders_of(repo) == []
    if close == "clean":
        # Unchanged: a failed, settled attempt that a resume runs again.
        assert _events(store, flow_id) == [("intent", 1), ("receipt", 1)]
        assert meta["flow_state"] == "stopped"
        assert receipt["status"] == "stopped" and receipt["stop"]["code"] == "flow.step_failed"
        return
    assert "flow.cleanup_unproved" in out, out
    assert meta["flow_state"] == "quarantined"
    assert meta["flow_stop"]["code"] == "flow.cleanup_unproved"
    assert receipt["status"] == "quarantined"
    assert isinstance(receipt["session_id"], str)
    assert receipt["failure"]["message"] and "process group survived" in receipt["cleanup"]["message"]
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code != 0 and "flow.quarantined" in out, out
    assert "process group survived" in out and "process stopped before it settled" not in out, out
    # Quarantined as recover() would (its receipt file, no journal receipt); never replayed.
    assert _events(store, flow_id) == [("intent", 1)]


async def test_run_acp_task_names_a_failed_close_on_a_failed_turn(tmp_path, monkeypatch):
    from garuda.acp.adapter import AcpRuntime
    from garuda.acp.protocol import AcpError
    from garuda.interfaces.runtime_cli import run_acp_task
    from garuda.runtime.roles import RolePlan
    from tests.test_runtime_cli import _git_workspace, _install_shim, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="remote-error")
    _trusted_settings(tmp_path, monkeypatch)
    ws = _git_workspace(tmp_path)
    plan = RolePlan(role="coder", runtime_id="fakeacp", kind="acp")

    with pytest.raises(AcpError) as caught:
        await run_acp_task(
            "x", runtime_id="fakeacp", workspace=str(ws), role_plan=plan, emit=lambda *_a: None
        )
    assert caught.value.close_error is None and caught.value.harness_closed is True

    original = AcpRuntime.close

    async def close_then_fail(self):
        await original(self)
        raise RuntimeError("process group survived")

    monkeypatch.setattr(AcpRuntime, "close", close_then_fail)
    with pytest.raises(AcpError) as caught:
        await run_acp_task(
            "x", runtime_id="fakeacp", workspace=str(ws), role_plan=plan, emit=lambda *_a: None
        )
    assert caught.value.close_error == "RuntimeError: process group survived"
    assert caught.value.harness_closed is False
