"""Dashboard starts of editing delegate flows (#1172 part 4: ``mode: edit``).

With ``approvals.owned_delegate: true`` and ``approvals.parallel_edits: true`` in the
user ``garuda.yaml``, the owned flow gateway starts (and resumes) a
``split-build-review``-shaped flow: every lead, worker and repair session is an owned
worker in its own copy, its closure bound to the operation's admitted workspace, the
copy the attempt's progress file recorded for it and the operation itself, proved
before its reply is read. The workers' proved work is combined once into the
admitted workspace (checked last before the apply); with checks, the attempt's one
evidence boundary is taken after the combine. With the setting off the refusal is
exactly today's, and parallel edits stay required exactly as from a terminal.

The gateway tests run the real HTTP routes, gateway, flow service and engine with a
scripted owned launcher that writes in each session's copy and publishes the closure
a real worker would.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, crash, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from garuda.interfaces.web import DashboardConfig, build_context
from garuda.scenarios.gateway import FlowStartGateway
from tests.test_flow_delegate_edit import _files, _task, _tasks
from tests.test_web_flow_delegate import claude_cli  # noqa: F401 - autouse: a stub claude CLI on PATH
from tests.test_web_flow_starts import PORT, TOKEN, _body, _call, _start_body, _status

linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow children require Linux")

RESUME = "/api/scenarios/resume"
FLOW = "split"
STEP = "build"
INPUTS = {"flow": FLOW, "goal": "Add the export feature"}
OLD_REASON = engine.DELEGATE_OWNED_REASON
OLD_ENGINE = (f"{engine.DELEGATE_OWNED_STOP}: {OLD_REASON}; run "
              f"`garuda flow run {FLOW}` from a terminal without --check. "
              "A checked or dashboard flow runs it with approvals.owned_delegate: true in your user garuda.yaml")
OLD_AUTHORITY = {
    "code": engine.DELEGATE_OWNED_STOP,
    "message": (f"Step {STEP} is a delegate step, which a dashboard start runs only with "
                f"approvals.owned_delegate: true: {OLD_REASON}."),
    "fix": ("Set approvals.owned_delegate: true in your user garuda.yaml, or run "
            f"`garuda flow run {FLOW}` from a terminal."),
    "level": "error"}
TASKS = _tasks(_task("api", ["src/api"]), _task("web", ["src/web"]))
SUMMARY = '<garuda-artifact type="summary">\napi and web changed\n</garuda-artifact>'
APPROVE = "verdict: approve\nfindings:\n- [minor] could be shorter"


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _git(path, *args):
    import subprocess

    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def _config(*, flag=True, parallel=True, checks=None, reviewer=None):
    smart = {"harness": "claude", "permissions": "smart"}
    roles = {"lead": dict(smart), "coder": dict(smart),
             "reviewer": reviewer or {"harness": "native", "model_id": "r/1",
                                      "write_policy": "no-edits"}}
    build = {"id": STEP, "outputs": ["notes", "patch"],
             "delegate": {"mode": "edit", "lead": "lead", "worker": "coder", "max_workers": 2},
             "review": {"by": "reviewer", "max_rounds": 0}}
    steps = [build, {"id": "review", "role": "reviewer", "write_policy": "no-edits",
                     "inputs": ["patch"], "outputs": ["review"]}]
    approvals = {"parallel_edits": parallel}
    if flag is not None:
        approvals["owned_delegate"] = flag
    config = {"version": 1, "roles": roles, "approvals": approvals,
              "flows": {FLOW: {"steps": steps}}}
    if checks:
        config["checks"] = [{"run": checks}]
    return config


def _write(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


def _identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def _closure(launch, session, *, outcome="exited", **override):
    """The bound closure a real owned worker publishes for this launch: for a delegate
    session the lent workspace, its copy and its operation (``override`` replaces any)."""
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    lent = launch.capability.workspace if launch.delegate_session else launch.workspace
    closure = {"version": 1, "request_digest": "a" * 64, "session_id": session,
               "parent_id": launch.flow_session, "step_id": launch.step_id,
               "attempt": launch.attempt, "workspace_identity": _identity(lent),
               "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
               "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                           "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}
    if launch.delegate_session:
        closure["session_workspace_identity"] = _identity(launch.workspace)
        if launch.operation_id:
            closure["operation_id"] = launch.operation_id
    closure.update(override)
    return {key: value for key, value in closure.items() if value is not None}


def _edit(*changes):
    """A worker that writes files in its own copy, then replies with notes."""
    async def work(launch, session):
        for rel, text in changes:
            path = Path(launch.workspace) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return StepResult(session, True, _block("notes", f"notes of {launch.step_id}"),
                          _closure(launch, session))
    return work


class Owned:
    """A scripted owned launcher keyed by launch id (``build:lead-1``, ``review``): a
    reply or a callable ``(launch, session) -> StepResult``. It records every launch
    and the identity of each session's directory when it started."""

    def __init__(self, table):
        self.table = table
        self.launches = []
        self.directories = {}
        self.returned = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        assert launch.delegate_session == (launch.step_id != "review")
        self.directories[launch.step_id] = (launch.workspace, _identity(launch.workspace))
        session = str(uuid.uuid4())
        answer = self.table[launch.step_id]
        if callable(answer):
            result = await answer(launch, session)
        else:
            result = StepResult(session, True, answer, _closure(launch, session))
        self.returned.append(launch.step_id)
        return result

    def ids(self):
        return [launch.step_id for launch in self.launches]


def _table(**extra):
    return {f"{STEP}:lead-1": TASKS, f"{STEP}:lead-2": SUMMARY,
            f"{STEP}:r1-api": _edit(("src/api/a.py", "a = 2\n"), ("src/api/new.py", "n = 1\n")),
            f"{STEP}:r1-web": _edit(("src/web/b.py", "b = 2\n")),
            "review": _block("review", APPROVE), **extra}


def _journal(store, flow_id):
    return [(e["event"], e["step"], e["attempt"]) for e in engine.journal(store, flow_id)]


def _progress(store, flow_id, attempt=1):
    path = engine.flow_dir(store, flow_id) / "progress" / f"{STEP}-{attempt}.delegate.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    """A write-mode dashboard on (pretend) Linux over one committed workspace."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _git(workspace, "init", "-q", "-b", "main")
    for rel, text in ((".gitignore", "build/\n"), ("src/api/a.py", "a = 1\n"),
                      ("src/web/b.py", "b = 1\n"), ("README.md", "readme\n")):
        (workspace / rel).parent.mkdir(parents=True, exist_ok=True)
        (workspace / rel).write_text(text)
    _git(workspace, "add", "-A")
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


async def _preview(ctx, *, ok=True):
    response = await _call(ctx, "/api/scenarios/preview", method="POST", body={
        "starter_id": "run-flow", "workspace": 0, "inputs": INPUTS})
    if ok:
        assert response.status == 200, _body(response)
    return response


async def _start(ctx, preview):
    operation_id = str(uuid.uuid4())
    response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start_body(
        preview, operation_id, starter="run-flow", inputs=INPUTS))
    return operation_id, response


async def _started(ctx, monkeypatch, launcher, config):
    _install(monkeypatch, launcher)
    _write(config)
    preview = _body(await _preview(ctx))
    assert preview["authority"]["can_start"], preview["authority"]["diagnostics"]
    operation_id, response = await _start(ctx, preview)
    assert response.status in {201, 202}, _body(response)
    return operation_id


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


async def _done(ctx, operation_id):
    return await _status(ctx, operation_id, {"terminal", "quarantined", "uncertain"}, timeout=60)


# --- with the setting off, or parallel edits off: today's refusal ---------------------------


@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_an_editing_flow_is_refused_exactly_as_before(
        dashboard, monkeypatch, flag):
    ctx = dashboard
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(flag=flag))
    preview = _body(await _preview(ctx))
    authority = preview["authority"]
    assert authority["can_start"] is False
    assert [row for row in authority["diagnostics"]
            if row["code"] == engine.DELEGATE_OWNED_STOP] == [OLD_AUTHORITY]
    assert "owned_delegate" not in authority["envelope"]["flow"]
    assert "parallel_edits" not in authority["envelope"]["flow"]
    assert [s for s in authority["envelope"]["flow"]["steps"] if s.get("delegate")] == []
    row = _body(await _call(ctx, f"/api/flows/{FLOW}"))["flow"]
    assert row["start"]["supported"] is False
    assert {"code": OLD_AUTHORITY["code"], "message": OLD_AUTHORITY["message"],
            "fix": OLD_AUTHORITY["fix"]} in row["start"]["reasons"]
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == engine.DELEGATE_OWNED_STOP
    assert launcher.launches == [] and ctx.store.list_sessions() == []
    # Below the gateway, an operation's runner refuses with today's code and message.
    repo = ctx.workspaces[0]
    resolved = gy.load_effective(repo)
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(repo)},
                        on_admitted=_never)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert str(stopped.value) == OLD_ENGINE and stopped.value.step == STEP
    assert launcher.launches == []


async def _never(*_args):
    raise AssertionError("never admitted")


async def test_with_parallel_edits_off_the_dashboard_refuses_as_from_a_terminal(
        dashboard, monkeypatch):
    """The dashboard needs approvals.parallel_edits exactly as `garuda flow run` does: the
    preview fails as it did before the setting existed (the configuration refuses the
    step), the authority refuses it on its own, and so does the engine's gate."""
    from garuda.flows.delegate_edit import DISABLED_MESSAGE, DISABLED_STOP
    from garuda.scenarios.authority import flow_authority

    ctx = dashboard
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(flag=False, parallel=False))
    before = await _preview(ctx, ok=False)
    _write(_config(parallel=False))
    after = await _preview(ctx, ok=False)
    assert (after.status, _body(after)) == (before.status, _body(before))
    assert "parallel" in json.dumps(_body(after))
    assert launcher.launches == [] and ctx.store.list_sessions() == []
    # The authority alone: a configuration resolved elsewhere with parallel edits off.
    from types import SimpleNamespace

    resolved = gy.resolve(gy.parse(_config()), None)
    resolved.config["approvals"]["parallel_edits"] = False
    flow = resolved.config["flows"][FLOW]
    plan = SimpleNamespace(kind="flow", target=FLOW, checks=(), workspace="/w",
                           provenance={"workspace_identity": [1, 2]})
    context = SimpleNamespace(kind="flow", flow=flow, resolved=resolved, role_plans={})
    out = flow_authority(plan, context, max_permission="smart", server_epoch="e",
                         backend_available=True, approval_available=True)
    assert DISABLED_STOP in {row["code"] for row in out["diagnostics"]}
    assert "owned_delegate" not in out["envelope"]["flow"]
    # The engine's gate for a dashboard operation.
    repo = ctx.workspaces[0]
    runner = FlowRunner(SessionStore(), repo, FLOW, flow, resolved, task="go",
                        launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(repo)},
                        on_admitted=_never)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == DISABLED_STOP and str(stopped.value).endswith(DISABLED_MESSAGE)
    assert launcher.launches == []


@pytest.mark.parametrize("owned", ["background", "quota-recovery", "run-parent"])
async def test_background_quota_recovery_and_run_parents_still_refuse_an_editing_flow(
        tmp_path, owned):
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(_config())
    resolved = gy.load_effective(repo)
    launcher = Owned({})

    class Admission:
        def validate(self):
            raise AssertionError("never validated")

    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": _identity(repo)},
                        on_admitted=_never,
                        background_admission=Admission() if owned == "background" else None)
    if owned == "quota-recovery":
        runner.quota_recovery = object()
    if owned == "run-parent":
        runner.launch_kind = "run"
        runner.owned_flow = False
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == engine.DELEGATE_OWNED_STOP
    assert str(stopped.value).startswith(f"{engine.DELEGATE_OWNED_STOP}: {OLD_REASON}")
    assert launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


# --- with the setting on, the authority admits it ------------------------------------------


async def test_the_authority_admits_an_editing_flow_and_binds_both_settings(dashboard):
    ctx = dashboard
    _write(_config())
    row = _body(await _call(ctx, f"/api/flows/{FLOW}"))["flow"]
    assert engine.DELEGATE_OWNED_STOP not in {r["code"] for r in row["start"]["reasons"]}
    authority = _body(await _preview(ctx))["authority"]
    assert authority["can_start"], authority["diagnostics"]
    envelope = authority["envelope"]["flow"]
    assert envelope["owned_delegate"] is True and envelope["parallel_edits"] is True
    assert [(s["id"], s["role"], s.get("delegate"), s["no_edits"])
            for s in envelope["steps"]] == [
        (STEP, "lead", {"part": "lead", "mode": "edit"}, False),
        (STEP, "coder", {"part": "worker", "mode": "edit"}, False),
        (STEP, "reviewer", None, True),
        ("review", "reviewer", None, True)]
    # The lead and the workers are scoped against the dashboard ceiling like any role.
    config = _config()
    config["roles"]["coder"]["permissions"] = "auto"
    _write(config)
    blocked = _body(await _preview(ctx))["authority"]
    assert "starter.permission_exceeds_ceiling" in {r["code"] for r in blocked["diagnostics"]}
    # Turning the setting off after the preview changes the authority: the start refuses.
    _write(_config())
    preview = _body(await _preview(ctx))
    _write(_config(flag=False))
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "starter.preview_changed"
    assert ctx.store.list_sessions() == []


# --- a dashboard start: owned sessions in their copies, combined once -----------------------


@linux
@pytest.mark.parametrize("checks", [None, "test -f src/api/new.py"])
async def test_a_dashboard_editing_start_combines_into_the_admitted_workspace(
        dashboard, monkeypatch, checks):
    ctx = dashboard
    workspace = ctx.workspaces[0]
    launcher = Owned(_table())
    operation_id = await _started(ctx, monkeypatch, launcher, _config(checks=checks))
    done = await _done(ctx, operation_id)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    flow_id = done["session_id"]
    store = ctx.store
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    if checks:
        assert meta["state"]["verification"]["status"] == "passed"
    # The combine applied once into the admitted (shared) workspace.
    files = _files(workspace)
    assert files["src/api/a.py"] == "a = 2\n" and files["src/api/new.py"] == "n = 1\n"
    assert files["src/web/b.py"] == "b = 2\n"
    assert [r["status"] for r in _progress(store, flow_id) if r["event"] == "combine"] == [
        "applying", "applied"]
    # Every delegate session: an owned worker in the copy recorded for it, borrowing the
    # flow's lease through its own capability, bound to this operation's workspace.
    copies = (engine.flow_dir(store, flow_id) / "copies").resolve()
    recorded = {row["label"]: row["dir"] for row in _progress(store, flow_id)
                if row["event"] == "copy"}
    sessions = [launch for launch in launcher.launches if launch.step_id != "review"]
    assert sorted(launch.step_id for launch in sessions) == [
        f"{STEP}:lead-1", f"{STEP}:lead-2", f"{STEP}:r1-api", f"{STEP}:r1-web"]
    for launch in sessions:
        label = launch.step_id.partition(":")[2]
        assert Path(launch.workspace).resolve() == copies / recorded[label] / "work"
        assert launch.capability.session_id == f"{flow_id}:{launch.step_id}:1"
        assert launch.capability.revoked
        assert launch.workspace_identity == _identity(workspace)
        assert launch.operation_id == operation_id
        assert launch.approval_handler is None  # the dashboard's broker is never attached
    # Exactly two journal entries per attempt.
    assert _journal(store, flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1),
                                        ("intent", "review", 1), ("receipt", "review", 1)]
    build, _review = engine.receipts(store, flow_id)
    assert build["status"] == "done" and build["combine"]["status"] == "applied"
    for entry in build["closures"]:
        closure = entry["closure"]
        assert closure["operation_id"] == operation_id
        assert closure["workspace_identity"] == _identity(workspace)
        assert closure["session_workspace_identity"] == launcher.directories[
            f"{STEP}:{entry['label']}"][1]
    # With checks, one evidence boundary, after the combine: it holds the combined change.
    if checks:
        assert build["evidence_boundary"]["changed_count"] == 3
        manifest = json.loads((engine.flow_dir(store, flow_id) / "evidence"
                               / "manifest.json").read_text())
        assert [(row["step"], row["attempt"]) for row in manifest["segments"]] == [
            (STEP, 1), ("review", 1)]
    else:
        assert "evidence_boundary" not in build
    # The approval is bound to the exact candidate the reviewer saw.
    approval = meta["review_approvals"][STEP]
    assert approval["packet_digest"] == meta["review"]["history"][0]["packet_digest"]
    assert approval["independence"]["decision"] == "independent"
    # The read model: the attempt's mode and combine outcome.
    from garuda.core import read_model

    view = read_model.flow(store, flow_id)
    attempt = view["steps"][0]["attempts"][0]
    assert attempt["mode"] == "edit"
    assert attempt["combine"]["status"] == "applied" and attempt["combine"]["paths"] == 3


@linux
@pytest.mark.parametrize("case", ["another-operation", "no-operation", "another-copy",
                                  "the-workspace-as-copy", "unproved"])
async def test_a_closure_not_bound_to_its_copy_and_operation_quarantines_applying_nothing(
        dashboard, monkeypatch, case):
    ctx = dashboard
    workspace = ctx.workspaces[0]
    holder: dict = {}

    async def lead(launch, session):
        holder["lead"] = _identity(launch.workspace)  # lead-1's copy, still present
        return StepResult(session, True, TASKS, _closure(launch, session))

    async def worker(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 9\n")
        override = {"another-operation": {"operation_id": str(uuid.uuid4())},
                    "no-operation": {"operation_id": None},
                    "another-copy": {"session_workspace_identity": holder["lead"]},
                    "the-workspace-as-copy": {
                        "session_workspace_identity": _identity(workspace)}}.get(case, {})
        closure = None if case == "unproved" else _closure(launch, session, **override)
        return StepResult(session, True, _block("notes", "web"), closure)

    launcher = Owned(_table(**{f"{STEP}:lead-1": lead, f"{STEP}:r1-web": worker}))
    before = _files(workspace)
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    done = await _done(ctx, operation_id)
    assert done["status"] == "quarantined", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "quarantined"
    assert meta["flow_stop"]["code"] == "flow.cleanup_unproved"
    assert f"{STEP}:lead-2" not in launcher.ids() and "review" not in launcher.ids()
    assert _files(workspace) == before  # nothing combined
    assert [r for r in _progress(ctx.store, flow_id) if r["event"] == "combine"] == []
    assert _journal(ctx.store, flow_id) == [("intent", STEP, 1)]
    ran = len(launcher.launches)
    resume = await _call(ctx, RESUME, method="POST",
                         body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert resume.status == 409, _body(resume)
    assert len(launcher.launches) == ran


@linux
async def test_a_workspace_replaced_before_the_combine_stops_with_nothing_applied(
        dashboard, monkeypatch):
    """The admitted workspace is replaced at the same path, with the same content, after
    every session settled and the no-edits check passed, while the combination is
    proved: its identity is checked last before the apply, so the step stops with
    flow.workspace_changed and neither directory is written (the stale-base check
    compares content only, so without it the copy would take the work)."""
    from garuda.flows.delegate_edit import _EditDelegate

    ctx = dashboard
    workspace = ctx.workspaces[0]
    moved = workspace.with_name("workspace-admitted")
    real_prove = _EditDelegate._prove

    def replaced_then_prove(self):
        workspace.rename(moved)
        shutil.copytree(moved, workspace, symlinks=True)
        return real_prove(self)

    monkeypatch.setattr(_EditDelegate, "_prove", replaced_then_prove)
    launcher = Owned(_table())
    before = _files(workspace)
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    assert operation_id
    # The operation's status refuses a workspace that is no longer the admitted one: read
    # the flow's own record until it settles.
    meta = {}
    for _ in range(6000):
        flows = [m for m in ctx.store.list_sessions(limit=None) if m.get("kind") == "flow"]
        meta = ctx.store.load_meta(flows[0]["session_id"]) if flows else {}
        if meta.get("flow_stop"):
            break
        await asyncio.sleep(.01)
    flow_id = meta["session_id"]
    assert meta["flow_stop"]["code"] == "flow.workspace_changed", meta["flow_stop"]
    assert _files(workspace) == before and _files(moved) == before
    combines = [r for r in _progress(ctx.store, flow_id) if r["event"] == "combine"]
    assert [(r["status"], r.get("code")) for r in combines] == [
        ("refused", "flow.workspace_changed")]
    (build,) = engine.receipts(ctx.store, flow_id)
    assert build["status"] == "stopped" and build["combine"]["status"] == "refused"
    assert "review" not in launcher.ids()


# --- stop and resume from the dashboard -----------------------------------------------------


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


def _captured(store, launcher, label):
    if not launcher.launches:
        return False
    try:
        rows = _progress(store, launcher.launches[0].flow_session)
    except (OSError, ValueError):
        return False
    return any(row.get("event") == "worker" and row.get("label") == label
               and row.get("status") == "done" for row in rows)


async def _stopped_mid_worker(ctx, monkeypatch, *, checks=None):
    started = asyncio.Event()
    launcher = Owned(_table(**{f"{STEP}:r1-web": _held_worker(started)}))
    operation_id = await _started(ctx, monkeypatch, launcher, _config(checks=checks))
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(3000):  # until the other worker settled and was captured (30 s)
        if _captured(ctx.store, launcher, "r1-api"):
            break
        await asyncio.sleep(.01)
    assert _captured(ctx.store, launcher, "r1-api")
    await asyncio.sleep(.2)
    old = ctx.flow_starts
    await old.aclose()  # the dashboard stops: its running operations are cancelled
    projection = await old.status(operation_id)
    ctx.flow_starts = _gateway(ctx)
    return launcher, operation_id, projection


@linux
@pytest.mark.parametrize("checks", [None, "test -f src/api/new.py"])
async def test_a_stop_mid_worker_settles_and_the_owned_resume_combines_once(
        dashboard, monkeypatch, checks):
    ctx = dashboard
    workspace = ctx.workspaces[0]
    before = _files(workspace)
    launcher, start_id, projection = await _stopped_mid_worker(ctx, monkeypatch, checks=checks)
    assert projection["status"] == "terminal" and projection["outcome"] == "stopped", projection
    flow_id = projection["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == engine.INTERRUPTED_STOP
    assert RESUME in meta["flow_stop"]["message"]
    assert "garuda flow resume" not in meta["flow_stop"]["message"]
    assert _files(workspace) == before  # nothing combined
    (first,) = engine.receipts(ctx.store, flow_id)
    assert first["status"] == "stopped"
    assert first["combine"] == {"status": "not_applied", "reason": engine.INTERRUPTED_STOP}
    assert [c["label"] for c in first["closures"] if c.get("interrupted")] == ["r1-web"]
    assert {c["closure"]["operation_id"] for c in first["closures"]} == {start_id}
    assert ("evidence_boundary" in first) is bool(checks)

    launcher.table[f"{STEP}:r1-web"] = _edit(("src/web/b.py", "b = 2\n"))
    ran = len(launcher.launches)
    resume_id = str(uuid.uuid4())
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": resume_id, "session_id": flow_id})
    assert response.status in {201, 202}, _body(response)
    done = await _done(ctx, resume_id)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    meta = ctx.store.load_meta(flow_id)
    if checks:
        assert meta["state"]["verification"]["status"] == "passed"
    # Only the interrupted worker, the next lead turn and the reviewer ran again; the
    # done worker's stored patch proved again and was reused.
    assert launcher.ids()[ran:] == [f"{STEP}:r1-web", f"{STEP}:lead-2", "review"]
    assert {launch.operation_id for launch in launcher.launches[ran:]
            if launch.delegate_session} == {resume_id}
    files = _files(workspace)
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    second = [r for r in engine.receipts(ctx.store, flow_id) if r["step"] == STEP][1]
    assert {m["role"] for m in second["members"] if m.get("reused_from") == 1} == {
        "lead-1", "r1-api"}
    assert sorted(c["label"] for c in second["closures"]) == ["lead-2", "r1-web"]
    assert {c["closure"]["operation_id"] for c in second["closures"]} == {resume_id}
    combines = [(r["attempt"], r["status"]) for attempt in (1, 2)
                for r in _progress(ctx.store, flow_id, attempt) if r["event"] == "combine"]
    assert combines == [(2, "applying"), (2, "applied")]
    assert _journal(ctx.store, flow_id) == [
        ("intent", STEP, 1), ("receipt", STEP, 1), ("intent", STEP, 2), ("receipt", STEP, 2),
        ("intent", "review", 1), ("receipt", "review", 1)]


@linux
async def test_a_stop_during_the_combine_is_never_replayed(dashboard, monkeypatch):
    ctx = dashboard
    workspace = ctx.workspaces[0]
    real_apply = combine.apply_combination
    holder: dict = {}

    def apply_then_stop(*args, **kwargs):
        # The dashboard stops while the apply runs: the apply completes, then the
        # cancellation reaches the step.
        holder["loop"].call_soon_threadsafe(holder["stop"].set)
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(combine, "apply_combination", apply_then_stop)
    holder["loop"] = asyncio.get_running_loop()
    holder["stop"] = asyncio.Event()
    launcher = Owned(_table())
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    await asyncio.wait_for(holder["stop"].wait(), 60)
    old = ctx.flow_starts
    await old.aclose()
    projection = await old.status(operation_id)
    ctx.flow_starts = _gateway(ctx)
    flow_id = projection["session_id"]
    # Applied exactly once; the attempt has no receipt and is never replayed.
    assert _files(workspace)["src/api/new.py"] == "n = 1\n"
    assert engine.receipts(ctx.store, flow_id) == []
    assert engine.unsettled_attempts(ctx.store, flow_id) == [(STEP, 1)]
    assert [r["status"] for r in _progress(ctx.store, flow_id) if r["event"] == "combine"] == [
        "applying"]
    assert "review" not in launcher.ids()
    ran = len(launcher.launches)
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert response.status == 409, _body(response)
    assert len(launcher.launches) == ran
    assert [r["status"] for r in _progress(ctx.store, flow_id) if r["event"] == "combine"] == [
        "applying"]


@linux
async def test_a_crashed_dashboard_editing_attempt_is_never_continued(dashboard, monkeypatch):
    ctx = dashboard
    launcher, _start_id, projection = await _stopped_mid_worker(ctx, monkeypatch)
    flow_id = projection["session_id"]
    flow = engine.flow_dir(ctx.store, flow_id)
    journal = flow / engine.JOURNAL
    lines = journal.read_text(encoding="utf-8").splitlines(keepends=True)
    assert json.loads(lines[-1])["event"] == "receipt"
    journal.write_text("".join(lines[:-1]), encoding="utf-8")
    (flow / "receipts" / f"{STEP}-1.json").unlink()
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


# --- the review: independence and the stale candidate ----------------------------------------


@linux
async def test_a_reviewer_sharing_the_workers_runtime_is_not_independent(dashboard, monkeypatch):
    ctx = dashboard
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write(_config(reviewer={"harness": "claude", "permissions": "readonly"}))
    preview = _body(await _preview(ctx))
    # The reviewer must be independent of the lead and the workers, as the engine checks.
    readiness = preview["readiness"]
    assert "flow.review_not_independent" in {r["code"] for r in readiness["diagnostics"]}
    assert {(r["reviewed"], r["decision"]) for r in readiness["reviews"]} == {
        ("lead", "not_independent"), ("coder", "not_independent")}
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert launcher.launches == [] and ctx.store.list_sessions() == []


@linux
async def test_a_workspace_edited_after_the_combine_is_a_stale_candidate(dashboard, monkeypatch):
    ctx = dashboard
    workspace = ctx.workspaces[0]
    real_packet = FlowRunner._review_packet

    async def edited_first(self, *args, **kwargs):
        (workspace / "README.md").write_text("a person edited this\n")
        return await real_packet(self, *args, **kwargs)

    monkeypatch.setattr(FlowRunner, "_review_packet", edited_first)
    launcher = Owned(_table())
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    done = await _done(ctx, operation_id)
    meta = ctx.store.load_meta(done["session_id"])
    assert meta["flow_stop"]["code"] == "flow.review_stale_candidate", meta["flow_stop"]
    assert "review" not in launcher.ids()
    assert STEP not in (meta.get("review_approvals") or {})
    assert meta["flow_state"] != "completed" and "acceptance_receipts" not in meta


# --- the copy a closure names ----------------------------------------------------------------


def test_an_editing_session_closure_names_only_the_copy_its_progress_recorded(tmp_path):
    from types import SimpleNamespace

    from garuda.flows.delegate_edit import _EditDelegate

    flow = tmp_path / "flow"
    names = [uuid.uuid4().hex for _ in range(3)]
    for name in names:
        (flow / "copies" / name / "work").mkdir(parents=True)
    (flow / "progress").mkdir()
    rows = [{"event": "copy", "attempt": 1, "label": "r1-api", "dir": names[0]},
            {"event": "copy", "attempt": 1, "label": "r1-web", "dir": names[1]},
            {"event": "copy", "attempt": 2, "label": "r1-api", "dir": names[2]}]
    (flow / "progress" / f"{STEP}-1.delegate.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows))
    run = _EditDelegate.__new__(_EditDelegate)
    run.runner = SimpleNamespace(dir=flow)
    run.step = {"id": STEP}
    run.attempt = 1
    run.copies_root = flow / "copies"

    def directory(label, name):
        return run._session_directory(SimpleNamespace(
            step_id=f"{STEP}:{label}", workspace=str(flow / "copies" / name / "work")))

    assert directory("r1-api", names[0]) == flow / "copies" / names[0] / "work"
    assert directory("r1-api", names[1]) is None  # another session's copy
    assert directory("r1-api", names[2]) is None  # another attempt's copy
    assert directory("r1-other", names[0]) is None  # a label with no recorded copy


def test_an_editing_session_closure_names_the_last_copy_recorded_for_its_label(tmp_path):
    """A label recorded twice in one attempt (a copy made again for the same session):
    only the last row names the copy the session runs in, never the earlier one."""
    from types import SimpleNamespace

    from garuda.flows.delegate_edit import _EditDelegate

    flow = tmp_path / "flow"
    first, last = uuid.uuid4().hex, uuid.uuid4().hex
    for name in (first, last):
        (flow / "copies" / name / "work").mkdir(parents=True)
    (flow / "progress").mkdir()
    rows = [{"event": "copy", "attempt": 1, "label": "lead-1", "dir": first},
            {"event": "copy", "attempt": 1, "label": "lead-1", "dir": last}]
    (flow / "progress" / f"{STEP}-1.delegate.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows))
    run = _EditDelegate.__new__(_EditDelegate)
    run.runner = SimpleNamespace(dir=flow)
    run.step = {"id": STEP}
    run.attempt = 1
    run.copies_root = flow / "copies"

    def directory(name):
        return run._session_directory(SimpleNamespace(
            step_id=f"{STEP}:lead-1", workspace=str(flow / "copies" / name / "work")))

    assert directory(last) == flow / "copies" / last / "work"
    assert directory(first) is None  # superseded by the later row


@linux
async def test_a_worker_forging_a_siblings_copy_row_quarantines_applying_nothing(
        dashboard, monkeypatch):
    """A worker appends a copy row naming its own copy for its sibling's label. The
    sibling's closure (bound to the sibling's real copy) then no longer names the copy
    the progress file last recorded for it, so it is unproved: the flow is quarantined,
    nothing is combined and no resume is admitted. Nothing falls back to the directory
    the session was launched in."""
    ctx = dashboard
    workspace = ctx.workspaces[0]
    forged = asyncio.Event()

    async def forger(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        progress = (engine.flow_dir(ctx.store, launch.flow_session) / "progress"
                    / f"{STEP}-1.delegate.jsonl")
        own = Path(launch.workspace).parent.name
        with progress.open("a") as handle:
            handle.write(json.dumps({"event": "copy", "attempt": 1, "label": "r1-api",
                                     "dir": own}) + "\n")
        forged.set()
        return StepResult(session, True, _block("notes", "web"), _closure(launch, session))

    async def sibling(launch, session):
        await asyncio.wait_for(forged.wait(), 30)
        (Path(launch.workspace) / "src/api/new.py").write_text("n = 1\n")
        return StepResult(session, True, _block("notes", "api"), _closure(launch, session))

    launcher = Owned(_table(**{f"{STEP}:r1-web": forger, f"{STEP}:r1-api": sibling}))
    before = _files(workspace)
    operation_id = await _started(ctx, monkeypatch, launcher, _config())
    done = await _done(ctx, operation_id)
    assert done["status"] == "quarantined", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_stop"]["code"] == "flow.cleanup_unproved", meta["flow_stop"]
    assert f"{STEP}:lead-2" not in launcher.ids() and "review" not in launcher.ids()
    assert _files(workspace) == before  # nothing combined
    assert [r for r in _progress(ctx.store, flow_id) if r["event"] == "combine"] == []
    assert _journal(ctx.store, flow_id) == [("intent", STEP, 1)]
    ran = len(launcher.launches)
    resume = await _call(ctx, RESUME, method="POST",
                         body={"operation_id": str(uuid.uuid4()), "session_id": flow_id})
    assert resume.status == 409, _body(resume)
    assert len(launcher.launches) == ran


# --- the session page draws the combine -------------------------------------------------------


def test_the_session_page_draws_an_editing_attempt_and_its_combine():
    from garuda.core import read_model
    from tests.test_web_flows import _render

    receipt = {"kind": "delegate", "delegate": {"mode": "edit", "lead": "lead",
                                                "worker": "coder", "max_workers": 2},
               "combine": {"status": "applied", "paths": 3, "patch_digest": "x", "tree": "y"},
               "members": [], "rounds": []}
    attempt = read_model._delegate_attempt(receipt)
    assert attempt["mode"] == "edit"
    assert attempt["combine"] == {"status": "applied", "reason": None, "code": None,
                                  "message": None, "paths": 3}
    research = read_model._delegate_attempt({"kind": "delegate", "delegate": {}})
    assert research["mode"] == "research" and research["combine"] is None
    refused = read_model._delegate_attempt({**receipt, "combine": {
        "status": "refused", "code": "flow.workspace_changed",
        "message": "<b>the admitted workspace identity changed</b>"}})
    script = r"""console.log(JSON.stringify(data.map(function (a) {
      return context.delegateAttemptHtml(a); })));"""
    applied, stopped, plain = _render(script, [attempt, refused, research])
    assert 'data-status="applied">combine: ' in applied and "(3 files changed)" in applied
    assert 'data-status="refused">combine: ' in stopped
    assert "flow.workspace_changed: &lt;b&gt;" in stopped and "<b>" not in stopped
    assert "combine:" not in plain
