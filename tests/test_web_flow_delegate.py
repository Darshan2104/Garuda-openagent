"""Dashboard starts of flows with delegate steps (#1172 part 3: ``mode: research``).

With ``approvals.owned_delegate: true`` in the user ``garuda.yaml``, the owned flow
gateway starts (and resumes) a flow whose ``delegate`` step has ``mode: research``:
each lead, worker and citer session is an owned worker whose closure is bound to the
operation's admitted workspace, its own scratch directory and the operation itself,
and is proved before anything reads its reply. The attempt keeps one intent and one
receipt (with one evidence boundary when the flow is checked). With the setting off
the refusal is exactly today's, at the authority, the Flows page and the engine.

The gateway tests run the real HTTP routes, gateway, flow service and engine with a
scripted owned launcher that publishes the closures a real worker would; the last
test runs a real owned worker and proves what its closure binds.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import crash, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from garuda.interfaces.web import DashboardConfig, build_context
from garuda.scenarios.gateway import FlowStartGateway
from tests.test_web_flow_starts import PORT, TOKEN, _body, _call, _start_body, _status

linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow children require Linux")

RESUME = "/api/scenarios/resume"
GOAL = "What changed?"
INPUTS = {"flow": "research", "goal": GOAL}
OLD_ENGINE = (f"{engine.DELEGATE_OWNED_STOP}: {engine.DELEGATE_OWNED_REASON}; run "
              "`garuda flow run research` from a terminal without --check. "
              "A checked or dashboard flow runs it with approvals.owned_delegate: true in your user garuda.yaml")
OLD_AUTHORITY = {
    "code": engine.DELEGATE_OWNED_STOP,
    "message": ("Step research is a delegate step, which a dashboard start runs only with "
                f"approvals.owned_delegate: true: {engine.DELEGATE_OWNED_REASON}."),
    "fix": ("Set approvals.owned_delegate: true in your user garuda.yaml, or run "
            "`garuda flow run research` from a terminal."),
    "level": "error"}


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def _config(*, flag=True, citer=False, edit=False, checks=False):
    smart = {"harness": "claude", "permissions": "smart"}
    roles = {"lead": dict(smart), "researcher": dict(smart)}
    delegate = {"lead": "lead", "worker": "researcher", "max_workers": 2, "max_rounds": 1}
    if citer:
        roles["citer"] = dict(smart)
        delegate["citer"] = "citer"
    if edit:
        delegate = {"mode": "edit", "lead": "lead", "worker": "researcher", "max_workers": 2}
    config = {"version": 1, "roles": roles,
              "flows": {"research": {"steps": [{"id": "research", "delegate": delegate}]}}}
    approvals = {}
    if flag is not None:
        approvals["owned_delegate"] = flag
    if edit:
        approvals["parallel_edits"] = True
    if approvals:
        config["approvals"] = approvals
    if checks:
        config["checks"] = [{"run": "true"}]
    return config


def _write(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _task(task_id):
    return {"id": task_id, "objective": f"find {task_id}", "output_format": "bullets",
            "sources": "primary sources", "boundaries": "nothing else"}


TASKS = _block("tasks", json.dumps([_task("eu"), _task("us")]))
SUMMARY = _block("summary", "EU and US moved.")


def _notes(label):
    return _block("notes", f"notes of {label}\nSources:\nhttps://example.org/{label}")


def _identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def _closure(launch, session, *, outcome="exited", **override):
    """The bound closure a real owned delegate worker publishes for this launch: the lent
    workspace, its scratch directory and its operation (``override`` replaces any)."""
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    closure = {"version": 1, "request_digest": "a" * 64, "session_id": session,
               "parent_id": launch.flow_session, "step_id": launch.step_id,
               "attempt": launch.attempt,
               "workspace_identity": _identity(launch.capability.workspace),
               "session_workspace_identity": _identity(launch.workspace),
               **({"operation_id": launch.operation_id} if launch.operation_id else {}),
               "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
               "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                           "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}
    closure.update(override)
    return {key: value for key, value in closure.items() if value is not None}


class Owned:
    """A scripted owned launcher: ``table[label]`` is a reply, or a callable
    ``(launch, session) -> StepResult``; it records every launch."""

    def __init__(self, table):
        self.table = table
        self.launches = []
        #: The labels whose session returned (its closure is then recorded at once).
        self.returned = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned and launch.delegate_session
        session = str(uuid.uuid4())
        label = launch.step_id.partition(":")[2]
        answer = self.table.get(label)
        if answer is None and label.startswith("r"):
            answer = _notes(label)
        if callable(answer):
            result = await answer(launch, session)
        else:
            result = StepResult(session, True, answer, _closure(launch, session))
        self.returned.append(label)
        return result

    def labels(self):
        return [launch.step_id.partition(":")[2] for launch in self.launches]


def _journal(store, flow_id):
    return [(e["event"], e["step"], e["attempt"]) for e in engine.journal(store, flow_id)]


@pytest.fixture(autouse=True)
def claude_cli(tmp_path, monkeypatch):
    """The claude ACP adapter's executable, present on PATH whatever the host has: the
    starter readiness only looks it up (``harness.cli_missing`` otherwise), and no test
    here runs it (sessions are scripted, or a fixture runtime)."""
    from garuda.agents.setup import prepare_runtime_catalog

    (command,) = prepare_runtime_catalog(str(tmp_path)).registry.manifest_for("claude").command[:1]
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    fake = bin_dir / command
    fake.write_text("#!/bin/sh\necho 'fake harness CLI: never run by these tests' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return fake


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    """A write-mode dashboard on (pretend) Linux over one committed workspace."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _git(workspace, "init", "-q")
    (workspace / "a.txt").write_text("a\n")
    _git(workspace, "add", ".")
    _git(workspace, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    monkeypatch.setattr(sys, "platform", "linux")
    ctx = build_context(DashboardConfig(
        port=PORT, token=TOKEN, allow_run=True, sessions_dir=tmp_path / "sessions",
        workspaces=(workspace,), open_browser=False), loop=asyncio.get_running_loop())
    try:
        yield ctx
    finally:
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()


def _gateway(ctx):
    return FlowStartGateway(store=ctx.store, workspaces=ctx.workspaces, max_permission="smart",
                            approvals=ctx.live.approvals, admission_wait=5.0)


async def _preview(ctx, inputs=None):
    response = await _call(ctx, "/api/scenarios/preview", method="POST", body={
        "starter_id": "run-flow", "workspace": 0, "inputs": inputs or INPUTS})
    assert response.status == 200, _body(response)
    return _body(response)


async def _start(ctx, preview, inputs=None):
    operation_id = str(uuid.uuid4())
    response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start_body(
        preview, operation_id, starter="run-flow", inputs=inputs or INPUTS))
    return operation_id, response


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


# --- with the setting off, today's refusal everywhere -----------------------------------------


@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_the_dashboard_refuses_exactly_as_before(
        dashboard, monkeypatch, flag):
    ctx = dashboard
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(flag=flag))
    preview = await _preview(ctx)
    authority = preview["authority"]
    assert authority["can_start"] is False
    assert [row for row in authority["diagnostics"]
            if row["code"] == engine.DELEGATE_OWNED_STOP] == [OLD_AUTHORITY]
    assert "owned_delegate" not in authority["envelope"]["flow"]
    assert [s for s in authority["envelope"]["flow"]["steps"] if s.get("delegate")] == []
    row = _body(await _call(ctx, "/api/flows/research"))["flow"]
    assert row["start"]["supported"] is False
    assert {"code": OLD_AUTHORITY["code"], "message": OLD_AUTHORITY["message"],
            "fix": OLD_AUTHORITY["fix"]} in row["start"]["reasons"]
    operation_id, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == engine.DELEGATE_OWNED_STOP
    assert launcher.launches == [] and ctx.store.list_sessions() == []


@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_an_owned_flow_refuses_in_the_engine_exactly_as_before(
        tmp_path, flag):
    """Below the gateway: a dashboard operation's flow runner, with the setting off,
    refuses before its session, lease or any step, with today's code and message."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(_config(flag=flag))
    resolved = gy.load_effective(repo)
    launcher = Owned({})

    async def admitted(*_args):
        raise AssertionError("never admitted")

    runner = FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                        resolved, task="go", launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(repo)},
                        on_admitted=admitted)
    assert runner.owned_flow
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert str(stopped.value) == OLD_ENGINE and stopped.value.step == "research"
    assert launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


@pytest.mark.parametrize("owned", ["background", "quota-recovery"])
async def test_background_and_quota_recovery_admission_still_refuse_with_the_setting_on(
        tmp_path, owned):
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

    runner = FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                        resolved, task="go", launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(repo)},
                        on_admitted=admitted,
                        background_admission=Admission() if owned == "background" else None)
    if owned == "quota-recovery":
        runner.quota_recovery = object()
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert str(stopped.value) == OLD_ENGINE
    assert launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


# --- the web API with the setting on ------------------------------------------------------------


async def test_with_the_setting_on_the_flows_page_and_preview_admit_a_research_flow(dashboard):
    ctx = dashboard
    _write(_config(citer=True))
    row = _body(await _call(ctx, "/api/flows/research"))["flow"]
    assert engine.DELEGATE_OWNED_STOP not in {r["code"] for r in row["start"]["reasons"]}
    preview = await _preview(ctx)
    authority = preview["authority"]
    assert engine.DELEGATE_OWNED_STOP not in {r["code"] for r in authority["diagnostics"]}
    envelope = authority["envelope"]["flow"]
    # The setting is bound into the start's authority digest, with every session's role.
    assert envelope["owned_delegate"] is True
    assert [(s["id"], s["role"], s["delegate"]) for s in envelope["steps"]] == [
        ("research", "lead", {"part": "lead", "mode": "research"}),
        ("research", "researcher", {"part": "worker", "mode": "research"}),
        ("research", "citer", {"part": "citer", "mode": "research"})]
    assert set(envelope["roles"]) == {"lead", "researcher", "citer"}
    # A role over the dashboard ceiling still blocks the start, as for any role.
    config = _config(citer=True)
    config["roles"]["researcher"]["permissions"] = "auto"
    _write(config)
    blocked = await _preview(ctx)
    assert "starter.permission_exceeds_ceiling" in {
        r["code"] for r in blocked["authority"]["diagnostics"]}
    # Turning the setting off after the preview changes the authority: the start refuses.
    _write(_config(citer=True))
    preview = await _preview(ctx)
    _write(_config(citer=True, flag=False))
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "starter.preview_changed"
    assert ctx.store.list_sessions() == []


async def test_a_read_only_dashboard_names_the_shape_only_while_the_setting_is_off(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = build_context(DashboardConfig(port=PORT, token=TOKEN, allow_run=False,
                                        sessions_dir=SessionStore().root, workspaces=(workspace,)))
    _write(_config(flag=False))
    off = _body(await _call(ctx, "/api/flows/research"))["flow"]["start"]["reasons"]
    assert engine.DELEGATE_OWNED_STOP in {r["code"] for r in off}
    _write(_config())
    on = _body(await _call(ctx, "/api/flows/research"))["flow"]["start"]["reasons"]
    assert [r["code"] for r in on] == ["dashboard.read_only"]


# --- a dashboard start runs every session as an owned worker -------------------------------------


@linux
@pytest.mark.parametrize("checked", [False, True])
async def test_a_dashboard_research_start_completes_with_every_closure_bound(
        dashboard, monkeypatch, checked):
    ctx = dashboard
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "citer": SUMMARY})
    _install(monkeypatch, launcher)
    _write(_config(citer=True, checks=checked))
    preview = await _preview(ctx)
    assert preview["authority"]["can_start"], preview["authority"]["diagnostics"]
    operation_id, response = await _start(ctx, preview)
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, operation_id, {"terminal", "quarantined", "uncertain"}, timeout=30)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["flow_operation"]["operation_id"] == operation_id
    if checked:
        assert meta["state"]["verification"]["status"] == "passed"
    workspace = ctx.workspaces[0]
    # Every session: an owned worker in its scratch directory under the flow, borrowing
    # the flow's lease through its own capability, bound to this operation's workspace.
    flow_dir = engine.flow_dir(ctx.store, flow_id).resolve()
    assert launcher.labels()[0] == "lead-1" and set(launcher.labels()[1:3]) == {"r1-eu", "r1-us"}
    assert launcher.labels()[3:] == ["lead-2", "citer"]
    for launch in launcher.launches:
        assert Path(launch.workspace).resolve().is_relative_to(flow_dir / "delegate")
        assert launch.capability.session_id == f"{flow_id}:{launch.step_id}:1"
        assert launch.capability.revoked
        assert launch.workspace_identity == _identity(workspace)
        assert launch.operation_id == operation_id
        assert launch.approval_handler is None  # every ask outside fetch is denied
    # One intent and one receipt; a closure per session naming the operation.
    assert _journal(ctx.store, flow_id) == [("intent", "research", 1), ("receipt", "research", 1)]
    (receipt,) = engine.receipts(ctx.store, flow_id)
    assert receipt["status"] == "done"
    assert sorted(c["label"] for c in receipt["closures"]) == sorted(launcher.labels())
    for entry in receipt["closures"]:
        closure = entry["closure"]
        assert closure["step_id"] == f"research:{entry['label']}"
        assert closure["workspace_identity"] == _identity(workspace)
        assert closure["operation_id"] == operation_id
        assert closure["session_workspace_identity"] != closure["workspace_identity"]
    assert {m["session_id"] for m in receipt["members"]} == {
        c["session_id"] for c in receipt["closures"]}
    if checked:
        assert receipt["evidence_boundary"]["boundary_digest"]
    else:
        assert "evidence_boundary" not in receipt
    # The session page's read model draws the attempt with its leads and workers.
    from garuda.core import read_model

    view = read_model.flow(ctx.store, flow_id)
    (attempt,) = view["steps"][0]["attempts"]
    assert attempt["kind"] == "delegate" and attempt["status"] == "done"
    assert [lead["label"] for lead in attempt["leads"]] == ["lead-1", "lead-2"]
    assert sorted(w["label"] for w in attempt["rounds"][0]["workers"]) == ["r1-eu", "r1-us"]


def _bad(**override):
    async def answer(launch, session):
        return StepResult(session, True, _notes("r1-us"), _closure(launch, session, **override))
    return answer


@linux
@pytest.mark.parametrize("override", [
    pytest.param({"operation_id": "OTHER"}, id="another-operation"),
    pytest.param({"operation_id": None}, id="no-operation"),
    pytest.param({"workspace_identity": "SCRATCH"}, id="scratch-as-workspace"),
    pytest.param({"workspace_identity": [1, 2]}, id="another-workspace"),
    pytest.param({"session_workspace_identity": [1, 2]}, id="another-scratch"),
    pytest.param({"session_workspace_identity": None}, id="no-scratch"),
])
async def test_a_closure_bound_to_another_operation_or_workspace_quarantines_the_flow(
        dashboard, monkeypatch, override):
    ctx = dashboard
    if override.get("operation_id") == "OTHER":
        override = {"operation_id": str(uuid.uuid4())}
    if override.get("workspace_identity") == "SCRATCH":
        async def scratch(launch, session):
            closure = _closure(launch, session)
            closure["workspace_identity"] = closure["session_workspace_identity"]
            return StepResult(session, True, _notes("r1-us"), closure)
        answer = scratch
    else:
        answer = _bad(**override)
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": answer})
    _install(monkeypatch, launcher)
    _write(_config())
    preview = await _preview(ctx)
    operation_id, response = await _start(ctx, preview)
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, operation_id, {"terminal", "quarantined", "uncertain"}, timeout=30)
    assert done["status"] == "quarantined", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "quarantined"
    assert meta["flow_stop"]["code"] == "flow.cleanup_unproved"
    assert "lead-2" not in launcher.labels()
    # Never settled, never replayed: the intent stays without its receipt.
    assert _journal(ctx.store, flow_id) == [("intent", "research", 1)]
    ran = len(launcher.launches)
    resume = await _call(ctx, RESUME, method="POST",
                         body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert resume.status == 409, _body(resume)
    # Its start operation stays quarantined, so no resume is ever admitted.
    assert _body(resume)["error"]["code"] == "flow.resume_start_unsettled"
    assert len(launcher.launches) == ran


# --- Stop mid-worker, owned resume, crash continuation ---------------------------------------------


def _held_worker(started):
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


async def _stopped_mid_worker(ctx, monkeypatch, *, checked=False):
    started = asyncio.Event()
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": _held_worker(started)})
    _install(monkeypatch, launcher)
    _write(_config(checks=checked))
    preview = await _preview(ctx)
    operation_id, response = await _start(ctx, preview)
    assert response.status in {201, 202}, _body(response)
    await asyncio.wait_for(started.wait(), 120)  # after the lead turn: slow on a loaded host
    # Until the round's other worker settled: its progress record, written after its
    # session returned and its reply was stored, is what the resume reuses. A fixed
    # sleep after the return can be outlasted on a loaded host (#1222).
    progress = (engine.flow_dir(ctx.store, launcher.launches[0].flow_session)
                / "progress" / "research-1.delegate.jsonl")
    deadline = asyncio.get_running_loop().time() + 60
    while not (progress.exists() and any(
            row.get("event") == "worker" and row.get("label") == "r1-eu"
            and row.get("status") == "done"
            for row in map(json.loads, progress.read_text().splitlines()))):
        assert asyncio.get_running_loop().time() < deadline, "r1-eu never settled"
        await asyncio.sleep(.01)
    assert "r1-eu" in launcher.returned
    old = ctx.flow_starts
    await old.aclose()  # the dashboard stops: its running operations are cancelled
    projection = await old.status(operation_id)
    ctx.flow_starts = _gateway(ctx)
    return launcher, operation_id, projection


@linux
@pytest.mark.parametrize("checked", [False, True])
async def test_stopping_the_dashboard_mid_worker_settles_and_owned_resume_continues(
        dashboard, monkeypatch, checked):
    ctx = dashboard
    launcher, start_id, projection = await _stopped_mid_worker(ctx, monkeypatch, checked=checked)
    assert projection["status"] == "terminal" and projection["outcome"] == "stopped", projection
    flow_id = projection["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == engine.INTERRUPTED_STOP
    assert RESUME in meta["flow_stop"]["message"]
    assert "garuda flow resume" not in meta["flow_stop"]["message"]
    assert engine.unsettled_attempts(ctx.store, flow_id) == []
    (first,) = engine.receipts(ctx.store, flow_id)
    assert first["status"] == "stopped"
    interrupted = [c for c in first["closures"] if c.get("interrupted")]
    assert [c["label"] for c in interrupted] == ["r1-us"]
    assert interrupted[0]["closure"]["process"]["outcome"] == "cancelled"
    assert {c["closure"]["operation_id"] for c in first["closures"]} == {start_id}
    assert ("evidence_boundary" in first) is checked

    launcher.table["r1-us"] = _notes("r1-us")
    ran = len(launcher.launches)
    resume_id = str(uuid.uuid4())
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": resume_id, "session_id": flow_id})
    assert response.status in {201, 202}, _body(response)
    # The resume reruns a worker and the next lead turn, and a checked one its
    # checks too: on a loaded host that outlasts 30 s (#1222).
    done = await _status(ctx, resume_id, {"terminal", "quarantined", "uncertain"}, timeout=180)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    if checked:
        assert meta["state"]["verification"]["status"] == "passed"
    # Only the interrupted worker and the next lead turn ran again, under the resume.
    assert launcher.labels()[ran:] == ["r1-us", "lead-2"]
    assert {launch.operation_id for launch in launcher.launches[ran:]} == {resume_id}
    assert _journal(ctx.store, flow_id) == [
        ("intent", "research", 1), ("receipt", "research", 1),
        ("intent", "research", 2), ("receipt", "research", 2)]
    second = engine.receipts(ctx.store, flow_id)[1]
    assert {m["role"] for m in second["members"] if m.get("reused_from") == 1} == {
        "lead-1", "r1-eu"}
    assert sorted(c["label"] for c in second["closures"]) == ["lead-2", "r1-us"]
    assert {c["closure"]["operation_id"] for c in second["closures"]} == {resume_id}


@linux
async def test_an_owned_resume_refuses_once_the_setting_is_off(dashboard, monkeypatch):
    ctx = dashboard
    launcher, _start_id, projection = await _stopped_mid_worker(ctx, monkeypatch)
    flow_id = projection["session_id"]
    _write(_config(flag=False))
    ran = len(launcher.launches)
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert response.status == 409, _body(response)
    # The recompiled start no longer matches the one the flow was started with.
    assert _body(response)["error"]["code"] == "flow.resume_definition_changed"
    assert len(launcher.launches) == ran
    assert ctx.store.load_meta(flow_id)["flow_state"] == "stopped"


@linux
async def test_a_crashed_dashboard_delegate_attempt_is_never_continued(dashboard, monkeypatch):
    """The dashboard died hard mid-attempt (its receipt never written): the owned resume
    refuses the crash continuation for a delegate attempt and nothing runs."""
    ctx = dashboard
    launcher, _start_id, projection = await _stopped_mid_worker(ctx, monkeypatch)
    flow_id = projection["session_id"]
    flow = engine.flow_dir(ctx.store, flow_id)
    journal = flow / engine.JOURNAL
    lines = journal.read_text(encoding="utf-8").splitlines(keepends=True)
    assert json.loads(lines[-1])["event"] == "receipt"
    journal.write_text("".join(lines[:-1]), encoding="utf-8")
    (flow / "receipts" / "research-1.json").unlink()
    ctx.store.update_meta(flow_id, {"flow_state": "interrupted", "status": "failed",
                                    "flow_stop": {"code": crash.OWNER_LOST,
                                                  "message": "the dashboard died"}})
    ran = len(launcher.launches)
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert response.status == 409, _body(response)
    error = _body(response)["error"]
    assert error["code"] == crash.UNSETTLED
    assert "delegate step's attempt" in error["message"]
    assert len(launcher.launches) == ran
    assert engine.unsettled_attempts(ctx.store, flow_id) == [("research", 1)]


# --- a real owned worker binds the lent workspace, its scratch and its operation --------------


@linux
async def test_a_real_owned_delegate_session_binds_its_closure_to_the_operation(tmp_path):
    import yaml

    from garuda.acp.fake_agent import MODE_AUTHORITY
    from garuda.flows.engine import StepLaunch
    from garuda.flows.launch import launch_step
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard
    from garuda.runtime.roles import RolePlan, RoleRefused

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    fixture = tmp_path / "fixture_acp.py"
    fixture.write_text(f"import sys\nsys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
                       "from garuda.acp import fake_agent\n"
                       "raise SystemExit(fake_agent.main(['--profile', 'success']))\n")
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 2}}))
    store = SessionStore()
    parent = WorkspaceLeaseGuard(str(workspace), str(uuid.uuid4()))
    parent.acquire()
    parent.start_heartbeat()
    operation = str(uuid.uuid4())
    try:
        scratch = engine.flow_dir(store, parent.session_id) / "delegate" / "research-1" / "lead-1"
        scratch.mkdir(parents=True)
        role = RolePlan("lead", "owned-acp", "acp", permissions="auto")

        def launch(label="lead-1", identity=None):
            step = f"research:{label}"
            return StepLaunch(parent.session_id, step, "lead", role, "say done", str(scratch),
                              parent.delegate(f"{parent.session_id}:{step}:1"), 1, False, store,
                              require_owned=True, delegate_session=True,
                              workspace_identity=identity or _identity(workspace),
                              operation_id=operation)

        result = await launch_step(launch())
        assert result.success, result.error
        closure = result.closure
        assert closure["workspace_identity"] == _identity(workspace)
        assert closure["session_workspace_identity"] == _identity(scratch)
        assert closure["operation_id"] == operation
        assert closure["step_id"] == "research:lead-1"
        assert Path(store.load_meta(result.session_id)["workspace"]).resolve() == scratch.resolve()
        assert not parent._quarantined
        # A workspace that is not the admitted one refuses before any worker starts.
        with pytest.raises(RoleRefused) as refused:
            await launch_step(launch("lead-2", identity=[1, 2]))
        assert refused.value.code == "flow.workspace_changed"
        assert refused.value.harness_closed is True
        assert not parent._quarantined
    finally:
        await parent.release()


# --- the owned worker refuses a request not bound to its scratch, or a swapped directory -------


def _scratch_payload(tmp_path, **override):
    store = SessionStore()
    flow_id = str(uuid.uuid4())
    scratch = engine.flow_dir(store, flow_id) / "delegate" / "research-1" / "lead-1"
    scratch.mkdir(parents=True)
    payload = {"kind": "acp", "no_edits": False, "sessions_root": str(store.root.resolve()),
               "flow": {"flow_session": flow_id, "step": "research:lead-1", "attempt": 1},
               "session_workspace_identity": _identity(scratch),
               "operation_id": str(uuid.uuid4())}
    for key, value in override.items():
        if value is _MISSING:
            payload.pop(key)
        else:
            payload[key] = value
    from types import SimpleNamespace

    return payload, SimpleNamespace(workspace=str(scratch)), scratch


_MISSING = object()


@pytest.mark.parametrize("override", [
    pytest.param({"session_workspace_identity": _MISSING}, id="no-scratch-identity"),
    pytest.param({"session_workspace_identity": [1]}, id="short-identity"),
    pytest.param({"session_workspace_identity": ["1", 2]}, id="text-identity"),
    pytest.param({"session_workspace_identity": [-1, 2]}, id="negative-identity"),
    pytest.param({"session_workspace_identity": [True, 2]}, id="bool-identity"),
    pytest.param({"session_workspace_identity": "1:2"}, id="not-a-list"),
    pytest.param({"operation_id": 5}, id="operation-not-text"),
    pytest.param({"operation_id": None}, id="operation-null"),
])
def test_a_delegate_request_not_bound_to_its_scratch_or_operation_is_refused(tmp_path, override):
    from garuda.runtime.owned_role import _delegate_scratch

    payload, request, scratch = _scratch_payload(tmp_path, **override)
    with pytest.raises(ValueError, match="not bound to its scratch directory"):
        _delegate_scratch(payload, request)
    # The same request, well formed, is accepted (with or without an operation).
    good, request, scratch = _scratch_payload(tmp_path)
    assert _delegate_scratch(good, request) == os.path.realpath(scratch)
    good.pop("operation_id")
    assert _delegate_scratch(good, request) == os.path.realpath(scratch)


@linux
@pytest.mark.parametrize("swapped", ["scratch", "workspace"])
async def test_a_directory_swapped_before_the_worker_starts_is_refused(tmp_path, swapped):
    """The request binds the scratch directory and the lent workspace by identity; one
    replaced (same path, another directory) between preparation and the worker's start
    is refused before any harness starts, and the parent's lease is not quarantined."""
    import shutil

    import yaml

    from garuda.acp.fake_agent import MODE_AUTHORITY
    from garuda.flows.engine import StepLaunch
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard
    from garuda.runtime.owned_role import execute_owned_role, prepare_owned_step
    from garuda.runtime.roles import RolePlan

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fixture = tmp_path / "fixture_acp.py"
    fixture.write_text(f"import sys\nsys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
                       "from garuda.acp import fake_agent\n"
                       "raise SystemExit(fake_agent.main(['--profile', 'success']))\n")
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 2}}))
    store = SessionStore()
    parent = WorkspaceLeaseGuard(str(workspace), str(uuid.uuid4()))
    parent.acquire()
    parent.start_heartbeat()
    try:
        scratch = engine.flow_dir(store, parent.session_id) / "delegate" / "research-1" / "lead-1"
        scratch.mkdir(parents=True)
        step = "research:lead-1"
        launch = StepLaunch(parent.session_id, step, "lead",
                            RolePlan("lead", "owned-acp", "acp", permissions="auto"),
                            "say done", str(scratch),
                            parent.delegate(f"{parent.session_id}:{step}:1"), 1, False, store,
                            require_owned=True, delegate_session=True,
                            operation_id=str(uuid.uuid4()))
        request = prepare_owned_step(launch)
        # Same path, another directory: only its identity says it is not the bound one.
        target = scratch if swapped == "scratch" else workspace
        moved = target.with_name(target.name + "-moved")
        target.rename(moved)
        target.mkdir()
        with pytest.raises(ValueError, match="owned delegate session workspace identity changed"):
            await execute_owned_role(request, launch.capability)
        assert store.list_sessions() == []  # no harness session was ever opened
        assert not parent._quarantined
        target.rmdir()
        moved.rename(target)
    finally:
        await parent.release()
        shutil.rmtree(tmp_path / "workspace-moved", ignore_errors=True)
