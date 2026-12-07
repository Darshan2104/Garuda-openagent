"""`garuda.sdk.Flows`: run, follow, read and resume flows from Python (#996).

The engine, store, flow service and CLI run for real; only the step launcher
is a fake (no model, no provider key). A flow started from Python is shown and
resumed by `garuda flow show/resume`, and the reverse.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from garuda.sdk import (
    FlowConfigInvalid,
    FlowNotFound,
    FlowNotResumable,
    FlowRefused,
    Flows,
    WorkspaceMissing,
)
from tests.test_flow_started_line import _cli, unchecked  # noqa: F401  (fixture)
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
