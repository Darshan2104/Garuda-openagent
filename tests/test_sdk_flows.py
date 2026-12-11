"""`garuda.sdk.Flows`: run, follow, read and resume flows from Python (#996).

The engine, store, flow service and CLI run for real; only the step launcher
is a fake (no model, no provider key). A flow started from Python is shown and
resumed by `garuda flow show/resume`, and the reverse.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

import pytest

from garuda.sdk import (
    FlowConfigInvalid,
    FlowNotFound,
    FlowNotResumable,
    FlowRefused,
    Flows,
    WorkspaceMissing,
)
from tests.test_flow_started_line import LAUNCH, _cli, unchecked  # noqa: F401  (fixture)
from tests.test_flows import repo  # noqa: F401  (fixture)


def _kinds(events):
    return [(e.kind, e.step, e.attempt, e.status) for e in events]


def test_a_flow_run_from_python_is_shown_and_resumed_by_the_cli(repo, unchecked, monkeypatch,  # noqa: F811
                                                                 capsys):
    unchecked["fail"].add(("build", 1))
    events = []
    flows = Flows(repo)

    # Sync tests: the CLI runs its own event loop (asyncio.run).
    result = asyncio.run(flows.run("pb", "ship it", on_event=events.append))

    assert result.state == "stopped" and not result.completed
    assert result.stop.code == "flow.step_failed" and result.stop.step == "build"
    assert [(s.step, s.attempt, s.status) for s in result.steps] == [
        ("plan", 1, "done"), ("build", 1, "stopped")]
    plan = result.steps[0]
    assert plan.outputs == ("plan",) and plan.role == "planner" and plan.runtime == "native"
    assert type(plan.duration_ms) is int and plan.session_id
    assert result.steps[1].stop.code == "flow.step_failed"
    assert result.receipts[0]["step"] == "plan"
    assert result.name == "pb" and result.task == "ship it"
    assert result.verification["status"] == "unavailable"
    assert _kinds(events) == [
        ("started", None, None, None),
        ("step_started", "plan", 1, None), ("step_finished", "plan", 1, "done"),
        ("step_started", "build", 1, None), ("step_finished", "build", 1, "stopped"),
        ("finished", None, None, "stopped")]
    assert events[-1].code == "flow.step_failed"
    assert {e.flow_id for e in events} == {result.flow_id}

    # The CLI sees the same flow session, with the same trajectory.
    code, out, err = _cli(monkeypatch, capsys, "flow", "show", result.flow_id, "--json",
                          "--workspace", str(repo))
    assert code == 0, err
    shown = json.loads(out)
    assert shown["state"] == "stopped" and shown["stop"]["code"] == "flow.step_failed"
    assert shown == json.loads(json.dumps(flows.trajectory(result.flow_id), default=str))
    code, out, _err = _cli(monkeypatch, capsys, "flow", "show", "--json",
                           "--workspace", str(repo))
    assert json.loads(out)["flows"][0]["flow_session"] == result.flow_id

    code, out, err = _cli(monkeypatch, capsys, "flow", "resume", result.flow_id,
                          "--workspace", str(repo))
    assert code == 0, out + err
    assert json.loads(out.splitlines()[-1]) == {"flow_session": result.flow_id,
                                                "state": "completed"}
    after = flows.get(result.flow_id)
    assert after.completed and after.stop is None
    assert [(s.step, s.attempt, s.status) for s in after.steps] == [
        ("plan", 1, "done"), ("build", 1, "stopped"), ("build", 2, "done")]


def test_a_flow_run_by_the_cli_is_read_and_resumed_from_python(repo, unchecked, monkeypatch,  # noqa: F811
                                                               capsys):
    unchecked["fail"].add(("build", 1))
    code, out, err = _cli(monkeypatch, capsys, "flow", "run", "pb", "-t", "ship it",
                          "--workspace", str(repo))
    assert code == 3, out + err
    flow_id = json.loads(out.splitlines()[-1])["flow_session"]
    flows = Flows(repo)

    (summary,) = flows.list_flows()
    assert summary.flow_id == flow_id and summary.name == "pb"
    assert summary.flow_state == "stopped" and summary.task == "ship it"
    stopped = flows.get(flow_id[:8])  # a unique prefix, as for the CLI
    assert stopped.flow_id == flow_id and stopped.stop.code == "flow.step_failed"

    async def resume():
        run = await flows.resume(flow_id)
        assert run.flow_id == flow_id
        events = [event async for event in run.events()]
        return events, await run.wait()

    events, result = asyncio.run(resume())

    assert result.completed and result.flow_id == flow_id
    # Only this resume's attempt is reported: a resume never replays a receipted step.
    assert _kinds(events) == [
        ("started", None, None, None),
        ("step_started", "build", 2, None), ("step_finished", "build", 2, "done"),
        ("finished", None, None, "completed")]
    code, out, _err = _cli(monkeypatch, capsys, "flow", "show", flow_id,
                           "--workspace", str(repo))
    assert code == 0 and out.splitlines()[0] == "flow pb: completed"


async def test_start_reports_the_flow_id_before_the_first_step(repo, unchecked):  # noqa: F811
    seen = {}
    flows = Flows(repo)

    def during_build(launch):
        seen["build_flow"] = launch.flow_session

    unchecked["during_build"] = during_build
    run = await flows.start("pb", "ship it")
    assert run.flow_id
    result = await run.wait()
    assert result.completed and run.done
    assert seen["build_flow"] == run.flow_id == result.flow_id
    kinds = [e.kind async for e in run.events()]  # replayed from the start after the end
    assert kinds[0] == "started" and kinds[-1] == "finished"
    assert kinds.index("started") < kinds.index("step_started")


async def test_an_async_callback_runs_and_a_raising_one_is_detached(repo, unchecked):  # noqa: F811
    received = []

    async def collect(event):
        received.append(event.kind)

    result = await Flows(repo).run("pb", "ship it", on_event=collect)
    assert result.completed and received[0] == "started" and "finished" in received

    calls = []

    def broken(event):
        calls.append(event.kind)
        raise RuntimeError("consumer bug")

    result = await Flows(repo).run("pb", "again", on_event=broken)
    assert result.completed and calls == ["started"]


_COMPLETED = [
    ("started", None, None, None),
    ("step_started", "plan", 1, None), ("step_finished", "plan", 1, "done"),
    ("step_started", "build", 1, None), ("step_finished", "build", 1, "done"),
    ("finished", None, None, "completed")]


async def test_an_async_callback_gets_every_event_in_order_before_run_returns(  # #1034
        repo, unchecked):  # noqa: F811
    received = []
    delays = iter([0.06, 0.05, 0.04, 0.03, 0.02, 0.01])

    async def slow(event):
        # Each later event's work is shorter, so concurrent delivery would reorder them.
        await asyncio.sleep(next(delays, 0.0))
        received.append(event)

    result = await Flows(repo).run("pb", "ship it", on_event=slow)
    assert result.completed
    assert _kinds(received) == _COMPLETED  # all delivered, in order, when run() returns


def test_an_async_callback_gets_finished_under_asyncio_run(repo, unchecked):  # noqa: F811, #1034
    received, cancelled = [], []

    async def forward(event):
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            cancelled.append(event.kind)
            raise
        received.append(event)

    async def main():
        return await Flows(repo).run("pb", "ship it", on_event=forward)

    assert asyncio.run(main()).completed
    assert _kinds(received) == _COMPLETED and cancelled == []


async def test_a_raising_async_callback_is_detached_after_it_awaited(repo, unchecked):  # noqa: F811
    calls = []

    async def broken(event):
        await asyncio.sleep(0.01)
        calls.append(event.kind)
        raise RuntimeError("consumer bug")

    result = await Flows(repo).run("pb", "ship it", on_event=broken)
    assert result.completed and calls == ["started"]


async def test_a_garuda_yaml_path_names_its_project(repo, unchecked):  # noqa: F811
    (repo / "garuda.yaml").write_text("version: 1\n")
    result = await Flows(repo / "garuda.yaml").run("pb", "ship it")
    assert result.completed
    assert Flows(repo / "garuda.yaml").workspace == str(repo)
    other = repo / "other.yaml"
    other.write_text("version: 1\n")
    with pytest.raises(FlowConfigInvalid) as refused:
        Flows(other)
    assert refused.value.code == "config.not_project_file"


def test_an_invalid_garuda_yaml_is_refused_as_by_the_cli(repo, unchecked,  # noqa: F811
                                                         monkeypatch, capsys):
    (repo / "garuda.yaml").write_text("version: 1\nroles: [oops\n")
    with pytest.raises(FlowConfigInvalid) as refused:
        asyncio.run(Flows(repo).start("pb", "ship it"))
    assert refused.value.code == "config.invalid"
    code, _out, err = _cli(monkeypatch, capsys, "flow", "run", "pb", "-t", "ship it",
                           "--workspace", str(repo))
    assert code == 2 and err.startswith(f"Error: {refused.value}")
    assert Flows(repo).list_flows() == []  # refused before any session existed


async def test_refusals_before_a_flow_starts(repo, unchecked, tmp_path):  # noqa: F811
    flows = Flows(repo)
    with pytest.raises(FlowRefused) as refused:
        await flows.start("nope", "ship it")
    assert refused.value.code == "flow.unknown"
    with pytest.raises(FlowRefused) as refused:
        await flows.start("pb", "   ")
    assert refused.value.code == "task.missing"
    with pytest.raises(WorkspaceMissing):
        await Flows(tmp_path / "missing").start("pb", "ship it")
    assert flows.list_flows() == []


async def test_an_unknown_flow_id_is_not_found(repo, unchecked):  # noqa: F811
    flows = Flows(repo)
    for read in (flows.get, flows.trajectory):
        with pytest.raises(FlowNotFound) as missing:
            read("nope")
        assert missing.value.code == "flow.session_not_found"
    with pytest.raises(FlowNotFound):
        await flows.resume("nope")


async def test_a_completed_flow_is_not_resumed(repo, unchecked):  # noqa: F811
    flows = Flows(repo)
    result = await flows.run("pb", "ship it")
    assert result.completed
    with pytest.raises(FlowNotResumable) as refused:
        await flows.resume(result.flow_id)
    assert refused.value.code == "flow.already_completed"
    assert len(flows.get(result.flow_id).steps) == 2  # nothing ran again


async def test_a_flow_cancelled_mid_step_is_not_resumable(repo, unchecked):  # noqa: F811
    # #1099: a step left unsettled is quarantined and never replayed, so the
    # documented `except FlowNotResumable` around resume must catch it.
    flows = Flows(repo)
    holder = {}
    unchecked["during_build"] = lambda launch: holder["run"].cancel()
    holder["run"] = run = await flows.start("pb", "ship it")
    with pytest.raises(asyncio.CancelledError):
        await run.wait()
    unchecked["during_build"] = None
    assert flows.get(run.flow_id).state == "interrupted"
    with pytest.raises(FlowRefused) as refused:
        await (await flows.resume(run.flow_id)).wait()
    assert isinstance(refused.value, FlowNotResumable), refused.value
    assert refused.value.code == "flow.quarantined"
    assert "start a new flow" in refused.value.message


def test_only_never_resumable_flow_stops_are_flow_not_resumable():
    from garuda.flows import engine
    from garuda.sdk.flows import _refusal

    for code in ("flow.already_completed", "flow.stop_not_resumable", "flow.quarantined",
                 "flow.interrupted_unsettled"):
        refused = _refusal(engine.FlowStopped(code, "it is never replayed"))
        assert isinstance(refused, FlowNotResumable) and refused.code == code
    # Transient or actionable: wait or act, then resume the same flow again.
    for code in ("flow.resume_quota_wait", "flow.recovery_required", "flow.operation_managed"):
        refused = _refusal(engine.FlowStopped(code, "act, then resume"))
        assert type(refused) is FlowRefused and refused.code == code


async def test_a_failing_last_progress_read_does_not_fail_a_finished_flow(repo, unchecked,  # noqa: F811
                                                                         monkeypatch):
    from garuda.flows import engine

    journal, failed = engine.journal, []

    def unreadable_once_finished(store, flow_session):
        # The read after the flow ended (its final progress poll) fails.
        if store.load_meta(flow_session).get("flow_state") == "completed":
            failed.append(flow_session)
            raise OSError("journal unreadable")
        return journal(store, flow_session)

    monkeypatch.setattr(engine, "journal", unreadable_once_finished)
    events = []
    result = await Flows(repo).run("pb", "ship it", on_event=events.append)
    assert failed and result.completed and len(result.steps) == 2
    assert events[-1].kind == "finished" and events[-1].status == "completed"


async def test_a_dropped_flow_run_keeps_running(repo, unchecked):  # noqa: F811
    import gc

    from garuda.core.sessions import SessionStore
    from garuda.sdk import flows as sdk_flows

    held = []
    # While it runs, the flow task is held strongly, not only by its FlowRun.
    unchecked["during_build"] = lambda launch: held.append(
        [task for task in sdk_flows._RUNNING if not task.done()])
    flow_id = (await Flows(repo).start("pb", "ship it")).flow_id  # the FlowRun is dropped
    gc.collect()
    for _ in range(500):
        if (SessionStore().load_meta(flow_id).get("flow_state") == "completed"
                and not sdk_flows._RUNNING):
            break
        await asyncio.sleep(0.02)
        gc.collect()
    assert Flows(repo).get(flow_id).completed
    assert len(held) == 1 and len(held[0]) == 1
    assert not sdk_flows._RUNNING  # released once the flow ended


async def test_a_lone_surrogate_in_a_block_is_a_stopped_result_not_a_refusal(  # noqa: F811
        repo, unchecked, monkeypatch):  # noqa: F811
    """#1032: the store's UnicodeEncodeError (a ValueError) was reported as FlowRefused."""
    from garuda.flows.engine import StepResult
    from tests.test_flows import _block

    async def launcher(launch):
        text = "edit a.txt \ud83d" if launch.attempt == 1 else "edit a.txt"
        output = _block("plan", text) if launch.step_id == "plan" else "built"
        return StepResult(str(uuid.uuid4()), True, output)

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    flows = Flows(repo)
    result = await flows.run("pb", "ship it")
    assert result.state == "stopped" and result.stop.code == "flow.artifact_malformed"
    result = await (await flows.resume(result.flow_id)).wait()
    assert result.completed
    assert [(s.step, s.attempt) for s in result.steps] == [("plan", 1), ("plan", 2), ("build", 1)]


@pytest.mark.parametrize("cancel", ["timeout", "cancel"])
async def test_a_start_cancelled_before_admission_runs_no_step(repo, unchecked, cancel,  # noqa: F811
                                                               monkeypatch):
    # #1035: cancelling start() used to leave the flow running with no handle to it.
    from garuda.flows import launch
    from garuda.sdk import flows as sdk_flows

    launched = []
    fake = launch.launch_step

    async def recording(step_launch, *args, **kwargs):
        launched.append(step_launch.step_id)
        return await fake(step_launch, *args, **kwargs)

    monkeypatch.setattr(launch, "launch_step", recording)
    before = (repo / "a.txt").read_text() if (repo / "a.txt").exists() else None
    if cancel == "timeout":
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(Flows(repo).start("pb", "ship it"), 0.001)
    else:
        starting = asyncio.ensure_future(Flows(repo).start("pb", "ship it"))
        await asyncio.sleep(0)
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
    assert not sdk_flows._RUNNING  # the flow task settled before the cancel was raised

    await asyncio.sleep(0.3)
    assert not launched
    assert ((repo / "a.txt").read_text() if (repo / "a.txt").exists() else None) == before
    rows = Flows(repo).list_flows()
    assert all(flow.flow_state == "interrupted" for flow in rows), rows

    # The workspace lease is free: the next flow on the same repo is admitted.
    result = await (await Flows(repo).start("pb", "ship it")).wait()
    assert result.completed and launched == ["plan", "build"]


def test_a_worktree_flow_writes_nothing_to_the_hosts_terminal(repo, unchecked,  # noqa: F811
                                                             monkeypatch, capsys):
    # A host that never configured logging: with no root handler, the stdlib
    # last-resort handler writes WARNING records to stderr (#1100).
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    assert not logging.getLogger("garuda").handlers
    result = asyncio.run(Flows(repo).run("pb", "ship it", isolation="worktree"))
    assert result.completed
    assert result.workspace and result.workspace != str(repo)  # it ran in a worktree
    out, err = capsys.readouterr()
    err = "".join(line for line in err.splitlines(keepends=True)
                  if line.strip() != LAUNCH)  # the fake launcher's own marker
    assert "works in worktree" not in out + err
    assert (out, err) == ("", "")
