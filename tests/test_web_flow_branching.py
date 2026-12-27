"""Dashboard starts of flows that route on step results (#1207 part 3).

With ``approvals.owned_shapes: true`` (and ``flows: {branching: true}``) the owned
flow gateway starts and resumes a flow whose steps use ``on_result``: the authority
binds the setting into the envelope's digest, and the engine runs every visit as an
owned worker whose closure is bound to the operation's admitted workspace. With the
setting off the preview blocker, the envelope and its digest are exactly today's; a
flow with a check step keeps today's blocker whatever the setting.

The gateway tests run the real HTTP routes, gateway, flow service and engine with a
scripted owned launcher that publishes the closures a real worker would.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.flows import branching, engine
from garuda.flows.engine import StepResult
from tests.test_web_flow_delegate import _gateway, linux
from tests.test_web_flow_delegate import claude_cli as claude_cli  # noqa: F401 - fixture
from tests.test_web_flow_delegate import dashboard as dashboard  # noqa: F401 - fixture
from tests.test_web_flow_starts import _body, _call, _start_body, _status

FLOW = "loop"
RESUME = "/api/scenarios/resume"
INPUTS = {"flow": FLOW, "goal": "go"}
ROUTES = [{"id": "build", "role": "coder", "outputs": ["patch"]},
          {"id": "test", "role": "tester", "inputs": ["patch"], "outputs": ["notes"],
           "on_result": {"flow.step_failed": "fix"}, "max_hops": 2},
          {"id": "fix", "role": "coder", "outputs": ["patch"], "on_result": {"done": "test"}}]
CHECK_STEP = [{"id": "build", "role": "coder", "outputs": ["patch"]},
              {"id": "test", "check": {"run": "true"}}]


def _blocker(kinds):
    """``on_result`` alone names the setting that admits it; none admits a check step."""
    run = f"`garuda flow run {FLOW}` from a terminal without checks."
    admitted = kinds == "on_result"
    return {"code": branching.UNSUPPORTED_STOP,
            "message": (f"Flow {FLOW} routes on step results ({kinds}), which a dashboard "
                        f"start does not run {'unless approvals.owned_shapes is true' if admitted else 'yet'}"
                        ": owned evidence and resume assume steps run in list order."),
            "fix": (f"Set approvals.owned_shapes: true in your user garuda.yaml, or run {run}"
                    if admitted else f"Run {run}"),
            "level": "error"}


@pytest.fixture(autouse=True)
def branching_on():
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "flows:\n  branching: true\n  check_steps: true\n")


def _config(*, flag=True, checks=False, steps=None):
    config = {"version": 1,
              "roles": {"coder": {"harness": "claude", "permissions": "smart"},
                        "tester": {"harness": "native", "model_id": "t/1",
                                   "permissions": "readonly"}},
              "flows": {FLOW: {"steps": steps or ROUTES}}}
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


def _closure(launch, session, *, outcome="exited"):
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    return {"version": 1, "request_digest": "a" * 64, "session_id": session,
            "parent_id": launch.flow_session, "step_id": launch.step_id,
            "attempt": launch.attempt,
            "workspace_identity": _identity(launch.capability.workspace),
            "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
            "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                        "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}


def _ok(kind):
    async def answer(launch, session):
        return StepResult(session, True, _block(kind, f"{launch.step_id} {launch.attempt}"),
                          _closure(launch, session))
    return answer


async def _failed(launch, session):
    return StepResult(session, False, "", _closure(launch, session), error="the tests failed")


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


class Owned:
    """A scripted owned launcher: ``table[(step_id, attempt)]`` or ``table[step_id]``."""

    def __init__(self, table):
        self.table = table
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        session = str(uuid.uuid4())
        answer = self.table.get((launch.step_id, launch.attempt)) or self.table[launch.step_id]
        return await answer(launch, session)

    def ran(self):
        return [(launch.step_id, launch.attempt) for launch in self.launches]


def _table(extra=None):
    return {"build": _ok("patch"), ("test", 1): _failed, "test": _ok("notes"),
            "fix": _ok("patch"), **(extra or {})}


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
                if r["code"] == branching.UNSUPPORTED_STOP] == [_blocker("on_result")]
    assert absent["authority"]["digest"] == off["authority"]["digest"]
    assert absent["authority"]["diagnostics"] == off["authority"]["diagnostics"]


async def test_with_the_setting_on_the_preview_admits_an_on_result_flow(dashboard):
    ctx = dashboard
    _write(_config(flag=False))
    off = await _preview(ctx)
    _write(_config())
    preview = await _preview(ctx)
    authority = preview["authority"]
    assert authority["can_start"], authority["diagnostics"]
    assert branching.UNSUPPORTED_STOP not in {r["code"] for r in authority["diagnostics"]}
    assert authority["envelope"]["flow"]["owned_shapes"] is True
    assert authority["digest"] != off["authority"]["digest"]
    # The estimate counts every hop: three steps, 1 + 2 passes.
    assert preview["plan"]["limits"]["max_role_invocations"] == 9
    # Turning the setting off after the preview changes the authority: the start refuses.
    _write(_config(flag=False))
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "starter.preview_changed"


@pytest.mark.parametrize("flag", [None, False, True])
async def test_a_check_step_keeps_its_blocker_whatever_the_setting(dashboard, flag):
    ctx = dashboard
    _write(_config(flag=flag, steps=CHECK_STEP))
    authority = (await _preview(ctx))["authority"]
    assert authority["can_start"] is False
    # The setting is bound whenever it is on (review fix); the blocker never changes.
    assert ("owned_shapes" in authority["envelope"]["flow"]) is (flag is True)
    assert [r for r in authority["diagnostics"] if r["code"] == branching.UNSUPPORTED_STOP] == [
        _blocker("on_result or a check step")]


@linux
async def test_with_the_setting_on_the_engine_still_refuses_a_check_step(dashboard):
    from garuda.core.sessions import SessionStore
    from garuda.flows.engine import FlowRunner, FlowStopped

    ctx = dashboard
    _write(_config(steps=CHECK_STEP))
    resolved = gy.load_effective(ctx.workspaces[0])
    launcher = Owned({})

    async def admitted(*_args):
        raise AssertionError("never admitted")

    runner = FlowRunner(SessionStore(), ctx.workspaces[0], FLOW, resolved.config["flows"][FLOW],
                        resolved, task="go", launcher=launcher, on_admitted=admitted,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(ctx.workspaces[0])})
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    # Admitted by the setting: only the check step refuses.
    assert runner.owned_shapes is True
    assert str(stopped.value) == (f"{branching.UNSUPPORTED_STOP}: "
                                  f"{branching.CHECK_UNSUPPORTED_MESSAGE}")
    assert launcher.launches == []


# --- a dashboard start runs every visit as an owned worker --------------------------------------


@linux
@pytest.mark.parametrize("checked", [False, True])
async def test_a_dashboard_branching_start_completes_with_every_closure_bound(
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
    assert launcher.ran() == [("build", 1), ("test", 1), ("fix", 1), ("test", 2)]
    assert _journal(ctx.store, flow_id) == _pairs(*launcher.ran())
    workspace = _identity(ctx.workspaces[0])
    for row in engine.receipts(ctx.store, flow_id):
        assert row["closure"]["attempt"] == row["attempt"]
        assert row["closure"]["workspace_identity"] == workspace
        assert ("evidence_boundary" in row) is checked
    assert meta["flow_branch"]["hops"] == {"test": 1, "fix": 1}


async def _stopped_mid_fix(ctx, monkeypatch, *, checked=False):
    started = asyncio.Event()
    launcher = Owned(_table({("fix", 1): _held(started)}))
    _install(monkeypatch, launcher)
    _write(_config(checks=checked))
    operation_id, response = await _start(ctx, await _preview(ctx))
    assert response.status in {201, 202}, _body(response)
    await asyncio.wait_for(started.wait(), 30)
    await asyncio.sleep(.2)
    old = ctx.flow_starts
    await old.aclose()  # the dashboard stops: its running operations are cancelled
    projection = await old.status(operation_id)
    ctx.flow_starts = _gateway(ctx)
    return launcher, projection


@linux
@pytest.mark.parametrize("checked", [False, True])
async def test_stopping_the_dashboard_mid_visit_and_owned_resume_continues_the_path(
        dashboard, monkeypatch, checked):
    ctx = dashboard
    launcher, projection = await _stopped_mid_fix(ctx, monkeypatch, checked=checked)
    assert projection["status"] == "terminal" and projection["outcome"] == "stopped", projection
    flow_id = projection["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_stop"]["code"] == engine.INTERRUPTED_STOP
    assert engine.unsettled_attempts(ctx.store, flow_id) == []
    assert meta["flow_branch"]["hops"] == {"test": 1}
    assert meta["flow_branch"]["next"] == {"step": "fix", "attempt": 2}

    resume_id = str(uuid.uuid4())
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": resume_id, "session_id": flow_id})
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, resume_id, {"terminal", "quarantined", "uncertain"}, timeout=120)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    assert done["session_id"] == flow_id
    meta = ctx.store.load_meta(flow_id)
    if checked:
        assert meta["state"]["verification"]["status"] == "passed"
    assert launcher.ran() == [("build", 1), ("test", 1), ("fix", 1), ("fix", 2), ("test", 2)]
    assert _journal(ctx.store, flow_id) == _pairs(*launcher.ran())
    assert meta["flow_branch"]["hops"] == {"test": 1, "fix": 1}
    assert [(row["step"], row["attempt"], row["result"], row["to"])
            for row in meta["flow_branch"]["path"]] == [
        ("build", 1, "done", "test"), ("test", 1, "flow.step_failed", "fix"),
        ("fix", 1, engine.INTERRUPTED_STOP, None), ("fix", 2, "done", "test"),
        ("test", 2, "done", None)]


@linux
async def test_an_owned_resume_refuses_once_the_setting_is_off(dashboard, monkeypatch):
    ctx = dashboard
    launcher, projection = await _stopped_mid_fix(ctx, monkeypatch)
    flow_id = projection["session_id"]
    _write(_config(flag=False))
    ran = len(launcher.launches)
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "flow.resume_definition_changed"
    assert len(launcher.launches) == ran
    assert ctx.store.load_meta(flow_id)["flow_state"] == "stopped"
