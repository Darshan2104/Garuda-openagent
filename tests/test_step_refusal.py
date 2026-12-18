"""A refused turn is never recorded done for a plain ACP flow step (#1216).

A step without ``long_run`` and without declared outputs gets no turn hook, and
the ACP ``refusal`` stop reason maps to a completed session, so the attempt
used to be recorded ``done``. ``FlowRunner._run_step`` now stops it with
``flow.step_refused`` when it would otherwise be recorded done; every stop code
recorded before (``flow.output_missing`` and its retries) is unchanged.
"""

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, measure
from garuda.flows.engine import FlowRunner, StepResult
from tests.planted_bugs import Fault, assert_catches
from tests.test_long_step import _git, _install

REFUSED = "flow.step_refused"


def _git_repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    return path


@pytest.fixture
def repo(tmp_path):
    return _git_repo(tmp_path / "repo")


def _resolved(steps, harness="fakeacp"):
    config = {"version": 1, "roles": {"coder": {"harness": harness}},
              "flows": {"one": {"steps": steps}}}
    resolved = gy.resolve(gy.parse(config), None)
    return resolved, json.loads(json.dumps(resolved.config["flows"]["one"]))


def _runner(repo, steps, *, launcher=None, store=None, harness="fakeacp", **kw):
    from garuda.flows.launch import launch_step

    resolved, flow = _resolved(steps, harness)
    return FlowRunner(store or SessionStore(), repo, "one", flow, resolved, task="build it",
                      launcher=launcher or launch_step, **kw)


TWO_STEPS = [{"id": "work", "role": "coder"}, {"id": "after", "role": "coder"}]


def _rows(store, flow_session, step):
    return [r for r in engine.receipts(store, flow_session) if r["step"] == step]


def _journal(store, flow_session, step):
    return [(e["event"], e.get("attempt")) for e in engine.journal(store, flow_session)
            if e.get("step") == step]


def _block(kind, body="x"):
    return f'<garuda-artifact type="{kind}">\n{body}\n</garuda-artifact>'


# --- in-process, the real fake ACP agent ----------------------------------------------

async def test_a_refused_plain_step_stops_and_a_resume_runs_it_again(repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "fault", "--fault", "refusal")
    store = SessionStore()
    result = await asyncio.wait_for(_runner(repo, TWO_STEPS, store=store).run(), 90)
    assert result.stopped is not None, "the refused step was recorded done"
    assert (result.stopped.code, result.stopped.step) == (REFUSED, "work")
    assert "the model refused the task; a refusal is never continued" in str(result.stopped)
    assert "`garuda flow resume` runs the step again" in str(result.stopped)
    receipt, = engine.receipts(store, result.flow_session)
    assert (receipt["step"], receipt["attempt"], receipt["status"]) == ("work", 1, "stopped")
    assert receipt["stop"]["code"] == REFUSED and receipt["outputs"] == []
    assert _rows(store, result.flow_session, "after") == []
    assert _journal(store, result.flow_session, "work") == [("intent", 1), ("receipt", 1)]
    assert _journal(store, result.flow_session, "after") == []
    assert [e["faulted"] for e in json.loads(state.read_text())["log"]] == [True]

    # The fault is used up (as ``flow_matrix.switch_fault_off``): resume runs it again.
    data = json.loads(state.read_text())
    state.write_text(json.dumps({**data, "fault_prompts": 10 ** 9}))
    again = await asyncio.wait_for(_runner(repo, TWO_STEPS, store=store,
                                           flow_session=result.flow_session).run(resume=True), 90)
    assert again.completed, again.stopped
    work = _rows(store, result.flow_session, "work")
    assert [(r["attempt"], r["status"]) for r in work] == [(1, "stopped"), (2, "done")]
    assert [r["status"] for r in _rows(store, result.flow_session, "after")] == ["done"]
    assert _journal(store, result.flow_session, "work") == [
        ("intent", 1), ("receipt", 1), ("intent", 2), ("receipt", 2)]


async def test_a_refusal_is_never_retried(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "fault", "--fault", "refusal", "--fault-times", "5")
    assert REFUSED not in engine.RETRYABLE_STOPS
    store = SessionStore()
    steps = [{"id": "work", "role": "coder", "retries": 2}]
    result = await asyncio.wait_for(_runner(repo, steps, store=store).run(), 90)
    assert result.stopped is not None and result.stopped.code == REFUSED
    receipt, = engine.receipts(store, result.flow_session)
    assert (receipt["attempt"], receipt["status"]) == (1, "stopped")
    assert _journal(store, result.flow_session, "work") == [("intent", 1), ("receipt", 1)]


async def test_a_refused_reply_without_its_block_keeps_output_missing(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "fault", "--fault", "refusal", "--fault-times", "10")
    store = SessionStore()
    steps = [{"id": "work", "role": "coder", "outputs": ["summary"]}]
    result = await asyncio.wait_for(_runner(repo, steps, store=store).run(), 90)
    assert result.stopped is not None and result.stopped.code == "flow.output_missing"
    receipt, = engine.receipts(store, result.flow_session)
    assert receipt["stop"]["code"] == "flow.output_missing" and receipt["outputs"] == []


async def test_a_plain_step_cut_off_is_still_done(repo, tmp_path, monkeypatch):
    """``max_tokens`` on a plain step is #1205's, not this issue's: unchanged."""
    _install(tmp_path, monkeypatch, "fault", "--fault", "cut-off")
    store = SessionStore()
    result = await asyncio.wait_for(_runner(repo, [{"id": "work", "role": "coder"}],
                                            store=store).run(), 90)
    assert result.completed, result.stopped
    receipt, = engine.receipts(store, result.flow_session)
    assert receipt["status"] == "done"
    assert measure.activity(store, receipt["session_id"])["stop_reason"] == "max_tokens"


# --- in-process, a scripted launcher --------------------------------------------------

def _scripted(output, stop_reason):
    async def launcher(launch):
        return StepResult(str(uuid.uuid4()), True, output, stop_reason=stop_reason)
    return launcher


async def test_a_refused_reply_carrying_every_block_is_withheld(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "success")
    store = SessionStore()
    steps = [{"id": "work", "role": "coder", "outputs": ["summary"]}]
    result = await _runner(repo, steps, store=store,
                           launcher=_scripted(_block("summary"), "refusal")).run()
    assert result.stopped is not None and result.stopped.code == REFUSED
    receipt, = engine.receipts(store, result.flow_session)
    assert receipt["status"] == "stopped" and receipt["stop"]["code"] == REFUSED
    assert receipt["outputs"] == []


@pytest.mark.parametrize("reason", ["end_turn", "max_tokens"])
async def test_a_plain_step_that_was_not_refused_is_done(repo, tmp_path, monkeypatch, reason):
    _install(tmp_path, monkeypatch, "success")
    store = SessionStore()
    result = await _runner(repo, [{"id": "work", "role": "coder"}], store=store,
                           launcher=_scripted("done", reason)).run()
    assert result.completed, result.stopped
    receipt, = engine.receipts(store, result.flow_session)
    assert receipt["status"] == "done"


async def test_a_run_parent_keeps_todays_refusal(repo, tmp_path, monkeypatch):
    """``garuda run`` drives a ``FlowRunner`` with ``launch_kind="run"`` (an owned
    run parent); like ``tests/test_flow_notify.py``, the kind is set on a runner
    built as a flow, since a real run parent needs an owned operation binding."""
    _install(tmp_path, monkeypatch, "success")
    store = SessionStore()
    runner = _runner(repo, [{"id": "work", "role": "coder"}], store=store,
                     launcher=_scripted("no", "refusal"))
    runner.launch_kind = "run"
    result = await runner.run()
    assert result.completed, result.stopped
    receipt, = engine.receipts(store, result.flow_session)
    assert receipt["status"] == "done"
    refused = StepResult("s", True, "", stop_reason="refusal")
    assert await runner._refused_turn(refused, _acp_plan()) is False
    runner.launch_kind = "flow"
    assert await runner._refused_turn(refused, _acp_plan()) is True


def _acp_plan():
    from garuda.runtime.roles import RolePlan

    return RolePlan("coder", "fakeacp", "acp", permissions="auto")


async def test_the_trail_is_read_only_when_the_launcher_sent_no_stop_reason(
        repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "success")
    store = SessionStore()
    runner = _runner(repo, [{"id": "work", "role": "coder"}], store=store)
    seen = []
    monkeypatch.setattr(measure, "activity",
                        lambda s, sid: seen.append(sid) or {"stop_reason": "refusal"})
    plan = _acp_plan()
    assert await runner._refused_turn(StepResult("a", True, "", stop_reason="end_turn"),
                                      plan) is False
    assert seen == []
    assert await runner._refused_turn(StepResult("b", True, ""), plan) is True
    assert seen == ["b"]
    monkeypatch.setattr(measure, "activity", lambda s, sid: 1 / 0)
    assert await runner._refused_turn(StepResult("c", True, ""), plan) is False
    from garuda.runtime.roles import RolePlan
    assert await runner._refused_turn(StepResult("d", True, "", stop_reason="refusal"),
                                      RolePlan("coder", "native", "native")) is False


# --- planted bug ----------------------------------------------------------------------

def test_the_refused_plain_step_guarantee_catches_its_planted_bug(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "success")

    async def scenario(root: Path):
        path = _git_repo(root / "repo")
        result = await _runner(path, TWO_STEPS, launcher=_scripted("no", "refusal")).run()
        code = None if result.stopped is None else result.stopped.code
        assert code == REFUSED, f"the refused step stopped with {code}"

    async def never(self, outcome, plan):
        return False

    assert_catches(scenario, Fault("refusal-unseen",
                                   lambda mp: mp.setattr(FlowRunner, "_refused_turn", never),
                                   r"stopped with None"), tmp_path / "planted")


# --- a checked (owned) step -----------------------------------------------------------

@pytest.mark.skipif(sys.platform != "linux", reason="actual Linux role ownership")
async def test_an_owned_refused_step_stops_after_its_closure_is_proved(tmp_path, monkeypatch):
    """The owned worker reports no stop reason for a successful turn; the parent
    reads the step session's own trail, which the worker wrote into its store."""
    import yaml

    from garuda.acp.fake_agent import MODE_AUTHORITY
    from garuda.runtime.owned_role import execute_owned_role, prepare_owned_step

    workspace = _git_repo(tmp_path / "workspace")
    fixture = tmp_path / "owned_acp.py"
    state = tmp_path / "fake-state.json"
    fixture.write_text(
        "import sys\n"
        f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
        "from garuda.acp import fake_agent\n"
        "raise SystemExit(fake_agent.main(['--profile','fault','--fault','refusal',"
        f"'--state-file',{str(state)!r}]))\n")
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 1}}))
    store = SessionStore(tmp_path / "sessions")
    seen = []

    async def launcher(launch):
        result = await execute_owned_role(prepare_owned_step(launch), launch.capability)
        seen.append(result)
        return result

    result = await asyncio.wait_for(
        _runner(workspace, [{"id": "work", "role": "coder"}], store=store,
                harness="owned-acp", launcher=launcher).run(), 120)
    owned, = seen
    assert owned.success and owned.stop_reason is None  # the worker protocol is unchanged
    assert owned.closure["process"]["outcome"] == "exited"
    # The worker's session trail is in the store the parent reads.
    assert measure.activity(store, owned.session_id)["stop_reason"] == "refusal"
    assert result.stopped is not None and result.stopped.code == REFUSED
    receipt, = engine.receipts(store, result.flow_session)
    assert receipt["status"] == "stopped" and receipt["stop"]["code"] == REFUSED
    assert receipt["outputs"] == [] and receipt["session_id"] == owned.session_id
