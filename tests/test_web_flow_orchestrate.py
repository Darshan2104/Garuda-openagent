"""Dashboard starts of flows with an ``orchestrate`` step (#1242), checked or not.

The owned flow gateway starts, stops and resumes the step: every lead and agent session
is an owned worker in its own copy, bound to the operation's admitted workspace and the
operation itself, and its closure is proved before its reply is read. ``flows.orchestrate``
is all it needs, and it is bound into the start's authority.

The gateway tests run the real HTTP routes, gateway, flow service and engine with a
scripted owned launcher; the last ones kill a real dashboard process whose sessions run
the fake ACP agent under the Linux subreaper.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import combine, engine, orchestrate
from garuda.flows.engine import FlowRunner, FlowStopped
from garuda.interfaces.web import DashboardConfig, build_context
from tests import test_web_flow_delegate_edit as web
from tests.test_flow_delegate_edit import _files
from tests.test_flow_owned_orchestrate import (
    _ran,
    _task_done,
    install_real_agent,
    wait_file,
    wait_sessions_gone,
)
from tests.test_orchestrate_loop import _config as _loop_config
from tests.test_orchestrate_loop import _summary, _task, _tasks
from tests.test_roles import REPO
from tests.test_web_flow_crash_continue import DASHBOARD
from tests.test_web_flow_delegate import claude_cli  # noqa: F401 - autouse: a stub claude CLI
from tests.test_web_flow_delegate_edit import (
    FLOW,
    INPUTS,
    RESUME,
    STEP,
    Owned,
    _body,
    _call,
    _closure,
    _done,
    _edit,
    _gateway,
    _held_worker,
    _install,
    _journal,
    _preview,
    _progress,
    _start,
    _started,
    _write,
)
from tests.test_web_flow_starts import PORT, TOKEN, _http_json

dashboard = web.dashboard  # the fixture
linux = web.linux

TASKS = _tasks(_task("api", "coder", ["src/api"]), _task("web", "tester", ["src/web"]))
CHECK = "test -f src/api/new.py"


@pytest.fixture(autouse=True)
def switched_on():
    _switch(True)


def _switch(on):
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        f"flows:\n  orchestrate: {'true' if on else 'false'}\n")


def _config(*, checks=None, approvals=None):
    smart = {"harness": "claude", "permissions": "smart"}
    config = _loop_config(roles={role: dict(smart) for role in ("boss", "coder", "tester")})
    (step,) = config["flows"].pop("solve")["steps"]
    config["flows"][FLOW] = {"steps": [{**step, "id": STEP}]}
    if checks:
        config["checks"] = [{"run": checks}]
    if approvals:
        config["approvals"] = approvals
    return config


def _table(**extra):
    return {f"{STEP}:lead-1": TASKS, f"{STEP}:lead-2": _summary("both"),
            f"{STEP}:r1-api": _edit(("src/api/a.py", "a = 2\n"), ("src/api/new.py", "n = 1\n")),
            f"{STEP}:r1-web": _edit(("src/web/b.py", "b = 2\n")),
            **{f"{STEP}:{label.replace('_', '-')}": answer for label, answer in extra.items()}}


async def _resume(ctx, flow_id):
    operation_id = str(uuid.uuid4())
    return operation_id, await _call(ctx, RESUME, method="POST", body={
        "operation_id": operation_id, "session_id": flow_id})


async def _stop(ctx, operation_id):
    """The dashboard stops: its running operations are cancelled; a new one takes over."""
    old = ctx.flow_starts
    await old.aclose()
    projection = await old.status(operation_id)
    ctx.flow_starts = _gateway(ctx)
    return projection


# --- admission ------------------------------------------------------------------------------------


async def test_the_authority_scopes_the_roles_and_binds_the_step(dashboard):
    ctx = dashboard
    _write(_config())
    authority = _body(await _preview(ctx))["authority"]
    assert authority["can_start"], authority["diagnostics"]
    flow = authority["envelope"]["flow"]
    assert flow["orchestrate"] is True and "owned_delegate" not in flow
    assert sorted(flow["roles"]) == ["boss", "coder", "tester"]
    assert [(s["role"], s["no_edits"], s["orchestrate"]) for s in flow["steps"]] == [
        ("boss", False, {"part": "lead"}),
        ("coder", False, {"part": "agent coder", "web": False}),
        ("tester", False, {"part": "agent tester", "web": True})]
    row = _body(await _call(ctx, f"/api/flows/{FLOW}"))["flow"]
    assert row["start"]["supported"] is True, row["start"]


async def test_a_role_above_the_dashboards_ceiling_blocks_the_start(dashboard):
    ctx = dashboard
    config = _config()
    config["roles"]["coder"]["permissions"] = "yolo"
    _write(config)
    authority = _body(await _preview(ctx))["authority"]
    assert authority["can_start"] is False and authority["diagnostics"]


async def test_confined_copies_block_the_start_and_the_engine_refuses_too(
        dashboard, monkeypatch):
    from garuda.config import garuda_yaml as gy

    ctx, launcher = dashboard, Owned({})
    _install(monkeypatch, launcher)
    _write(_config(approvals={"confined_copies": True}))
    preview = _body(await _preview(ctx))
    assert orchestrate.UNSUPPORTED_STOP in {
        row["code"] for row in preview["authority"]["diagnostics"]}
    assert "orchestrate" not in preview["authority"]["envelope"]["flow"]
    _operation, response = await _start(ctx, preview)
    assert response.status == 409 and launcher.launches == []
    repo = ctx.workspaces[0]
    resolved = gy.load_effective(repo)
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher, on_admitted=web._never,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": web._identity(repo)})
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP
    assert "approvals.confined_copies" in str(stopped.value) and launcher.launches == []


async def test_the_switch_turned_off_after_the_preview_refuses_the_start(dashboard, monkeypatch):
    ctx, launcher = dashboard, Owned({})
    _install(monkeypatch, launcher)
    _write(_config())
    preview = _body(await _preview(ctx))
    assert preview["authority"]["can_start"]
    _switch(False)
    _operation, response = await _start(ctx, preview)
    assert response.status >= 400, _body(response)
    assert launcher.launches == [] and ctx.store.list_sessions() == []


# --- a run, a stop and a resume --------------------------------------------------------------------


@linux
@pytest.mark.parametrize("checks", [None, CHECK])
async def test_a_dashboard_start_completes_with_every_closure_bound(
        dashboard, monkeypatch, checks):
    ctx, launcher = dashboard, Owned(_table())
    operation_id = await _started(ctx, monkeypatch, launcher, _config(checks=checks))
    done = await _done(ctx, operation_id)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    if checks:
        assert meta["state"]["verification"]["status"] == "passed"
    files = _files(ctx.workspaces[0])
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    for launch in launcher.launches:
        assert launch.operation_id == operation_id and launch.capability.revoked
        assert launch.approval_handler is None
        assert launch.approve_kinds == (("fetch",) if launch.step_id.endswith("r1-web") else ())
    (receipt,) = engine.receipts(ctx.store, flow_id)
    assert sorted(c["label"] for c in receipt["closures"]) == ["lead-1", "lead-2", "r1-api",
                                                               "r1-web"]
    assert {c["closure"]["operation_id"] for c in receipt["closures"]} == {operation_id}
    assert ("evidence_boundary" in receipt) is bool(checks)
    assert _journal(ctx.store, flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1)]


@linux
async def test_a_closure_of_another_operation_quarantines_applying_nothing(
        dashboard, monkeypatch):
    async def other(launch, session):
        return engine.StepResult(session, True, "", _closure(
            launch, session, operation_id=str(uuid.uuid4())))

    ctx, launcher = dashboard, Owned(_table(r1_web=other))
    before = _files(ctx.workspaces[0])
    done = await _done(ctx, await _started(ctx, monkeypatch, launcher, _config()))
    assert done["status"] == "quarantined", done
    assert _files(ctx.workspaces[0]) == before
    assert engine.receipts(ctx.store, done["session_id"]) == []


@linux
@pytest.mark.parametrize("label,checks", [("lead-1", None), ("lead-2", CHECK), ("r1-web", None),
                                          ("r1-web", CHECK)])
async def test_a_stop_settles_and_the_owned_resume_continues(
        dashboard, monkeypatch, label, checks):
    """Stopped while a lead turn or a round runs: only what had not finished runs again."""
    ctx, started = dashboard, asyncio.Event()
    launcher, before = Owned(_table(**{label: _held_worker(started)})), _files(ctx.workspaces[0])
    operation_id = await _started(ctx, monkeypatch, launcher, _config(checks=checks))
    await asyncio.wait_for(started.wait(), 30)
    flow_id = launcher.launches[0].flow_session
    if label == "r1-web":
        end = time.monotonic() + 30
        while not _task_done("r1-api")(_progress(ctx.store, flow_id)):
            assert time.monotonic() < end
            await asyncio.sleep(.02)
    projection = await _stop(ctx, operation_id)
    assert projection["status"] == "terminal" and projection["outcome"] == "stopped", projection
    stop = ctx.store.load_meta(flow_id)["flow_stop"]
    assert stop["code"] == engine.INTERRUPTED_STOP and RESUME in stop["message"]
    assert _files(ctx.workspaces[0]) == before

    launcher.table[f"{STEP}:{label}"] = _table()[f"{STEP}:{label}"]
    ran = len(launcher.launches)
    resume_id, response = await _resume(ctx, flow_id)
    assert response.status in {201, 202}, _body(response)
    done = await _done(ctx, resume_id)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    again = [step.partition(":")[2] for step in launcher.ids()[ran:]]
    assert sorted(again) == {"lead-1": ["lead-1", "lead-2", "r1-api", "r1-web"],
                             "lead-2": ["lead-2"], "r1-web": ["lead-2", "r1-web"]}[label]
    assert {launch.operation_id for launch in launcher.launches[ran:]} == {resume_id}
    files = _files(ctx.workspaces[0])
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    if checks:
        assert ctx.store.load_meta(flow_id)["state"]["verification"]["status"] == "passed"


@linux
async def test_a_stop_during_the_final_apply_is_never_replayed(dashboard, monkeypatch):
    ctx, real = dashboard, combine.apply_combination
    workspace, running, reached = ctx.workspaces[0], asyncio.get_running_loop(), asyncio.Event()

    def slow(destination, *args, **kw):
        if Path(destination).resolve() == Path(workspace).resolve():
            running.call_soon_threadsafe(reached.set)
            time.sleep(.3)
        return real(destination, *args, **kw)

    monkeypatch.setattr(combine, "apply_combination", slow)
    launcher = Owned(_table())
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    await asyncio.wait_for(reached.wait(), 60)
    projection = await _stop(ctx, operation_id)
    flow_id = projection["session_id"]
    assert _files(workspace)["src/api/new.py"] == "n = 1\n"
    assert engine.receipts(ctx.store, flow_id) == []
    ran = len(launcher.launches)
    _operation, response = await _resume(ctx, flow_id)
    assert response.status == 409, _body(response)
    assert len(launcher.launches) == ran
    assert [r["status"] for r in _progress(ctx.store, flow_id) if r["event"] == "combine"] == [
        "applying"]


@linux
async def test_the_switch_turned_off_refuses_the_owned_resume(dashboard, monkeypatch):
    ctx, started = dashboard, asyncio.Event()
    launcher = Owned(_table(lead_2=_held_worker(started)))
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    await asyncio.wait_for(started.wait(), 30)
    projection = await _stop(ctx, operation_id)
    _switch(False)
    ran = len(launcher.launches)
    resume_id, response = await _resume(ctx, projection["session_id"])
    if response.status in {201, 202}:
        assert (await _done(ctx, resume_id))["outcome"] != "completed"
    assert len(launcher.launches) == ran


@linux
async def test_a_workspace_replaced_before_the_apply_stops_with_nothing_applied(
        dashboard, monkeypatch):
    ctx = dashboard
    real = FlowRunner._validate_operation_workspace
    proved = orchestrate._Orchestration._final_combination
    replaced = []

    def final(self):
        out = proved(self)
        replaced.append(True)
        return out

    def validate(self):
        if replaced:
            raise FlowStopped("flow.workspace_changed", "the admitted workspace identity changed")
        return real(self)

    monkeypatch.setattr(orchestrate._Orchestration, "_final_combination", final)
    monkeypatch.setattr(FlowRunner, "_validate_operation_workspace", validate)
    before = _files(ctx.workspaces[0])
    done = await _done(ctx, await _started(ctx, monkeypatch, Owned(_table()), _config()))
    assert done["outcome"] == "stopped", done
    (receipt,) = engine.receipts(ctx.store, done["session_id"])
    assert receipt["stop"]["code"] == "flow.workspace_changed"
    assert receipt["combine"]["status"] == "not_applied"
    assert _files(ctx.workspaces[0]) == before


# --- a real dashboard killed hard ------------------------------------------------------------------


@linux
async def test_a_killed_dashboard_continues_reusing_only_proved_work(dashboard, tmp_path):
    ctx = dashboard
    workspace, sessions = ctx.workspaces[0], tmp_path / "sessions"
    (workspace / "docs").mkdir()
    (workspace / "docs/guide.md").write_text("guide\n")
    web._git(workspace, "add", "-A")
    web._git(workspace, "commit", "-qm", "docs")
    root = install_real_agent(tmp_path / "agent", name=FLOW, step=STEP, permissions="smart")
    (root / "hold-docs").touch()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-c", DASHBOARD, str(port), TOKEN, str(sessions), str(workspace)],
        cwd=str(workspace), env=dict(os.environ, PYTHONPATH=str(REPO)),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        base, end = f"http://127.0.0.1:{port}/", time.monotonic() + 60
        while True:
            assert proc.poll() is None and time.monotonic() < end
            try:
                await asyncio.to_thread(_http_json, base, "/api/health")
                break
            except OSError:
                await asyncio.sleep(.2)
        status, preview = await asyncio.to_thread(
            _http_json, base, "/api/scenarios/preview", method="POST",
            body={"starter_id": "run-flow", "workspace": 0, "inputs": INPUTS})
        assert status == 200 and preview["authority"]["can_start"], preview
        status, admitted = await asyncio.to_thread(
            _http_json, base, "/api/scenarios/start", method="POST", body={
                "operation_id": str(uuid.uuid4()), "starter_id": "run-flow", "inputs": INPUTS,
                "workspace": 0, "preview_digest": preview["plan"]["digest"],
                "authority_digest": preview["authority"]["digest"]})
        assert status in {201, 202}, admitted
        await asyncio.to_thread(wait_file, root / "held-docs", proc)
        store = SessionStore(root=sessions)
        flow_id = next(m["session_id"] for m in store.list_sessions(limit=None)
                       if m.get("kind") == "flow")
        end = time.monotonic() + 60
        while not _task_done("r1-api")(_progress(store, flow_id)):
            assert time.monotonic() < end
            await asyncio.sleep(.05)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=30)
    await asyncio.to_thread(wait_sessions_gone, engine.flow_dir(store, flow_id))
    assert _journal(store, flow_id) == [("intent", STEP, 1)]
    (root / "hold-docs").unlink()
    again = build_context(DashboardConfig(
        port=PORT, token=TOKEN, allow_run=True, sessions_dir=sessions,
        workspaces=(workspace,), open_browser=False), loop=asyncio.get_running_loop())
    try:
        resume_id, response = await _resume(again, flow_id)
        assert response.status in {200, 201, 202}, _body(response)
        done = await web._status(again, resume_id, {"terminal", "quarantined", "uncertain"},
                                 timeout=120)
        assert done["outcome"] == "completed", done
    finally:
        await again.flow_starts.aclose()
        await again.live.aclose()
    first, second = engine.receipts(store, flow_id)
    assert first["stop"]["code"] == engine.INTERRUPTED_STOP and first["crash"]["owned"] is True
    assert sorted(c["label"] for c in first["closures"]) == ["lead-1", "r1-api"]
    assert second["status"] == "done" and second["reused"]["tasks"] == 1
    assert _ran(root) == ["api", "docs", "docs", "lead-1", "lead-2"]
    files = _files(workspace)
    assert files["src/api/a.py"] == "a = 2\n" and files["docs/guide.md"] == "new\n"
