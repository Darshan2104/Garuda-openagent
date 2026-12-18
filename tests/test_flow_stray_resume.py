"""A resume never accepts a read-only step's stray change (#1217).

A read-only step that writes anyway stops the flow with ``flow.no_edits_changed``;
a resume refuses, launching nothing, while that change is still there, and runs
the step again once the user has removed or restored each path.
"""

import uuid

from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.flows.engine import StepResult
from tests.test_flows import Fake, _block, _git, _plan, _runner
from tests.test_flows import repo as repo  # noqa: F401 - fixture
from tests.test_web_flow_starts import write_context as write_context  # noqa: F401 - fixture


async def _build(launch):
    return StepResult(str(uuid.uuid4()), True, _block("patch", "x"))


def _sneaky(path, text="x"):
    async def plan(launch):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return StepResult(str(uuid.uuid4()), True, _block("plan", "p"))
    return plan


def _state(flow_id):
    store = SessionStore()
    return (engine.journal(store, flow_id), engine.receipts(store, flow_id),
            store.load_meta(flow_id))


async def _refused_resume(repo, flow_id, named):
    journal, receipts, _meta = _state(flow_id)
    fake = Fake(repo, {"plan": _plan, "build": _build})
    result = await _runner(repo, fake, flow_session=flow_id).run(resume=True)
    assert result.stopped is not None and result.stopped.code == "flow.no_edits_changed"
    assert result.stopped.step == "plan"
    assert named in str(result.stopped) and "still there" in str(result.stopped)
    assert f"`garuda flow resume {flow_id}`" in str(result.stopped)
    assert fake.launches == []  # nothing launched
    after_journal, after_receipts, meta = _state(flow_id)
    assert after_journal == journal and after_receipts == receipts  # no intent, no receipt
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == "flow.no_edits_changed"
    assert named in meta["flow_stop"]["message"]


async def _resume_completes(repo, flow_id):
    fake = Fake(repo, {"plan": _plan, "build": _build})
    result = await _runner(repo, fake, flow_session=flow_id).run(resume=True)
    assert result.completed, result.stopped
    assert [launch.step_id for launch in fake.launches] == ["plan", "build"]
    assert [(r["step"], r["attempt"], r["status"]) for r in result.receipts] == [
        ("plan", 1, "stopped"), ("plan", 2, "done"), ("build", 1, "done")]
    assert SessionStore().load_meta(flow_id)["flow_state"] == "completed"


async def test_an_added_stray_file_is_named_and_blocks_the_resume_until_removed(repo):
    sneaky = repo / "sneaky.txt"
    result = await _runner(repo, Fake(repo, {"plan": _sneaky(sneaky)})).run()
    flow_id = result.flow_session
    assert result.stopped.code == "flow.no_edits_changed"
    message = str(result.stopped)
    assert "sneaky.txt (added)" in message
    assert f"`garuda flow resume {flow_id}`" in message
    assert "Garuda reverted nothing" in message
    (receipt,) = result.receipts
    assert receipt["no_edits"]["stray"] == [
        {"path": "sneaky.txt", "before": None, "after": receipt["no_edits"]["stray"][0]["after"]}]

    await _refused_resume(repo, flow_id, "sneaky.txt (added)")
    await _refused_resume(repo, flow_id, "sneaky.txt (added)")  # still resumable, still refused
    assert sneaky.exists()  # never reverted

    sneaky.unlink()
    await _resume_completes(repo, flow_id)


async def test_a_changed_tracked_file_blocks_the_resume_until_restored(repo):
    tracked = repo / "a.txt"
    original = tracked.read_text()
    result = await _runner(repo, Fake(repo, {"plan": _sneaky(tracked, "tampered\n")})).run()
    flow_id = result.flow_session
    assert "a.txt (changed)" in str(result.stopped)

    await _refused_resume(repo, flow_id, "a.txt (changed)")
    assert tracked.read_text() == "tampered\n"

    tracked.write_text(original)
    await _resume_completes(repo, flow_id)


async def test_a_stray_file_in_an_existing_directory_is_cleared_by_deleting_it(repo):
    (repo / "docs").mkdir()
    (repo / "docs" / "keep.md").write_text("keep\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "docs")
    sneaky = repo / "docs" / "sneaky.txt"
    result = await _runner(repo, Fake(repo, {"plan": _sneaky(sneaky)})).run()
    flow_id = result.flow_session
    message = str(result.stopped)
    assert "docs/sneaky.txt (added)" in message
    assert "docs (changed)" not in message

    await _refused_resume(repo, flow_id, "docs/sneaky.txt (added)")

    sneaky.unlink()
    await _resume_completes(repo, flow_id)


# --- delegate, worktree, dashboard, checked and retries (#1217, part 2) ----------------


async def test_a_delegate_worker_write_is_named_and_blocks_the_resume_until_removed(repo):
    from tests import test_flow_delegate as dl

    sneaky = repo / "sneaky.txt"

    async def writer(launch):
        sneaky.write_text("x")
        return dl._ok(dl._notes("r1-eu"))

    config = dl._config(cite=False)
    script = dl.Script({"research:lead-1": dl._tasks("eu"), "research:r1-eu": writer,
                        "research:lead-2": dl._block("summary", "done")})
    result = await dl._runner(repo, script, config).run()
    flow_id = result.flow_session
    assert result.stopped.code == "flow.no_edits_changed"
    message = str(result.stopped)
    assert "sneaky.txt (added)" in message and "Garuda reverted nothing" in message
    assert f"`garuda flow resume {flow_id}`" in message

    journal, receipts, _meta = _state(flow_id)
    script = dl.Script({})
    refused = await dl._runner(repo, script, config, flow_session=flow_id).run(resume=True)
    assert refused.stopped.code == "flow.no_edits_changed"
    assert "sneaky.txt (added)" in str(refused.stopped) and "still there" in str(refused.stopped)
    assert script.launches == []  # nothing launched
    assert _state(flow_id)[:2] == (journal, receipts)  # no intent, no receipt
    assert sneaky.exists()  # never reverted

    sneaky.unlink()
    script = dl.Script({"research:lead-1": dl._tasks("eu"),
                        "research:lead-2": dl._block("summary", "done")})
    resumed = await dl._runner(repo, script, config, flow_session=flow_id).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert script.ids()[0] == "research:lead-1"
    assert [(r["step"], r["attempt"], r["status"]) for r in resumed.receipts] == [
        ("research", 1, "stopped"), ("research", 2, "done")]


def test_a_worktree_flow_stray_file_is_refused_in_the_worktree_until_removed(
        repo, monkeypatch, capsys):
    from pathlib import Path

    from tests import test_flow_worktrees as wt

    wt._config()
    before = wt._state(repo)
    sneaky = {"on": True}

    class Sneaky(wt.Steps):
        async def __call__(self, launch):
            if launch.step_id == "plan" and sneaky["on"]:
                (Path(launch.workspace) / "sneaky.txt").write_text("x")
            return await super().__call__(launch)

    monkeypatch.setattr("garuda.flows.launch.launch_step", Sneaky())
    code, out = wt._run(monkeypatch, capsys, "flow", "run", "wt", "-t", "ship it",
                        "--workspace", str(repo))
    assert code == 3, out
    flow_id = wt._flow_id(out)
    store = SessionStore()
    worktree = Path(store.load_meta(flow_id)["worktree"])
    message = store.load_meta(flow_id)["flow_stop"]["message"]
    assert store.load_meta(flow_id)["flow_stop"]["code"] == "flow.no_edits_changed"
    assert str(worktree) in message and "sneaky.txt (added)" in message
    assert (worktree / "sneaky.txt").exists()
    assert not (repo / "sneaky.txt").exists() and wt._state(repo) == before

    journal, receipts, _meta = _state(flow_id)
    sneaky["on"] = False
    steps = wt.Steps()
    monkeypatch.setattr("garuda.flows.launch.launch_step", steps)
    code, out = wt._run(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code != 0, out
    assert "sneaky.txt (added)" in out and "still there" in out
    assert steps.launches == []
    assert _state(flow_id)[:2] == (journal, receipts)
    assert (worktree / "sneaky.txt").exists()

    (worktree / "sneaky.txt").unlink()
    code, out = wt._run(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out
    assert [(launch.step_id, launch.workspace) for launch in steps.launches] == [
        ("plan", str(worktree)), ("build", str(worktree)), ("polish", str(worktree))]
    assert wt._state(repo) == before


def _changed_check(tmp_path):
    from garuda.workspace.no_edits import NoEditsGuard

    tmp_path.mkdir(parents=True, exist_ok=True)
    guard = NoEditsGuard(tmp_path)
    (tmp_path / "sneaky.txt").write_text("x")
    return guard.check()


def test_a_dashboard_flow_stray_stop_says_to_start_a_new_flow(repo, tmp_path):
    from garuda.flows import stray_changes

    runner = _runner(repo, Fake(repo, {}))
    runner.operation_binding = {"operation_id": str(uuid.uuid4())}  # owned, without checks
    hint = runner._stray_next_step()
    assert "start a new flow from the dashboard" in hint and "a resume refuses" not in hint
    message = stray_changes.stop_message(_changed_check(tmp_path / "ws"), tmp_path / "ws", hint)
    assert "sneaky.txt (added)" in message and "start a new flow from the dashboard" in message
    assert "a resume refuses" not in message and "garuda flow resume" not in message


def test_a_checked_flow_stray_stop_says_to_start_a_new_flow(repo, tmp_path):
    from garuda.flows import stray_changes

    runner = _runner(repo, Fake(repo, {}))
    runner.verification_cli_checks = ("true",)
    hint = runner._stray_next_step()
    assert "start a new flow (`garuda flow run pbr`)" in hint and "a resume refuses" not in hint
    message = stray_changes.stop_message(_changed_check(tmp_path / "ws"), tmp_path / "ws", hint)
    assert "garuda flow run pbr" in message and "a resume refuses" not in message
    assert "garuda flow resume" not in message
    # A checked flow keeps no checkpoint for this stop: its resume never runs the step.
    assert "flow.no_edits_changed" not in engine.RESUMABLE_CHECKED_STOPS


async def test_a_dashboard_flow_stray_stop_is_not_resumed(write_context, monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    from garuda.flows import stray_changes
    from garuda.flows.service import FlowExecutionService
    from tests.test_web_flow_resume import RESUME, _body, _call, _resume_body, _stopped_owned_flow

    ctx = write_context
    _start_id, session = await _stopped_owned_flow(ctx, monkeypatch)
    calls = 0

    async def counted(_service, *_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("a refused resume reached the flow service")

    monkeypatch.setattr(FlowExecutionService, "resume_prepared", counted)
    flow = ctx.store.session_dir(session) / "flow"
    (receipt_path,) = (flow / "receipts").glob("*.json")
    receipt = json.loads(receipt_path.read_text())
    # The stop an owned runner records for a read-only step's stray change.
    check = _changed_check(tmp_path / "ws")
    owned = SimpleNamespace(operation_binding={"operation_id": str(uuid.uuid4())},
                            verification_cli_checks=None, flow_session=session, name="pbr")
    message = stray_changes.stop_message(check, tmp_path / "ws",
                                         engine.FlowRunner._stray_next_step(owned))
    assert "sneaky.txt (added)" in message
    assert "start a new flow from the dashboard" in message
    assert "a resume refuses" not in message and "garuda flow resume" not in message
    receipt["stop"] = {"code": "flow.no_edits_changed", "message": message}
    receipt["no_edits"] = check.record()
    receipt_path.write_text(json.dumps(receipt))
    ctx.store.update_meta(session, {"flow_stop": {
        "code": "flow.no_edits_changed", "step": receipt["step"], "message": message}})
    journal = (flow / engine.JOURNAL).read_text()

    response = await _call(ctx, RESUME, method="POST", body=_resume_body(session))
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "flow.stop_not_resumable"
    assert calls == 0
    assert (flow / engine.JOURNAL).read_text() == journal
    assert ctx.store.load_meta(session)["flow_state"] == "stopped"


async def test_a_retried_read_only_step_stops_on_its_first_stray_change(repo):
    from tests.test_flows import RETRY_CONFIG

    fake = Fake(repo, {"plan": _sneaky(repo / "sneaky.txt"), "build": _build})
    result = await _runner(repo, fake, config=RETRY_CONFIG).run()
    flow_id = result.flow_session
    assert result.stopped.code == "flow.no_edits_changed"
    assert "sneaky.txt (added)" in str(result.stopped)
    assert len(fake.launches) == 1  # never retried
    intents = [e for e in engine.journal(SessionStore(), flow_id) if e["event"] == "intent"]
    assert [(e["step"], e["attempt"]) for e in intents] == [("plan", 1)]
    assert [(r["step"], r["attempt"]) for r in result.receipts] == [("plan", 1)]
    assert "flow.no_edits_changed" not in engine.RETRYABLE_STOPS

    fake = Fake(repo, {"plan": _plan, "build": _build})
    refused = await _runner(repo, fake, config=RETRY_CONFIG, flow_session=flow_id).run(resume=True)
    assert refused.stopped.code == "flow.no_edits_changed" and fake.launches == []
