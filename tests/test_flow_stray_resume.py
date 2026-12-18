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
