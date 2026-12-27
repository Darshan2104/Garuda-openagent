"""Dashboard starts of flows with parallel groups (#1207 part 2: ``approvals.owned_shapes``).

With ``approvals.owned_shapes: true`` the owned flow gateway starts (and resumes) a
flow with a parallel group: the authority scopes each member as a no-edits role and
binds the setting into the envelope's digest; the engine runs each member as an owned
worker whose closure is bound to the operation's admitted workspace. With the setting
off the preview blocker, the envelope and its digest are exactly today's.

The gateway tests run the real HTTP routes, gateway, flow service and engine with a
scripted owned launcher that publishes the closures a real worker would.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from garuda.interfaces.web import DashboardConfig, build_context
from tests.test_web_flow_delegate import _gateway, linux
from tests.test_web_flow_delegate import claude_cli as claude_cli  # noqa: F401 - fixture
from tests.test_web_flow_delegate import dashboard as dashboard  # noqa: F401 - fixture
from tests.test_web_flow_starts import PORT, TOKEN, _body, _call, _start_body, _status

FLOW = "grouped"
RESUME = "/api/scenarios/resume"
INPUTS = {"flow": FLOW, "goal": "go"}
MEMBERS = ["qa", "second"]
REVIEW = "verdict: approve\nfindings:\n- [minor] could be shorter"
OLD_BLOCKER = {
    "code": "starter.parallel_ownership_unavailable",
    "message": (f"Step group is a parallel group, which a dashboard start runs only "
                f"with approvals.owned_shapes: true: {engine.PARALLEL_OWNED_REASON}."),
    "fix": ("Set approvals.owned_shapes: true in your user garuda.yaml, run "
            f"`garuda flow run {FLOW}` from a terminal, or make the step sequential."),
    "level": "error"}
OLD_ENGINE = (f"flow.parallel_verification_unavailable: {engine.PARALLEL_OWNED_REASON}; "
              f"run `garuda flow run {FLOW}` from a terminal without --check, or set "
              "approvals.owned_shapes: true in your user garuda.yaml and start the flow again")


def _config(*, flag=True, checks=False):
    config = {"version": 1,
              "roles": {"qa": {"harness": "native", "model_id": "q/1", "permissions": "readonly"},
                        "second": {"harness": "native", "model_id": "s/1",
                                   "permissions": "readonly"},
                        "coder": {"harness": "claude", "permissions": "smart"}},
              "flows": {FLOW: {"steps": [
                  {"id": "group", "parallel": list(MEMBERS), "outputs": ["review"]},
                  {"id": "build", "role": "coder", "inputs": ["review"]}]}}}
    if flag is not None:
        config["approvals"] = {"owned_shapes": flag}
    if checks:
        config["checks"] = [{"run": "true"}]
    return config


def _write(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def _closure(launch, session, *, outcome="exited", **override):
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    closure = {"version": 1, "request_digest": "a" * 64, "session_id": session,
               "parent_id": launch.flow_session, "step_id": launch.step_id,
               "attempt": launch.attempt,
               "workspace_identity": _identity(launch.capability.workspace),
               "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
               "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                           "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}
    closure.update(override)
    return closure


def _ok(kind=None, **override):
    async def answer(launch, session):
        return StepResult(session, True, _block(kind, REVIEW) if kind else "done",
                          _closure(launch, session, **override))
    return answer


class Owned:
    """A scripted owned launcher: ``table[(step_id, attempt)]`` or ``table[step_id]`` is an
    async ``(launch, session) -> StepResult``; it records every launch."""

    def __init__(self, table):
        self.table = table
        self.launches = []
        self.returned = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        session = str(uuid.uuid4())
        answer = self.table.get((launch.step_id, launch.attempt)) or self.table[launch.step_id]
        result = await answer(launch, session)
        self.returned.append((launch.step_id, launch.attempt))
        return result

    def ran(self):
        return [(launch.step_id, launch.attempt) for launch in self.launches]


def _table(extra=None):
    return {"group:qa": _ok("review"), "group:second": _ok("review"), "build": _ok(),
            **(extra or {})}


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


def _journal(store, flow_id):
    return [(e["event"], e["step"], e["attempt"]) for e in engine.journal(store, flow_id)]


def _pairs(*attempts):
    return [entry for step, attempt in attempts
            for entry in (("intent", step, attempt), ("receipt", step, attempt))]


async def _preview(ctx):
    response = await _call(ctx, "/api/scenarios/preview", method="POST", body={
        "starter_id": "run-flow", "workspace": 0, "inputs": INPUTS})
    assert response.status == 200, _body(response)
    return _body(response)


async def _start(ctx, preview):
    operation_id = str(uuid.uuid4())
    response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start_body(
        preview, operation_id, starter="run-flow", inputs=INPUTS))
    return operation_id, response


# --- the authority ------------------------------------------------------------------------------


async def test_with_the_setting_off_the_blocker_and_digest_are_unchanged(dashboard):
    ctx = dashboard
    previews = []
    for flag in (None, False):
        _write(_config(flag=flag))
        previews.append(await _preview(ctx))
    absent, off = previews
    for preview in previews:
        authority = preview["authority"]
        assert authority["can_start"] is False
        assert "owned_shapes" not in authority["envelope"]["flow"]
        assert [r for r in authority["diagnostics"]
                if r["code"] == OLD_BLOCKER["code"]] == [OLD_BLOCKER]
        # The members are scoped with their own write policy, as before.
        assert [(s["role"], s["no_edits"]) for s in authority["envelope"]["flow"]["steps"]
                if s["id"] == "group"] == [("qa", False), ("second", False)]
    assert absent["authority"]["digest"] == off["authority"]["digest"]
    assert absent["authority"]["diagnostics"] == off["authority"]["diagnostics"]


async def test_with_the_setting_on_the_preview_admits_a_group(dashboard):
    ctx = dashboard
    _write(_config(flag=False))
    off = await _preview(ctx)
    _write(_config())
    preview = await _preview(ctx)
    authority = preview["authority"]
    assert authority["can_start"], authority["diagnostics"]
    assert OLD_BLOCKER["code"] not in {r["code"] for r in authority["diagnostics"]}
    envelope = authority["envelope"]["flow"]
    assert envelope["owned_shapes"] is True
    assert [(s["id"], s["role"], s["no_edits"]) for s in envelope["steps"]] == [
        ("group", "qa", True), ("group", "second", True), ("build", "coder", False)]
    assert authority["digest"] != off["authority"]["digest"]
    row = _body(await _call(ctx, f"/api/flows/{FLOW}"))["flow"]
    assert OLD_BLOCKER["code"] not in {r["code"] for r in row["start"]["reasons"]}
    # Turning the setting off after the preview changes the authority: the start refuses.
    _write(_config(flag=False))
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "starter.preview_changed"


async def test_a_read_only_dashboard_names_the_shape_only_while_the_setting_is_off(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = build_context(DashboardConfig(port=PORT, token=TOKEN, allow_run=False,
                                        sessions_dir=SessionStore().root, workspaces=(workspace,)))
    _write(_config(flag=False))
    off = _body(await _call(ctx, f"/api/flows/{FLOW}"))["flow"]["start"]["reasons"]
    assert OLD_BLOCKER["code"] in {r["code"] for r in off}
    _write(_config())
    on = _body(await _call(ctx, f"/api/flows/{FLOW}"))["flow"]["start"]["reasons"]
    assert [r["code"] for r in on] == ["dashboard.read_only"]


@pytest.mark.parametrize("owned", ["background", "quota-recovery"])
async def test_background_and_quota_recovery_still_refuse_with_the_setting_on(tmp_path, owned):
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(_config())
    resolved = gy.load_effective(repo)
    launcher = Owned({})

    async def admitted(*_args):
        raise AssertionError("never admitted")

    class Admission:
        def validate(self):
            raise AssertionError("never validated")

    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(repo)},
                        on_admitted=admitted,
                        background_admission=Admission() if owned == "background" else None)
    if owned == "quota-recovery":
        runner.quota_recovery = object()
    runner.owned_shapes = runner._owned_shapes_admitted(resume=False)
    assert runner.owned_shapes is False and runner.require_owned
    with pytest.raises(FlowStopped) as stopped:
        await runner._run_group(runner.steps[0], [], attempt=1, lease=None)
    assert str(stopped.value) == OLD_ENGINE and stopped.value.step == "group"
    assert launcher.launches == []


# --- a dashboard start runs every member as an owned worker -------------------------------------


@linux
@pytest.mark.parametrize("checked", [False, True])
async def test_a_dashboard_group_start_completes_with_every_closure_bound(
        dashboard, monkeypatch, checked):
    ctx = dashboard
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write(_config(checks=checked))
    preview = await _preview(ctx)
    assert preview["authority"]["can_start"], preview["authority"]["diagnostics"]
    operation_id, response = await _start(ctx, preview)
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, operation_id, {"terminal", "quarantined", "uncertain"}, timeout=120)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "completed" and meta["flow_owned_shapes"] is True
    if checked:
        assert meta["state"]["verification"]["status"] == "passed"
    workspace = _identity(ctx.workspaces[0])
    members = [launch for launch in launcher.launches if launch.step_id.startswith("group:")]
    assert sorted(launch.step_id for launch in members) == ["group:qa", "group:second"]
    for launch in members:
        assert launch.no_edits and launch.approval_handler is None
        assert launch.workspace_identity == workspace
        assert launch.capability.revoked
    assert _journal(ctx.store, flow_id) == _pairs(("group", 1), ("build", 1))
    group = next(r for r in engine.receipts(ctx.store, flow_id) if r["step"] == "group")
    assert sorted(c["label"] for c in group["closures"]) == MEMBERS
    assert {c["closure"]["workspace_identity"] == workspace for c in group["closures"]} == {True}
    assert ("evidence_boundary" in group) is checked


@linux
async def test_a_member_closure_bound_to_another_workspace_quarantines_the_flow(
        dashboard, monkeypatch):
    ctx = dashboard
    launcher = Owned(_table({"group:second": _ok("review", workspace_identity=[1, 2])}))
    _install(monkeypatch, launcher)
    _write(_config())
    operation_id, response = await _start(ctx, await _preview(ctx))
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, operation_id, {"terminal", "quarantined", "uncertain"}, timeout=120)
    assert done["status"] == "quarantined", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "quarantined"
    assert meta["flow_stop"]["code"] == "flow.cleanup_unproved"
    assert _journal(ctx.store, flow_id) == [("intent", "group", 1)]
    ran = len(launcher.launches)
    resume = await _call(ctx, RESUME, method="POST",
                         body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert resume.status == 409, _body(resume)
    assert len(launcher.launches) == ran


def _held(started):
    from garuda.runtime.owned_role import StepInterrupted

    async def worker(launch, session):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise StepInterrupted(StepResult(session, False, "", _closure(
                launch, session, outcome="cancelled"), error="interrupted")) from None
        raise AssertionError("never reached")

    return worker


async def _stopped_mid_group(ctx, monkeypatch, *, checked=False):
    started = asyncio.Event()
    launcher = Owned(_table({("group:second", 1): _held(started)}))
    _install(monkeypatch, launcher)
    _write(_config(checks=checked))
    operation_id, response = await _start(ctx, await _preview(ctx))
    assert response.status in {201, 202}, _body(response)
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(3000):  # until the other member returned (and its closure recorded)
        if ("group:qa", 1) in launcher.returned:
            break
        await asyncio.sleep(.01)
    assert ("group:qa", 1) in launcher.returned
    await asyncio.sleep(.2)
    old = ctx.flow_starts
    await old.aclose()  # the dashboard stops: its running operations are cancelled
    projection = await old.status(operation_id)
    ctx.flow_starts = _gateway(ctx)
    return launcher, projection


@linux
@pytest.mark.parametrize("checked", [False, True])
async def test_stopping_the_dashboard_mid_group_settles_and_owned_resume_completes(
        dashboard, monkeypatch, checked):
    ctx = dashboard
    launcher, projection = await _stopped_mid_group(ctx, monkeypatch, checked=checked)
    assert projection["status"] == "terminal" and projection["outcome"] == "stopped", projection
    flow_id = projection["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_stop"]["code"] == engine.INTERRUPTED_STOP
    assert RESUME in meta["flow_stop"]["message"]
    assert engine.unsettled_attempts(ctx.store, flow_id) == []
    (first,) = engine.receipts(ctx.store, flow_id)
    assert [c["label"] for c in first["closures"] if c.get("interrupted")] == ["second"]
    assert ("evidence_boundary" in first) is checked

    resume_id = str(uuid.uuid4())
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": resume_id, "session_id": flow_id})
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, resume_id, {"terminal", "quarantined", "uncertain"}, timeout=120)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    meta = ctx.store.load_meta(flow_id)
    if checked:
        assert meta["state"]["verification"]["status"] == "passed"
    assert sorted(launcher.ran()[2:4]) == [("group:qa", 2), ("group:second", 2)]
    assert launcher.ran()[4:] == [("build", 1)]
    assert _journal(ctx.store, flow_id) == _pairs(("group", 1), ("group", 2), ("build", 1))


@linux
async def test_an_owned_resume_refuses_once_the_setting_is_off(dashboard, monkeypatch):
    ctx = dashboard
    launcher, projection = await _stopped_mid_group(ctx, monkeypatch)
    flow_id = projection["session_id"]
    _write(_config(flag=False))
    ran = len(launcher.launches)
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "flow.resume_definition_changed"
    assert len(launcher.launches) == ran
    assert ctx.store.load_meta(flow_id)["flow_state"] == "stopped"
