"""Step ``retries`` in checked flows (#1207 part 1: ``approvals.owned_shapes``).

With ``approvals.owned_shapes: true`` in the user ``garuda.yaml``, a checked
``garuda flow run --check`` and a checked dashboard start run step ``retries``:
every attempt is its own owned worker with its own closure proof, intent, receipt
and evidence boundary; the next attempt starts only once the previous one is
settled; the flow's checks run once, on the final workspace; and a resume keeps
the attempt budget and the setting the flow started with. With the setting off
the refusal (``flow.retries_unsupported``) is exactly today's.

The engine tests drive the real checked flow service (owned evidence, the real
check under the Linux supervisor) with a fake owned launcher that publishes the
closures a real worker would.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from tests.test_web_flow_delegate import claude_cli as claude_cli  # noqa: F401 - fixture
from tests.test_web_flow_delegate import dashboard as dashboard  # noqa: F401 - fixture
from tests.test_web_flow_starts import _body, _call, _start_body, _status

linux = pytest.mark.skipif(sys.platform != "linux", reason="checked flows require Linux")

FLOW = "retry"
RESUME = "/api/scenarios/resume"
APPROVE = "verdict: approve\nfindings:\n- [minor] could be shorter"


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    return path


ROLES = {"planner": {"harness": "claude", "permissions": "smart"},
         "coder": {"harness": "claude", "permissions": "smart"},
         "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}


def _steps(retries=2, *, reviewed=False):
    plan = {"id": "plan", "role": "planner", "outputs": ["plan"], "retries": retries}
    if not reviewed:
        return [plan, {"id": "build", "role": "coder", "inputs": ["plan"]}]
    return [plan,
            {"id": "build", "role": "coder", "inputs": ["plan"], "outputs": ["patch"],
             "review": {"by": "reviewer", "max_rounds": 1}},
            {"id": "reviewer", "role": "reviewer", "write_policy": "no-edits",
             "inputs": ["patch"], "outputs": ["review"]}]


def _config(*, flag=True, steps=None, checks=None):
    config = {"version": 1, "roles": dict(ROLES),
              "flows": {FLOW: {"steps": steps or _steps()}}}
    if flag is not None:
        config["approvals"] = {"owned_shapes": flag}
    if checks:
        config["checks"] = checks
    return config


def _write(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


def _block(kind, text):
    return f'notes\n<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def _closure(launch, session, *, outcome="exited"):
    """The bound closure an owned worker publishes (the engine verifies every field)."""
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    return {"version": 1, "request_digest": "a" * 64, "session_id": session,
            "parent_id": launch.flow_session, "step_id": launch.step_id,
            "attempt": launch.attempt, "workspace_identity": _identity(launch.workspace),
            **({"operation_id": launch.operation_id} if launch.operation_id else {}),
            "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
            "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                        "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}


def _failed(launch, session):
    return StepResult(session, False, "", _closure(launch, session),
                      error="the model call failed")


def _ok(kind=None, text="done"):
    def answer(launch, session):
        return StepResult(session, True, _block(kind, text) if kind else text,
                          _closure(launch, session))
    return answer


class Owned:
    """A fake owned launcher: ``table[(step, attempt)]`` (or ``table[step]``) is a
    callable ``(launch, session) -> StepResult`` (async or not); it records every
    launch."""

    def __init__(self, table):
        self.table = table
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        session = str(uuid.uuid4())
        answer = self.table.get((launch.step_id, launch.attempt)) or self.table[launch.step_id]
        result = answer(launch, session)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    def ran(self):
        return [(launch.step_id, launch.attempt) for launch in self.launches]


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


async def _run(repo, check="true"):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().run(FLOW, "go", str(repo), checks=(check,))


async def _resume(flow_id):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().resume(flow_id)


def _journal(store, flow_id):
    return [(e["event"], e["step"], e["attempt"]) for e in engine.journal(store, flow_id)]


def _pairs(*attempts):
    return [entry for step, attempt in attempts
            for entry in (("intent", step, attempt), ("receipt", step, attempt))]


def _attempts(store, flow_id):
    return [(r["step"], r["attempt"], r["status"], (r.get("stop") or {}).get("code"))
            for r in engine.receipts(store, flow_id)]


# --- the setting ----------------------------------------------------------------------------


def test_the_setting_is_a_user_only_boolean_off_by_default():
    assert not gy.owned_shapes_enabled(gy.resolve(gy.parse(_config(flag=None)), None).config)
    assert not gy.owned_shapes_enabled(gy.resolve(gy.parse(_config(flag=False)), None).config)
    on = gy.resolve(gy.parse(_config()), None)
    assert gy.owned_shapes_enabled(on.config)
    assert on.provenance["approvals.owned_shapes"] == gy.USER
    with pytest.raises(gy.GarudaConfigError) as bad:
        gy.parse({"version": 1, "approvals": {"owned_shapes": "yes"}})
    assert "approvals.owned_shapes" in str(bad.value) and "must be true or false" in str(bad.value)
    project = gy.parse({"version": 1, "approvals": {"owned_shapes": True}})
    with pytest.raises(gy.GarudaConfigError) as widened:
        gy.resolve(gy.parse(_config(flag=None)), project)
    assert widened.value.code == "config.project_widening"
    assert "a project may turn owned flow shapes off, never on" in str(widened.value)
    # A project may turn it off.
    off = gy.parse({"version": 1, "approvals": {"owned_shapes": False}})
    resolved = gy.resolve(gy.parse(_config()), off)
    assert not gy.owned_shapes_enabled(resolved.config)
    assert resolved.provenance["approvals.owned_shapes"] == gy.PROJECT


def test_only_the_checked_refusal_is_lifted():
    assert engine.retries_refused(verification=True)
    assert not engine.retries_refused(verification=True, owned_shapes=True)
    assert not engine.retries_refused(verification=False)
    # A run parent, a queued background run (both owned parents) and quota recovery
    # still refuse with the setting on.
    for kwargs in ({"owned_parent": True}, {"quota_recovery": True}):
        assert engine.retries_refused(verification=False, owned_shapes=True, **kwargs)
        assert engine.retries_refused(verification=True, owned_shapes=True, **kwargs)


@pytest.mark.parametrize("kind", ["run-parent", "background", "quota"])
def test_unadmitted_owned_runs_never_read_the_setting(repo, kind):
    resolved = gy.resolve(gy.parse(_config()), None)
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=Owned({}))
    runner.verification_cli_checks = ()
    runner.operation_binding = {"workspace_identity": [0, 0]}
    if kind == "run-parent":
        runner.launch_kind = "run"
    elif kind == "background":
        runner.background_admission = object()
    else:
        runner.operation_binding = None
        runner.quota_recovery = object()
    runner.owned_flow = False
    assert runner._owned_shapes_admitted(resume=False) is False


# --- with the setting off, today's refusal ----------------------------------------------------


@linux
@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_a_checked_flow_refuses_retries_exactly_as_before(
        repo, monkeypatch, flag):
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(flag=flag))
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == engine.RETRIES_UNSUPPORTED
    assert str(stopped.value) == f"{engine.RETRIES_UNSUPPORTED}: {engine.RETRIES_UNSUPPORTED_MESSAGE}"
    assert launcher.launches == [] and SessionStore().list_sessions() == []
    from garuda.workspace.lease import LeaseStore

    assert LeaseStore().holders_of(repo) == [] and LeaseStore().possibly_live_holders() == []


@linux
async def test_with_the_setting_off_the_dashboard_blocker_and_digest_are_unchanged(dashboard):
    ctx = dashboard
    previews = []
    for flag in (None, False):
        _write(_config(flag=flag, checks=[{"run": "true"}]))
        previews.append(await _preview(ctx))
    absent, off = previews
    for preview in previews:
        authority = preview["authority"]
        assert authority["can_start"] is False
        assert "owned_shapes" not in authority["envelope"]["flow"]
        (row,) = [r for r in authority["diagnostics"] if r["code"] == engine.RETRIES_UNSUPPORTED]
        assert row == {
            "code": engine.RETRIES_UNSUPPORTED,
            "message": ("Step plan sets retries: 2, which a checked flow runs only with "
                        "approvals.owned_shapes: true: its evidence and resume checkpoint "
                        "assume a stopped attempt ends the run."),
            "fix": ("Set approvals.owned_shapes: true in your user garuda.yaml, or remove the "
                    f"step's retries or the checks; `garuda flow run {FLOW}` without --check "
                    "runs them."),
            "level": "error"}
    assert absent["authority"]["digest"] == off["authority"]["digest"]
    assert absent["authority"]["diagnostics"] == off["authority"]["diagnostics"]


# --- with the setting on, from the CLI ---------------------------------------------------------


@linux
async def test_a_checked_flow_retries_each_attempt_as_its_own_proved_worker(repo, monkeypatch):
    store = SessionStore()

    def second(launch, session):
        # The previous attempt is settled, with its evidence boundary, before this launch.
        rows = engine.receipts(store, launch.flow_session)
        assert [(r["step"], r["attempt"], r["status"]) for r in rows] == [("plan", 1, "stopped")]
        assert rows[0]["evidence_boundary"]["boundary_digest"]
        # Its own intent is the only entry after the previous attempt's pair.
        assert _journal(store, launch.flow_session) == [*_pairs(("plan", 1)),
                                                        ("intent", "plan", 2)]
        return _ok("plan", "1. edit a.txt")(launch, session)

    launcher = Owned({("plan", 1): _failed, ("plan", 2): second, "build": _ok()})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    flow_id = outcome.flow.flow_session
    assert launcher.ran() == [("plan", 1), ("plan", 2), ("build", 1)]
    assert sorted(_attempts(store, flow_id)) == [("build", 1, "done", None),
                                                 ("plan", 1, "stopped", "flow.step_failed"),
                                                 ("plan", 2, "done", None)]
    assert _journal(store, flow_id) == _pairs(("plan", 1), ("plan", 2), ("build", 1))
    for row in engine.receipts(store, flow_id):
        assert row["closure"]["attempt"] == row["attempt"]
        assert row["closure"]["step_id"] == row["step"]
        assert row["evidence_boundary"]["boundary_digest"]
    assert engine.RETRY_NOTE in launcher.launches[1].prompt
    assert engine.RETRY_NOTE not in launcher.launches[0].prompt
    assert engine.RETRY_NOTE not in launcher.launches[2].prompt
    meta = store.load_meta(flow_id)
    assert meta["flow_owned_shapes"] is True
    assert meta["flow_state"] == "completed"
    # The checks ran once, on the final workspace.
    assert len(meta["acceptance_receipts"]) == 1


@linux
async def test_an_unproved_attempt_quarantines_and_is_never_retried(repo, monkeypatch):
    def unproved(launch, session):
        return StepResult(session, False, "", None, error="no closure")

    launcher = Owned({("plan", 1): unproved, "plan": _ok("plan", "p"), "build": _ok()})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    assert store.load_meta(flow_id)["flow_state"] == "quarantined"
    assert launcher.ran() == [("plan", 1)]
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [("plan", 1)]
    try:
        resumed = await _resume(flow_id)
    except Exception:  # noqa: BLE001 - a refusal; nothing may launch
        pass
    else:
        assert not resumed.flow.completed
    assert launcher.ran() == [("plan", 1)]


def _interrupting(started: asyncio.Event):
    """An attempt that runs until cancelled, then reports its tree closed."""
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


@linux
async def test_an_interrupted_retry_resumes_with_the_recorded_setting_and_budget(
        repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned({("plan", 1): _failed, ("plan", 2): _interrupting(started),
                      ("plan", 3): _ok("plan", "p"), "build": _ok()})
    _install(monkeypatch, launcher)
    _write(_config())
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    await asyncio.sleep(.1)
    task.cancel()
    outcome = await task  # settled, not cancelled
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_resume_checkpoint"]
    assert meta["flow_owned_shapes"] is True
    assert sorted(_attempts(store, flow_id)) == [
        ("plan", 1, "stopped", "flow.step_failed"),
        ("plan", 2, "stopped", engine.INTERRUPTED_STOP)]

    # The resume uses the value the flow recorded, never the live setting.
    monkeypatch.setattr(gy, "owned_shapes_enabled", lambda _config: False)
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert resumed.state["verification"]["status"] == "passed"
    assert launcher.ran() == [("plan", 1), ("plan", 2), ("plan", 3), ("build", 1)]
    assert _journal(store, flow_id) == _pairs(("plan", 1), ("plan", 2), ("plan", 3),
                                              ("build", 1))
    assert {(r["step"], r["attempt"]) for r in engine.receipts(store, flow_id)} == {
        ("plan", 1), ("plan", 2), ("plan", 3), ("build", 1)}
    assert all(r["evidence_boundary"]["boundary_digest"] for r in engine.receipts(store, flow_id))


@linux
async def test_a_resume_after_the_retries_ran_out_runs_exactly_one_more_attempt(
        repo, monkeypatch):
    launcher = Owned({("plan", 1): _failed, ("plan", 2): _failed, ("plan", 3): _failed,
                      "build": _ok()})
    _install(monkeypatch, launcher)
    _write(_config(steps=_steps(retries=1)))
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.step_failed"
    flow_id = outcome.flow.flow_session
    assert launcher.ran() == [("plan", 1), ("plan", 2)]
    resumed = await _resume(flow_id)
    assert resumed.flow.stopped.code == "flow.step_failed"
    assert launcher.ran() == [("plan", 1), ("plan", 2), ("plan", 3)]
    assert _journal(SessionStore(), flow_id) == _pairs(("plan", 1), ("plan", 2), ("plan", 3))


@linux
async def test_a_review_approval_binds_the_build_attempt_not_a_plan_attempt(repo, monkeypatch):
    def build(launch, session):
        (Path(launch.workspace) / "b.txt").write_text("b\n")
        return StepResult(session, True, _block("patch", "added b.txt"),
                          _closure(launch, session))

    launcher = Owned({("plan", 1): _failed, "plan": _ok("plan", "p"), "build": build,
                      "reviewer": _ok("review", APPROVE)})
    _install(monkeypatch, launcher)
    _write(_config(steps=_steps(retries=1, reviewed=True)))
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    assert launcher.ran() == [("plan", 1), ("plan", 2), ("build", 1), ("reviewer", 1)]
    approval = store.load_meta(flow_id)["review_approvals"]["build"]
    receipts = engine.receipts(store, flow_id)
    (built,) = [r for r in receipts if r["step"] == "build"]
    assert approval["candidate"]["step"] == "build"
    assert approval["candidate"]["attempt"] == built["attempt"] == 1
    assert approval["candidate"]["session_id"] == built["session_id"]
    assert approval["packet_digest"] == approval["history"][-1]["packet_digest"]
    # The reviewer's packet named the build attempt as its candidate.
    assert approval["history"][-1]["candidate"]["attempt"] == built["attempt"]
    resolved = gy.resolve(gy.parse(_config(steps=_steps(retries=1, reviewed=True))), None)
    runner = FlowRunner(store, repo, FLOW, resolved.config["flows"][FLOW], resolved, task="go",
                        launcher=launcher)
    runner._review_approvals = {"build": approval}
    steps = resolved.config["flows"][FLOW]["steps"]
    assert runner._review_approved(steps[1], steps[2], receipts)


# --- with the setting on, from the dashboard -----------------------------------------------


INPUTS = {"flow": FLOW, "goal": "go"}


async def _preview(ctx):
    response = await _call(ctx, "/api/scenarios/preview", method="POST", body={
        "starter_id": "run-flow", "workspace": 0, "inputs": INPUTS})
    assert response.status == 200, _body(response)
    return _body(response)


async def _start(ctx, preview):
    operation_id = str(uuid.uuid4())
    response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start_body(
        preview, operation_id, starter="run-flow", inputs=INPUTS))
    assert response.status in {201, 202}, _body(response)
    return operation_id


@linux
async def test_a_checked_dashboard_start_runs_retries_with_the_setting_on(
        dashboard, monkeypatch):
    ctx = dashboard
    checks = [{"run": "true"}]
    _write(_config(flag=False, checks=checks))
    off = await _preview(ctx)
    _write(_config(checks=checks))
    preview = await _preview(ctx)
    authority = preview["authority"]
    assert authority["can_start"], authority["diagnostics"]
    assert authority["envelope"]["flow"]["owned_shapes"] is True
    assert authority["digest"] != off["authority"]["digest"]

    launcher = Owned({("plan", 1): _failed, "plan": _ok("plan", "p"), "build": _ok()})
    _install(monkeypatch, launcher)
    operation_id = await _start(ctx, preview)
    done = await _status(ctx, operation_id, {"terminal", "quarantined", "uncertain"}, timeout=120)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    flow_id = done["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["state"]["verification"]["status"] == "passed"
    assert meta["flow_owned_shapes"] is True
    assert launcher.ran() == [("plan", 1), ("plan", 2), ("build", 1)]
    assert _journal(ctx.store, flow_id) == _pairs(("plan", 1), ("plan", 2), ("build", 1))
    workspace = _identity(ctx.workspaces[0])
    for row in engine.receipts(ctx.store, flow_id):
        assert row["closure"]["attempt"] == row["attempt"]
        assert row["closure"]["workspace_identity"] == workspace
        assert row["evidence_boundary"]["boundary_digest"]
    # The flow runs under the dashboard operation that started it (plain owned steps
    # carry no operation id of their own; only delegate sessions do).
    assert meta["flow_operation"]["operation_id"] == operation_id


@linux
async def test_stopping_the_dashboard_mid_attempt_and_owned_resume_continues(
        dashboard, monkeypatch):
    from garuda.scenarios.gateway import FlowStartGateway

    ctx = dashboard
    started = asyncio.Event()
    launcher = Owned({("plan", 1): _failed, ("plan", 2): _interrupting(started),
                      "plan": _ok("plan", "p"), "build": _ok()})
    _install(monkeypatch, launcher)
    _write(_config(checks=[{"run": "true"}]))
    operation_id = await _start(ctx, await _preview(ctx))
    await asyncio.wait_for(started.wait(), 30)
    await asyncio.sleep(.2)
    old = ctx.flow_starts
    await old.aclose()  # the dashboard stops: its running operations are cancelled
    projection = await old.status(operation_id)
    ctx.flow_starts = FlowStartGateway(store=ctx.store, workspaces=ctx.workspaces,
                                       max_permission="smart", approvals=ctx.live.approvals,
                                       admission_wait=5.0)
    assert projection["status"] == "terminal" and projection["outcome"] == "stopped", projection
    flow_id = projection["session_id"]
    meta = ctx.store.load_meta(flow_id)
    assert meta["flow_stop"]["code"] == engine.INTERRUPTED_STOP
    assert engine.unsettled_attempts(ctx.store, flow_id) == []

    resume_id = str(uuid.uuid4())
    response = await _call(ctx, RESUME, method="POST",
                           body={"operation_id": resume_id, "session_id": flow_id})
    assert response.status in {201, 202}, _body(response)
    done = await _status(ctx, resume_id, {"terminal", "quarantined", "uncertain"}, timeout=120)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    meta = ctx.store.load_meta(flow_id)
    assert meta["state"]["verification"]["status"] == "passed"
    assert launcher.ran() == [("plan", 1), ("plan", 2), ("plan", 3), ("build", 1)]
    assert _journal(ctx.store, flow_id) == _pairs(("plan", 1), ("plan", 2), ("plan", 3),
                                                  ("build", 1))
    # The resume operation continued the same flow, under its recorded start.
    assert done["session_id"] == flow_id
    assert meta["flow_owned_shapes"] is True


@linux
async def test_with_protections_on_a_checked_retry_is_told_how_its_last_attempt_failed(
        repo, monkeypatch):
    """#1204's facts note reaches a checked flow's retried attempt (flows.protections on)."""
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  protections: true\n")
    launcher = Owned({("plan", 1): _failed, "plan": _ok("plan", "p"), "build": _ok()})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    first, second = launcher.launches[0], launcher.launches[1]
    assert (first.step_id, first.attempt, second.step_id, second.attempt) == ("plan", 1, "plan", 2)
    assert engine.RETRY_NOTE not in first.prompt
    assert engine.RETRY_NOTE in second.prompt
    assert "stop code flow.step_failed" in second.prompt
    assert "Garuda's record of attempt 1" in second.prompt


@linux
@pytest.mark.parametrize("first", [False, True])
async def test_turning_the_setting_over_after_a_preview_refuses_the_start(dashboard, first):
    """flows.protections gives a checked flow's read-only step a default retry only
    while approvals.owned_shapes admits retries; no step names retries, so the preview
    binds the setting itself: turning it on or off after the preview refuses the start."""
    ctx = dashboard
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  protections: true\n")
    steps = [{"id": "plan", "role": "reviewer", "outputs": ["plan"]},  # native, no-edits
             {"id": "build", "role": "coder", "inputs": ["plan"]}]
    checks = [{"run": "true"}]
    _write(_config(flag=not first, steps=steps, checks=checks))
    other = await _preview(ctx)
    _write(_config(flag=first, steps=steps, checks=checks))
    preview = await _preview(ctx)
    assert preview["authority"]["can_start"], preview["authority"]["diagnostics"]
    assert ("owned_shapes" in preview["authority"]["envelope"]["flow"]) is first
    # The authority itself binds the setting (on main both digests were equal).
    assert preview["authority"]["digest"] != other["authority"]["digest"]
    _write(_config(flag=not first, steps=steps, checks=checks))
    response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start_body(
        preview, str(uuid.uuid4()), starter="run-flow", inputs=INPUTS))
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] in {"starter.preview_changed",
                                                "starter.authority_changed"}
