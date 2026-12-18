"""A cut-off turn is never counted as a finished flow step (#1205, ``flows.protections``).

Switch on: a plain ACP step whose turn the harness cut off at its token or request limit
gets one continuation in the same session, then ``flow.step_cut_off``. Switch off (the
default): nothing changes.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import yaml

from garuda.config.agent_home import FLOWS_SETTING_KEYS
from garuda.core.sessions import SessionStore
from garuda.flows import branching, engine, long_step, protections
from garuda.flows.long_step import StepTurns
from tests.test_long_step import (  # noqa: F401  (case and repo are fixtures)
    _block,
    _git,
    _install,
    _log,
    _report,
    _runner,
    _settled,
    case,
    linux,
    repo,
)


def _settings(**flows):
    """Add the ``flows`` keys to the user-level settings ``_install`` wrote."""
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    data = yaml.safe_load(path.read_text()) or {}
    data["flows"] = flows
    path.write_text(yaml.safe_dump(data))


def _on(tmp_path, monkeypatch, profile, *extra):
    state = _install(tmp_path, monkeypatch, profile, *extra)
    _settings(protections=True)
    return state


def _prompts(state):
    return [entry["prompt"] for entry in _log(state)]


# --- switch on ----------------------------------------------------------------------------

async def test_a_cut_off_step_without_outputs_gets_one_continuation(repo, tmp_path, monkeypatch):
    state = _on(tmp_path, monkeypatch, "max-tokens-then-done")
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 90)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert receipt["status"] == "done"
    assert (receipt["turns"], receipt["continuations"], receipt["rotations"]) == (2, 1, 0)
    log = _log(state)
    assert len(log) == 2 and log[0]["session"] == log[1]["session"]
    second = log[1]["prompt"]
    assert "output token limit" in second and "[garuda] Continue the task" in second
    assert "Do not change any files" not in second
    assert "cut" not in second.replace("cut-off", "")  # no agent text in it
    assert all(line.startswith("[garuda]") for line in second.splitlines())
    assert "stop" not in receipt


async def test_a_cut_off_turn_with_every_output_is_done(repo, tmp_path, monkeypatch):
    state = _on(tmp_path, monkeypatch, "max-tokens-with-blocks")
    result = await asyncio.wait_for(_runner(repo).run(), 90)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert receipt["status"] == "done" and receipt["outputs"][0]["type"] == "summary"
    assert len(_log(state)) == 1 and "turns" not in receipt


async def test_a_cut_off_turn_with_missing_outputs_continues_not_repairs(repo, tmp_path, monkeypatch):
    state = _on(tmp_path, monkeypatch, "max-tokens-then-done")
    result = await asyncio.wait_for(_runner(repo).run(), 90)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert receipt["status"] == "done" and receipt["outputs"][0]["type"] == "summary"
    assert (receipt["turns"], receipt["continuations"], receipt["repairs"]) == (2, 1, [])
    second = _prompts(state)[1]
    assert "give every output block again, complete: summary." in second
    assert "write it again from its opening tag" in second
    assert "Do not change any files" not in second


async def test_a_step_cut_off_twice_stops_and_is_retried(repo, tmp_path, monkeypatch):
    state = _on(tmp_path, monkeypatch, "max-tokens-always")
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 90)
    assert result.stopped is not None and result.stopped.code == "flow.step_cut_off"
    assert "garuda flow resume" in str(result.stopped)
    receipt = _settled(result)
    assert receipt["status"] == "stopped" and receipt["stop"]["code"] == "flow.step_cut_off"
    assert (receipt["turns"], receipt["continuations"]) == (2, 1)
    assert len(_log(state)) == 2


async def test_a_cut_off_step_runs_again_with_retries(repo, tmp_path, monkeypatch):
    state = _on(tmp_path, monkeypatch, "max-tokens-always")
    steps = [{"id": "build", "role": "coder", "outputs": [], "retries": 1}]
    result = await asyncio.wait_for(_runner(repo, outputs=(), steps=steps).run(), 120)
    assert result.stopped is not None and result.stopped.code == "flow.step_cut_off"
    receipts = engine.receipts(SessionStore(), result.flow_session)
    assert [r["attempt"] for r in receipts] == [1, 2]
    assert len(_log(state)) == 4


# The profile cannot close its session deterministically, so a closed session is a unit
# test of the policy on a synthetic report (live=False).
def _hook(tmp_path, outputs=()):
    spec = long_step.turn_spec(step="build", attempt=1, outputs=list(outputs), run=None,
                               progress_path=None, baseline_session=None, cut_off=True)
    return StepTurns(spec, step_prompt="STEP", store=SessionStore(), workspace=str(tmp_path),
                     session_id=str(uuid.uuid4()))


async def test_a_cut_off_turn_in_a_closed_session_is_not_continued(tmp_path):
    hook = _hook(tmp_path)
    decision = await hook(_report(1, "partial", stop="max_tokens", live=False))
    assert decision.action == "finish" and hook.continuations == 0
    assert hook.stop["code"] == "flow.step_cut_off" and "max_tokens" in hook.stop["message"]
    assert hook.record()["stop"]["code"] == "flow.step_cut_off"
    assert long_step.valid_record(hook.record())


async def test_the_request_limit_wording_and_a_second_cut_off(tmp_path):
    hook = _hook(tmp_path, outputs=("summary",))
    decision = await hook(_report(1, "partial", stop="max_turn_requests"))
    assert decision.action == "next" and decision.reason == "cut_off"
    assert "request limit" in decision.prompt and "partial" not in decision.prompt
    assert (await hook(_report(2, "more", stop="max_turn_requests"))).action == "finish"
    assert hook.stop["code"] == "flow.step_cut_off" and hook.continuations == 1


async def test_after_the_continuation_a_missing_output_gets_the_repair(tmp_path):
    hook = _hook(tmp_path, outputs=("summary",))
    assert (await hook(_report(1, "partial", stop="max_tokens"))).reason == "cut_off"
    decision = await hook(_report(2, "forgot"))
    assert decision.reason == "repair" and hook.stop is None
    assert (await hook(_report(3, _block("summary")))).action == "finish"


async def test_the_continuation_asks_for_every_block_again_not_only_the_missing(tmp_path):
    hook = _hook(tmp_path, outputs=("plan", "summary"))
    cut = _block("plan") + "\n" + _block("summary", "first half").rsplit("\n", 1)[0]
    decision = await hook(_report(1, cut, stop="max_tokens"))
    assert decision.reason == "cut_off"
    prompt = decision.prompt
    assert "give every output block again, complete: plan, summary." in prompt
    assert "write it again from its opening tag" in prompt
    assert "Earlier replies are not read for outputs" in prompt
    assert "Outputs still missing" not in prompt and "first half" not in prompt
    from garuda.flows import artifacts as art

    assert art.instructions(["plan", "summary"]) in prompt
    both = _block("plan") + "\n" + _block("summary")
    assert (await hook(_report(2, both))).action == "finish"
    assert hook.stop is None and hook.output == both


async def test_a_second_reply_with_only_the_summary_goes_to_the_one_repair(tmp_path):
    hook = _hook(tmp_path, outputs=("plan", "summary"))
    first = _block("plan") + "\n<garuda-artifact type=\"summary\">\nhalf"
    assert (await hook(_report(1, first, stop="max_tokens"))).reason == "cut_off"
    decision = await hook(_report(2, _block("summary")))
    assert decision.action == "next" and decision.reason == "repair"
    assert "plan" in decision.prompt and "summary" in decision.prompt
    assert "complete and well-formed" in decision.prompt
    assert (await hook(_report(3, _block("summary")))).action == "finish"
    assert hook.record()["repairs"][-1]["outcome"] == "failed"
    assert "plan" not in hook.output  # only a summary: the engine stops output_missing


async def test_a_block_cut_in_the_middle_is_written_again_not_continued(tmp_path):
    cut = '<garuda-artifact type="summary">\nfirst half'
    hook = _hook(tmp_path, outputs=("summary",))
    decision = await hook(_report(1, cut, stop="max_tokens"))
    assert decision.reason == "cut_off" and "opening tag" in decision.prompt
    assert (await hook(_report(2, _block("summary", "whole")))).action == "finish"
    other = _hook(tmp_path, outputs=("summary",))
    await other(_report(1, cut, stop="max_tokens"))
    rest = await other(_report(2, "second half\n</garuda-artifact>"))
    assert rest.action == "next" and rest.reason == "repair"


async def test_an_error_or_a_refusal_is_not_a_cut_off(tmp_path):
    hook = _hook(tmp_path)
    assert (await hook(_report(1, "no", stop="refusal"))).reason == "refusal"
    assert hook.stop is None and hook.record() is None


def test_the_spec_key_is_valid_only_as_true():
    base = dict(step="build", attempt=1, outputs=[], run=None, progress_path=None,
                baseline_session=None)
    assert "cut_off" not in long_step.turn_spec(**base)
    spec = long_step.turn_spec(**base, cut_off=True)
    assert spec["cut_off"] is True and long_step._valid_spec(spec)
    assert long_step._valid_spec(long_step.turn_spec(**base))
    assert not long_step._valid_spec({**spec, "cut_off": False})
    assert not long_step._valid_spec({**spec, "cut_off": 1})


@linux
async def test_an_owned_step_cut_off_twice_stops_like_in_process(case):
    from garuda.acp.fake_agent import MODE_AUTHORITY
    from garuda.flows import artifacts as art
    from garuda.flows.engine import StepLaunch
    from garuda.runtime.owned_role import execute_owned_role, prepare_owned_step
    from garuda.runtime.roles import RolePlan

    workspace, parent, store = case
    fixture = workspace.parent / "owned_acp.py"
    state = workspace.parent / "fake-state.json"
    fixture.write_text(
        "import sys\n"
        f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
        "from garuda.acp import fake_agent\n"
        f"raise SystemExit(fake_agent.main(['--profile','max-tokens-always',"
        f"'--state-file',{str(state)!r}]))\n")
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 1}}))
    capability = parent.delegate(f"{parent.session_id}:build:1")
    spec = long_step.turn_spec(step="build", attempt=1, outputs=["summary"], run=None,
                               progress_path=None, baseline_session=None, cut_off=True)
    launch = StepLaunch(parent.session_id, "build", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "build it\n\n" + art.instructions(["summary"]), str(workspace),
                        capability, 1, False, store, turns=spec, limits=None)
    request = prepare_owned_step(launch)
    assert json.loads(request.payload)["turns"] == spec
    result = await asyncio.wait_for(execute_owned_role(request, capability), 120)
    assert result.turns["turns"] == 2 and result.turns["continuations"] == 1
    assert result.turns["stop"]["code"] == "flow.step_cut_off"
    assert long_step.valid_record(result.turns)
    assert not parent._quarantined


def test_the_stop_is_registered_everywhere():
    code = "flow.step_cut_off"
    assert code == long_step.CUT_OFF_STOP == engine.CUT_OFF_STOP
    assert code in engine.RESUMABLE_CHECKED_STOPS
    assert code in engine.RETRYABLE_STOPS
    assert code in branching.ROUTABLE_STOPS
    assert code not in long_step.LOOP_STOPS  # not a long_run pause
    assert "protections" in FLOWS_SETTING_KEYS
    from garuda.flows import memory

    assert code in memory._PAUSES
    js = (Path(__file__).resolve().parents[1]
          / "garuda/interfaces/web/static/views_sessions.js").read_text()
    assert js.count(f'"{code}"') == 2  # REPLACED_STOPS and FLOW_STOPS


# --- the recorded switch ----------------------------------------------------------------

async def test_the_flow_records_the_switch_and_a_resume_uses_it(repo, tmp_path, monkeypatch):
    """The switch is #1210's (``protections.record``/``recorded``); the cut-off spec follows
    the value the flow recorded, never the live setting."""
    _on(tmp_path, monkeypatch, "max-tokens-then-done")
    runner = _runner(repo, outputs=())
    result = await asyncio.wait_for(runner.run(), 90)
    assert result.completed, result.stopped
    meta = SessionStore().load_meta(result.flow_session)
    assert meta[protections.META_KEY] == {"version": 1, "on": True}
    _settings(protections=False)  # the setting changed after the flow started
    assert protections.enabled() is False
    resumed = _runner(repo, outputs=(), flow_session=result.flow_session)
    resumed.protections = protections.recorded(meta)  # what a resume sets (#1210)
    step = {"id": "build", "outputs": []}
    plan = type("P", (), {"kind": "acp"})()
    spec = await resumed._turn_spec(step, plan, 2, None, [])
    assert spec is not None and spec["cut_off"] is True


# --- switch off -------------------------------------------------------------------------

async def test_with_the_switch_off_nothing_changes(repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "max-tokens-then-done")
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 90)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert receipt["status"] == "done"
    assert not {"turns", "continuations", "rotations", "repairs", "sessions"} & set(receipt)
    off_prompts = _prompts(state)
    assert len(off_prompts) == 1
    assert protections.META_KEY not in SessionStore().load_meta(result.flow_session)
    runner = _runner(repo, outputs=())
    plan = type("P", (), {"kind": "acp"})()
    assert await runner._turn_spec({"id": "build", "outputs": []}, plan, 1, None, []) is None
    # The step prompt is the same one a switch-on flow sends first.
    state.unlink()
    _settings(protections=True)
    await asyncio.wait_for(_runner(repo, outputs=()).run(), 90)
    assert _prompts(state)[0] == off_prompts[0]


def test_an_invalid_value_is_off_and_leaves_branching_alone(tmp_path, monkeypatch):
    path = tmp_path / "settings.yaml"
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(path))
    path.write_text(yaml.safe_dump({"flows": {"protections": "yes", "branching": True}}))
    assert protections.enabled() is False
    assert branching.enabled() is True
    path.write_text(yaml.safe_dump({"flows": {"protections": True}}))
    assert protections.enabled() is True and branching.enabled() is False
    path.write_text(yaml.safe_dump({"flows": "oops"}))
    assert protections.enabled() is False
    path.unlink()
    assert protections.enabled() is False


async def test_flow_show_says_one_continuation_once(repo, tmp_path, monkeypatch, capsys):
    from tests.test_patch_change import _show

    _on(tmp_path, monkeypatch, "max-tokens-then-done")
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 90)
    assert result.completed, result.stopped
    out = await asyncio.to_thread(_show, result, monkeypatch, capsys)
    assert out.count(", 1 continuation") == 1 and "1 continuations" not in out


async def test_a_refusal_after_the_continuation_stops_the_step(tmp_path):
    """Never recorded done: the continuation's refusal leaves the work unfinished."""
    for outputs in ((), ("summary",)):
        hook = _hook(tmp_path, outputs=outputs)
        assert (await hook(_report(1, "cut", stop="max_tokens"))).reason == "cut_off"
        decision = await hook(_report(2, _block("summary"), stop="refusal"))
        assert decision.action == "finish" and decision.reason == "refusal"
        assert hook.stop["code"] == "flow.step_refused"
        assert hook.record()["continuations"] == 1 and long_step.valid_record(hook.record())
    # A refusal with no continuation before it is not this hook's to stop (#1216).
    first = _hook(tmp_path)
    assert (await first(_report(1, "no", stop="refusal"))).reason == "refusal"
    assert first.stop is None


async def test_a_resume_uses_the_value_the_flow_started_with(repo, tmp_path, monkeypatch):
    """A real ``run(resume=True)``: started on, resumed with the setting off, the step
    still gets the cut-off continuation (and the reverse)."""
    state = _on(tmp_path, monkeypatch, "max-tokens-always")
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 120)
    assert result.stopped is not None and result.stopped.code == "flow.step_cut_off"
    assert len(_log(state)) == 2
    _settings(protections=False)
    resumed = await asyncio.wait_for(
        _runner(repo, outputs=(), flow_session=result.flow_session).run(resume=True), 120)
    assert resumed.stopped is not None and resumed.stopped.code == "flow.step_cut_off"
    assert len(_log(state)) == 4  # attempt 2 also got its one continuation
    second = [r for r in engine.receipts(SessionStore(), result.flow_session)
              if r["attempt"] == 2]
    assert second[0]["continuations"] == 1


async def test_a_resume_of_a_flow_started_off_stays_off(repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "max-tokens-always")
    steps = [{"id": "build", "role": "coder", "outputs": []},
             {"id": "after", "role": "coder", "outputs": ["summary"]}]
    result = await asyncio.wait_for(_runner(repo, outputs=(), steps=steps).run(), 120)
    # Off: the cut-off build counts as done; the next step's reply has no block.
    assert result.stopped is not None and result.stopped.code == "flow.output_missing"
    assert protections.META_KEY not in SessionStore().load_meta(result.flow_session)
    _settings(protections=True)
    before = len(_log(state))
    resumed = await asyncio.wait_for(_runner(repo, outputs=(), steps=steps,
                                             flow_session=result.flow_session).run(resume=True),
                                     120)
    assert resumed.stopped is not None and resumed.stopped.code == "flow.output_missing"
    receipts = [r for r in engine.receipts(SessionStore(), result.flow_session)
                if r["step"] == "after"]
    assert receipts[-1].get("continuations", 0) == 0  # no cut-off continuation: still off
    assert len(_log(state)) - before == 2  # the one turn and its repair, as before
