"""`flow run`/`flow resume` say which flow runs before its first step (#981).

The id line goes to stderr, so stdout (whose last line scripts parse as JSON)
stays as it was; `garuda flow show` without an id lists the project's flow
sessions with their state, newest first, so a running flow can be found.
The engine, store and CLI run for real; only the step launcher is a fake.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import uuid

import pytest

from garuda.config import garuda_yaml as gy
from garuda.flows.engine import StepResult
from tests.test_flow_checked_quota import checked  # noqa: F401  (fixture)
from tests.test_flows import _block
from tests.test_flows import repo as _repo

repo = _repo
LAUNCH = "<step launched>"
CONFIG = ("version: 1\nroles:\n  planner: {harness: native}\n  coder: {harness: native}\n"
          "flows:\n  pb:\n    steps:\n"
          "    - {id: plan, role: planner, outputs: [plan]}\n"
          "    - {id: build, role: coder, inputs: [plan]}\n")


def _cli(monkeypatch, capsys, *argv) -> tuple[int, str, str]:
    from garuda.interfaces.main import main

    monkeypatch.setattr(sys, "argv", ["garuda", *argv])
    with pytest.raises(SystemExit) as exited:
        main()
    captured = capsys.readouterr()
    return exited.value.code, captured.out, captured.err


def _started(flow_id: str) -> str:
    return f"[garuda] flow {flow_id} started (watch: garuda flow show {flow_id})"


def _assert_announced_before_first_step(out: str, err: str, flow_id: str) -> None:
    assert _started(flow_id) in err.splitlines()
    assert err.count(_started(flow_id)) == 1
    assert err.index(_started(flow_id)) < err.index(LAUNCH)  # before the first step
    assert "started (watch:" not in out  # stdout is unchanged
    assert json.loads(out.splitlines()[-1])["flow_session"] == flow_id


def _marking(launcher):
    """The launcher, writing a marker to stderr as each step launches."""

    async def marked(launch):
        print(LAUNCH, file=sys.stderr, flush=True)
        return await launcher(launch)

    return marked


@pytest.fixture
def unchecked(repo, monkeypatch):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(CONFIG)
    script = {"fail": set(), "during_build": None}

    async def launcher(launch):
        if (launch.step_id, launch.attempt) in script["fail"]:
            return StepResult(str(uuid.uuid4()), False, "", error="the step failed")
        if launch.step_id == "build" and script["during_build"] is not None:
            script["during_build"](launch)
        output = _block("plan", "edit a.txt") if launch.step_id == "plan" else "built"
        return StepResult(str(uuid.uuid4()), True, output)

    monkeypatch.setattr("garuda.flows.launch.launch_step", _marking(launcher))
    return script


def test_flow_run_prints_its_id_on_stderr_before_the_first_step(repo, unchecked, monkeypatch,
                                                                 capsys):
    code, out, err = _cli(monkeypatch, capsys, "flow", "run", "pb", "-t", "ship it",
                          "--workspace", str(repo))
    assert code == 0, out + err
    flow_id = json.loads(out.splitlines()[-1])["flow_session"]
    _assert_announced_before_first_step(out, err, flow_id)
    # stdout is exactly what it always was.
    assert out.splitlines() == ["[garuda] plan (attempt 1): done", "[garuda] build (attempt 1): done",
                                "[garuda] verification: unavailable",
                                json.dumps({"flow_session": flow_id, "state": "completed"})]


def test_flow_resume_prints_the_id_before_its_next_step(repo, unchecked, monkeypatch, capsys):
    unchecked["fail"].add(("build", 1))
    code, out, err = _cli(monkeypatch, capsys, "flow", "run", "pb", "-t", "ship it",
                          "--workspace", str(repo))
    assert code == 3, out + err
    flow_id = json.loads(out.splitlines()[-1])["flow_session"]
    _assert_announced_before_first_step(out, err, flow_id)
    code, out, err = _cli(monkeypatch, capsys, "flow", "resume", flow_id, "--workspace", str(repo))
    assert code == 0, out + err
    _assert_announced_before_first_step(out, err, flow_id)
    assert json.loads(out.splitlines()[-1]) == {"flow_session": flow_id, "state": "completed"}


def test_a_failing_start_report_never_stops_the_flow(repo, unchecked):
    """`on_started` is best-effort: a closed stderr (`... 2>&1 | head -1`) cannot fail a flow."""
    import asyncio

    from garuda.core.sessions import SessionStore
    from garuda.flows.service import FlowExecutionService

    calls = []

    def broken(flow_session):
        calls.append(flow_session)
        raise BrokenPipeError("stderr closed")

    service = FlowExecutionService(SessionStore())
    service.on_started = broken
    outcome = asyncio.run(service.run("pb", "ship it", str(repo)))
    assert outcome.flow.stopped is None
    assert calls == [outcome.flow.flow_session]
    assert [r["status"] for r in outcome.flow.receipts] == ["done", "done"]
    assert SessionStore().load_meta(outcome.flow.flow_session)["flow_state"] == "completed"


def test_a_refused_flow_says_nothing_started(repo, unchecked, monkeypatch, capsys):
    code, out, err = _cli(monkeypatch, capsys, "flow", "run", "nope", "-t", "ship it",
                          "--workspace", str(repo))
    assert code == 2 and "started (watch:" not in out + err


def test_flow_show_without_an_id_lists_a_running_flow_and_its_state(repo, unchecked, monkeypatch,
                                                                  capsys):
    from garuda.interfaces.main import main

    code, out, _err = _cli(monkeypatch, capsys, "flow", "run", "pb", "-t", "earlier",
                           "--workspace", str(repo))
    assert code == 0
    earlier = json.loads(out.splitlines()[-1])["flow_session"]
    seen = {}

    def show(*extra):
        buffer = io.StringIO()
        argv = sys.argv
        sys.argv = ["garuda", "flow", "show", "--workspace", str(repo), *extra]
        try:
            with contextlib.redirect_stdout(buffer), pytest.raises(SystemExit) as exited:
                main()
        finally:
            sys.argv = argv
        assert exited.value.code == 0
        return buffer.getvalue()

    def during_build(launch):
        seen["json"] = json.loads(show("--json"))
        seen["text"] = show()
        seen["running"] = launch.flow_session

    unchecked["during_build"] = during_build
    code, out, _err = _cli(monkeypatch, capsys, "flow", "run", "pb", "-t", "later",
                           "--workspace", str(repo))
    assert code == 0
    running = seen["running"]
    rows = seen["json"]["flows"]
    assert [row["flow_session"] for row in rows] == [running, earlier]  # newest first
    # The state `garuda sessions` reports (a dead process would not read as working).
    assert rows[0]["state"] == "working" and rows[0]["flow_state"] == "running"
    assert rows[0]["flow"] == "pb" and rows[0]["task"] == "later"
    assert rows[1]["flow_state"] == "completed"
    lines = seen["text"].splitlines()
    assert lines[0].split()[:3] == ["ID", "FLOW", "STATE"]
    assert lines[1].split()[:3] == [running, "pb", "working"]
    assert lines[2].startswith(earlier)

    code, out, _err = _cli(monkeypatch, capsys, "flow", "show", "--workspace", str(repo),
                           "--limit", "1", "--json")
    assert code == 0
    assert [row["flow_session"] for row in json.loads(out)["flows"]] == [running]


def test_flow_show_without_an_id_and_no_flows(tmp_path, monkeypatch, capsys):
    code, out, _err = _cli(monkeypatch, capsys, "flow", "show", "--workspace", str(tmp_path))
    assert code == 0 and out.strip() == "No flow sessions in this project."


@pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")
def test_a_checked_flow_and_its_resume_print_the_id_before_a_step(checked, monkeypatch,  # noqa: F811
                                                                 capsys):
    import garuda.flows.launch as launch_module

    monkeypatch.setattr(launch_module, "launch_step", _marking(launch_module.launch_step))
    checked.script.limited = set()
    checked.script.failed = {("build", 1)}
    code, out, err = _cli(monkeypatch, capsys, "flow", "run", "checked", "-t", "ship it",
                          "--workspace", str(checked.repo), "--check", "true")
    assert code == 3, out + err
    flow_id = json.loads(out.splitlines()[-1])["flow_session"]
    _assert_announced_before_first_step(out, err, flow_id)
    code, out, err = _cli(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out + err
    _assert_announced_before_first_step(out, err, flow_id)
