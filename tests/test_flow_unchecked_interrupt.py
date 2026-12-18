"""An unchecked flow stopped by SIGTERM or Ctrl-C mid-step ends recorded (#1218)."""

import asyncio
import os
import subprocess
import sys
import time

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import engine, interruption
from garuda.flows.engine import FlowStopped, StepResult
from garuda.runtime import lineage_scope, ownership
from garuda.workspace.lease import LeaseStore
from tests.test_flows import _git, _runner

ONE = {"version": 1, "roles": {"coder": {"harness": "fakeacp"}},
       "flows": {"one": {"steps": [{"id": "work", "role": "coder"}]}}}


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


@pytest.fixture
def acp(tmp_path, monkeypatch):
    from tests.test_runtime_cli import _install_shim, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="slow")
    _trusted_settings(tmp_path, monkeypatch)
    return lambda profile: _install_shim(tmp_path / "bin", profile=profile)


async def _cancel_mid_turn(runner):
    """Start the flow, cancel it once its harness runs; the harness pids it recorded."""
    task = asyncio.ensure_future(runner.run())
    store = SessionStore()
    children = []
    for _ in range(200):
        children = [c for m in store.list_sessions() for c in m.get("runtime_children", [])]
        if children:
            break
        await asyncio.sleep(0.05)
    assert children, "the harness never started"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return [c for m in store.list_sessions() for c in m.get("runtime_children", [])]


def _events(runner, event):
    return [e for e in engine.journal(runner.store, runner.flow_session) if e.get("event") == event]


async def test_a_proved_interruption_is_a_stopped_attempt_that_resumes(repo, acp, monkeypatch):
    from garuda.flows.launch import launch_step
    from tests.test_runtime_cli import _pid_gone

    if sys.platform != "linux":  # the ps scan sees the whole host: keep it deterministic
        monkeypatch.setattr(ownership, "token_scan", lambda token, identity: ([], None))
    runner = _runner(repo, launch_step, flow="one", config=ONE)

    children = await _cancel_mid_turn(runner)

    assert children and all(_pid_gone(c["pid"]) for c in children)
    assert LeaseStore().holders_of(repo) == []
    [receipt] = engine.receipts(runner.store, runner.flow_session)
    assert receipt["status"] == "stopped" and receipt["attempt"] == 1
    assert receipt["stop"]["code"] == "flow.interrupted"
    assert receipt["interruption"]["proved"] is True
    assert receipt["interruption"]["backend"] == "lineage-scan"
    assert len(_events(runner, "intent")) == 1 and len(_events(runner, "receipt")) == 1
    meta = runner.store.load_meta(runner.flow_session)
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == "flow.interrupted"
    assert f"garuda flow resume {runner.flow_session}" in meta["flow_stop"]["message"]

    acp("success")
    result = await _runner(repo, launch_step, flow="one", config=ONE,
                           flow_session=runner.flow_session).run(resume=True)
    rows = [(r["attempt"], r["status"]) for r in result.receipts]
    assert rows == [(1, "stopped"), (2, "done")]


def test_the_harness_environment_carries_the_run_token(monkeypatch):
    from garuda.acp.client import child_environment

    monkeypatch.setenv(ownership.LINEAGE_ENV, "earlier")
    before = child_environment({"X": "1"})
    with lineage_scope.run_scope("flow-1") as lineage:
        inside = child_environment({"X": "1"})
        assert lineage_scope.current_token() == lineage.token and len(lineage.token) == 24
    after = child_environment({"X": "1"})

    assert inside[ownership.LINEAGE_ENV].split() == ["earlier", lineage.token]
    assert before == after and before[ownership.LINEAGE_ENV] == "earlier"
    assert lineage_scope.current_token() is None
    monkeypatch.delenv(ownership.LINEAGE_ENV)
    assert ownership.LINEAGE_ENV not in child_environment()
    with lineage_scope.run_scope("flow-1") as lineage:
        assert child_environment()[ownership.LINEAGE_ENV] == lineage.token


async def _quarantined(repo, monkeypatch, scan, config=ONE):
    from garuda.flows.launch import launch_step

    monkeypatch.setattr(ownership, "token_scan", scan)
    runner = _runner(repo, launch_step, flow="one", config=config)
    await _cancel_mid_turn(runner)
    [receipt] = engine.receipts(runner.store, runner.flow_session)
    assert receipt["status"] == "quarantined"
    assert receipt["interruption"]["proved"] is False
    assert "git status" in receipt["reason"] and "garuda flow run one" in receipt["reason"]
    meta = runner.store.load_meta(runner.flow_session)
    assert meta["flow_state"] == "quarantined"
    assert meta["flow_stop"]["code"] == "flow.quarantined"
    assert meta["flow_stop"]["message"] == receipt["reason"]

    intents = len(_events(runner, "intent"))
    with pytest.raises(FlowStopped) as stopped:
        await _runner(repo, launch_step, flow="one", config=config,
                      flow_session=runner.flow_session).run(resume=True)
    assert stopped.value.code == "flow.quarantined"
    assert receipt["reason"] in str(stopped.value)
    assert len(_events(runner, "intent")) == intents  # nothing launched again
    return receipt


async def test_a_survivor_quarantines_the_attempt(repo, acp, monkeypatch):
    receipt = await _quarantined(repo, monkeypatch, lambda token, identity: ([4242], None))
    assert receipt["interruption"]["survivors"] == [4242]
    assert "4242" in receipt["reason"]


async def test_an_inconclusive_scan_quarantines_the_attempt(repo, acp, monkeypatch):
    receipt = await _quarantined(repo, monkeypatch,
                                 lambda token, identity: (None, "the scan saw nothing useful"))
    assert "the scan saw nothing useful" in receipt["reason"]


async def test_a_docker_confined_step_is_never_proved(repo, acp, monkeypatch, fake_acp_confinement):
    config = {"version": 1,
              "harnesses": {"fakeacp": {"confinement": {"image": "fake-acp-image",
                                                        "command": ["fake-acp-shim"]}}},
              "roles": {"coder": {"harness": "fakeacp", "write_policy": "no-edits"}},
              "flows": {"one": {"steps": [{"id": "work", "role": "coder"}]}}}
    scans = []
    receipt = await _quarantined(repo, monkeypatch,
                                 lambda token, identity: scans.append(token) or ([], None),
                                 config=config)
    assert "Docker container" in receipt["reason"]
    assert scans == []


async def test_a_custom_launcher_keeps_todays_records(repo, acp):
    started = asyncio.Event()

    async def hang(launch):
        started.set()
        await asyncio.Event().wait()
        return StepResult("never", True, "")

    runner = _runner(repo, hang, flow="one", config=ONE)
    task = asyncio.ensure_future(runner.run())
    await asyncio.wait_for(started.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert engine.receipts(runner.store, runner.flow_session) == []
    meta = runner.store.load_meta(runner.flow_session)
    assert meta["flow_state"] == "interrupted" and "flow_stop" not in meta
    assert engine.unsettled_attempts(runner.store, runner.flow_session) == [("work", 1)]


# -- interruption.prove ------------------------------------------------------------------------


def _lineage(*launches):
    lineage = lineage_scope.RunLineage(token="t" * 24, launches=[])
    with lineage_scope.launch_scope("unused", 1, "acp"):
        pass  # outside a run scope: records nothing
    assert lineage.launches == []
    for step_id, attempt, unscanned in launches:
        lineage.launches.append({"step": step_id.split(":", 1)[0], "launch": step_id,
                                 "attempt": attempt, "harness": "acp", "unscanned": unscanned})
    return lineage


def test_an_unscanned_launch_is_never_proved():
    lineage = _lineage(("review:a", 1, None), ("review:b", 1, "it ran in a Docker container"))
    proof = interruption.prove(lineage, [("review", 1)],
                               scan=lambda *a: pytest.fail("an unscanned launch is not scanned"))
    assert proof == {"version": 1, "proved": False, "survivors": [],
                     "why": "review (review:b) it ran in a Docker container"}


def test_survivors_that_exit_within_the_window_are_proved_gone():
    answers = [([77], None), ([77], None), ([], None)]
    proof = interruption.prove(_lineage(("work", 1, None)), [("work", 1)],
                               scan=lambda token, identity: answers.pop(0))
    assert proof["proved"] is True and proof["launches"] == 1 and answers == []


def test_survivors_that_stay_are_not_proved(monkeypatch):
    monkeypatch.setattr(interruption, "SURVIVOR_WINDOW_SEC", 0.2)
    proof = interruption.prove(_lineage(("work", 1, None)), [("work", 1)],
                               scan=lambda token, identity: ([77, 78], None))
    assert proof["proved"] is False and proof["survivors"] == [77, 78]


def test_an_attempt_with_no_recorded_launch_is_proved_by_a_clean_scan():
    seen = []
    proof = interruption.prove(_lineage(("other", 1, "x")), [("work", 1)],
                               scan=lambda token, identity: seen.append((token, identity))
                               or ([], None))
    assert proof["proved"] is True and proof["launches"] == 0
    assert seen and seen[0][0] == "t" * 24 and seen[0][1]


def test_launch_scope_records_before_start_and_first_reason_wins():
    with lineage_scope.run_scope("flow-1") as lineage:
        with lineage_scope.launch_scope("review:a", 2, "native") as record:
            assert lineage.launches == [record]
            lineage_scope.note_unscanned("first")
            lineage_scope.note_unscanned("second")
        lineage_scope.note_unscanned("outside a launch")
    assert lineage.for_attempt("review", 2) == [
        {"step": "review", "launch": "review:a", "attempt": 2, "harness": "native",
         "unscanned": "first"}]
    assert lineage.for_attempt("review", 1) == []


# -- ownership.token_scan ----------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_token_scan_finds_a_detached_carrier_until_it_is_reaped():
    from garuda.runtime.recovery import _process_identity

    token = "a" * 24
    identity = _process_identity(os.getpid())
    child = subprocess.Popen(["sleep", "60"], start_new_session=True,
                             env={**os.environ, ownership.LINEAGE_ENV: f"other {token}"})
    try:
        deadline = time.monotonic() + 5
        while True:
            found, why = ownership.token_scan(token, identity)
            if found or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        assert why is None and child.pid in found
    finally:
        child.kill()
        child.wait()
    assert ownership.token_scan(token, identity) == ([], None)


# -- the CLI line ------------------------------------------------------------------------------


@pytest.mark.parametrize("stop", ["flow.interrupted", "flow.quarantined", None])
def test_the_cli_prints_the_recorded_interruption(repo, monkeypatch, capsys, stop):
    """`flow run` cancelled by SIGTERM prints the stop the engine recorded, else the old line."""
    import uuid

    from garuda.config import garuda_yaml as gy
    from garuda.flows.service import FlowExecutionService
    from tests.test_runtime_cli import _main

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text("version: 1\nroles:\n  coder: {harness: native}\n"
                              "flows:\n  one:\n    steps:\n      - {id: work, role: coder}\n")
    flow_id = str(uuid.uuid4())

    async def cancelled(self, *args, **kwargs):
        self.store.begin(flow_id, "t", "m", "flow", str(repo))
        if stop:
            self.store.update_meta(flow_id, {"flow_stop": {
                "code": stop, "step": "work", "message": "the recorded reason"}})
        self.on_started(flow_id)
        raise asyncio.CancelledError

    monkeypatch.setattr(FlowExecutionService, "run", cancelled)
    code, out = _main(monkeypatch, capsys, "flow", "run", "one", "-t", "t",
                      "--workspace", str(repo))
    assert code == 143
    if stop:
        assert f"Error: {stop}: the recorded reason" in out
    else:
        assert "Error: flow.interrupted: the flow was terminated before its step settled" in out
