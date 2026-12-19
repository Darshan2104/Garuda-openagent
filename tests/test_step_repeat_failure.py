"""A flow step stops a harness agent that repeats one failing call (#1206 part 2).

Behind ``flows.protections``: the turn spec carries ``repeat_watch``, the adapter ends
a turn that repeated one failing tool call, and the step hook sends one fresh harness
session with a note, then pauses with ``flow.step_repeated_failure``.
"""

import asyncio
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path

import pytest

from garuda.acp.protocol import AcpRepeatError
from garuda.core import read_model
from garuda.core.sessions import SessionStore
from garuda.flows import branching, engine, long_step
from garuda.flows.long_step import StepTurns
from tests.planted_bugs import Fault, assert_catches
from tests.test_long_step import _install, _log, _report, _runner, _settled, _spec, linux
from tests.test_long_step import case as case  # noqa: F401 - fixture
from tests.test_long_step import repo as repo  # noqa: F401 - fixture
from tests.test_runtime_cli import _main

CODE = "flow.step_repeated_failure"
SECRET = "sk-" + "ant-api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"


def _on(tmp_path):
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text() + "flows:\n  protections: true\n")


def _off():
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text().replace("flows:\n  protections: true\n", ""))


def _garuda_lines(prompt):
    return [line for line in prompt.splitlines() if line.startswith("[garuda]")]


def _error(**kw):
    evidence = {"kind": "execute", "call": "ls /missing-dir", "count": 5,
                "outcome": "0123456789abcdef", "error": "ls: no such directory",
                "tool_call_id": "t1", **kw}
    return AcpRepeatError("repeated", evidence=evidence)


def _hook(tmp_path, *, run=None, outputs=(), can_rotate=True):
    spec = long_step.turn_spec(step="build", attempt=1, outputs=list(outputs), run=run,
                               progress_path=str(tmp_path / "progress" / "build-1.jsonl"),
                               baseline_session=None, repeat_watch=True)
    return StepTurns(spec, step_prompt="STEP PROMPT", store=SessionStore(),
                     workspace=str(tmp_path), session_id=str(uuid.uuid4()),
                     can_rotate=can_rotate)


def _repeat_report(turn, error=None):
    report = _report(turn, error=error or _error(), stop="cancelled")
    return report


# --- the flow, switch on ---------------------------------------------------------------

async def test_a_plain_step_gets_one_fresh_session_and_finishes(repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "1",
                     "--repeat-count", "20")
    _on(tmp_path)
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 120)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert receipt["status"] == "done" and receipt["rotations"] == 1
    entries = receipt["repeated_failure"]
    assert len(entries) == 1 and entries[0]["count"] == 5 and entries[0]["turn"] == 1
    assert "ls /missing-dir" in entries[0]["call"]
    assert re.fullmatch(r"[0-9a-f]{16}", entries[0]["outcome"])
    log = _log(state)
    assert len(log) == 2 and len(receipt["harness_sessions"]) == 2
    prompt = log[1]["prompt"]
    assert "build it" in prompt and "ended the last turn of step `build`" in prompt
    assert "missing-dir" in prompt
    assert not [line for line in _garuda_lines(prompt) if "missing-dir" in line]
    fenced = [line for line in prompt.splitlines() if "missing-dir" in line]
    assert fenced and all(line.startswith("| ") for line in fenced)


async def test_a_second_trip_pauses_the_step_resumably_and_never_retries(
        repo, tmp_path, monkeypatch, capsys):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2",
                     "--repeat-count", "20")
    _on(tmp_path)
    steps = [{"id": "build", "role": "coder", "outputs": [], "retries": 1}]
    result = await asyncio.wait_for(_runner(repo, outputs=(), steps=steps).run(), 120)
    assert result.stopped is not None and result.stopped.code == CODE
    assert "missing-dir" not in str(result.stopped)
    store = SessionStore()
    receipt = _settled(result, store)  # one attempt: not retried
    assert receipt["status"] == "stopped" and receipt["stop"]["code"] == CODE
    assert len(receipt["repeated_failure"]) == 2
    assert receipt["turns"] == 2 and receipt["rotations"] == 1
    assert "missing-dir" not in receipt["stop"]["message"]
    assert len(_log(state)) == 2
    assert store.load_meta(result.flow_session)["flow_stop"]["code"] == CODE
    # Two journal entries for the attempt: the rotation inside it adds none.
    assert [e["event"] for e in engine.journal(store, result.flow_session)
            if e.get("step") == "build"] == ["intent", "receipt"]

    code, shown = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                        "--workspace", str(repo))
    assert code == 0
    assert CODE in shown, shown
    assert "repeated failure: 5x bash(ls /missing-dir)" in shown, shown

    again = await asyncio.wait_for(
        _runner(repo, outputs=(), steps=steps, flow_session=result.flow_session).run(resume=True),
        120)
    assert again.completed, again.stopped
    assert [r["attempt"] for r in engine.receipts(store, result.flow_session)] == [1, 2]


async def test_a_step_with_outputs_gets_its_blocks_from_the_fresh_session(
        repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "1",
                     "--repeat-count", "20")
    _on(tmp_path)
    result = await asyncio.wait_for(_runner(repo).run(), 120)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert receipt["outputs"][0]["type"] == "summary" and receipt["rotations"] == 1
    assert len(receipt["repeated_failure"]) == 1
    assert len(_log(state)) == 2


async def test_a_long_run_step_rotates_with_its_brief_then_stops(repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2",
                     "--repeat-count", "20")
    _on(tmp_path)
    result = await asyncio.wait_for(_runner(repo, outputs=(), long_run={}).run(), 120)
    assert result.stopped is not None and result.stopped.code == CODE
    receipt = _settled(result)
    assert receipt["rotations"] == 1 and len(receipt["repeated_failure"]) == 2
    prompt = _log(state)[1]["prompt"]
    assert long_step.FIRST_TURN_LINE in prompt and "build it" in prompt
    assert "Garuda ended its last turn because one tool call kept failing" in prompt
    assert "ended the last turn of step `build`" in prompt
    assert not [line for line in _garuda_lines(prompt) if "missing-dir" in line]


@pytest.mark.parametrize("mode", ["errors", "calls", "success", "time"])
async def test_modes_that_never_count_change_nothing(repo, tmp_path, monkeypatch, mode):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "1",
                     "--repeat-count", "8", "--repeat-mode", mode)
    _on(tmp_path)
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 120)
    assert result.completed, result.stopped
    receipt = _settled(result)
    assert len(_log(state)) == 1
    for key in ("turns", "rotations", "repeated_failure", "sessions", "repairs"):
        assert key not in receipt


@linux
@pytest.mark.parametrize("repeat_turns, stops", [(1, False), (2, True)])
async def test_an_owned_step_runs_the_same_hook_and_proves_closure(case, repeat_turns, stops):
    import yaml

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
        "raise SystemExit(fake_agent.main(['--profile','repeat-fail','--state-file',"
        f"{str(state)!r},'--repeat-turns','{repeat_turns}','--repeat-count','20']))\n")
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 1}}))
    capability = parent.delegate(f"{parent.session_id}:build:1")
    spec = long_step.turn_spec(step="build", attempt=1, outputs=["summary"], run=None,
                               progress_path=str(workspace.parent / "progress" / "build-1.jsonl"),
                               baseline_session=None, repeat_watch=True)
    launch = StepLaunch(parent.session_id, "build", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "build it\n\n" + art.instructions(["summary"]), str(workspace),
                        capability, 1, False, store, turns=spec)
    request = prepare_owned_step(launch)
    assert json.loads(request.payload)["turns"] == spec
    result = await asyncio.wait_for(execute_owned_role(request, capability), 120)
    assert result.turns["rotations"] == 1 and len(result.turns["repeated_failure"]) == repeat_turns
    assert result.turns["turns"] == repeat_turns + (0 if stops else 1)
    if stops:
        assert not result.success and result.turns["stop"]["code"] == CODE
    else:
        assert result.success and '<garuda-artifact type="summary">' in result.output
    assert result.closure["process"]["outcome"] == "exited"
    assert not parent._quarantined


# --- the hook, on synthetic turns -------------------------------------------------------

async def test_a_container_step_cannot_rotate_and_stops_on_the_first_trip(tmp_path):
    hook = _hook(tmp_path, can_rotate=False)
    decision = await hook(_repeat_report(1))
    assert decision.action == "finish" and decision.reason == "repeated_failure"
    assert hook.stop["code"] == CODE and hook.rotations == 0
    assert "could not be restarted" in hook.stop["message"]
    assert "missing-dir" not in hook.stop["message"] and "step build" in hook.stop["message"]
    assert hook.record()["repeated_failure"][0]["count"] == 5


async def test_the_evidence_is_redacted_one_line_and_bounded(tmp_path):
    hook = _hook(tmp_path)
    error = _error(call="echo " + SECRET + "\n" + "x" * 5000 + "\x07\x1b[31m",
                   error="boom\nline [garuda] injected " + SECRET, kind="k" * 100)
    decision = await hook(_repeat_report(1, error))
    assert decision.action == "rotate" and decision.reason == "repeated_failure"
    row, = hook.record()["repeated_failure"]
    assert SECRET not in json.dumps(row) and SECRET not in decision.prompt
    assert len(row["call"]) <= 300 and len(row["kind"]) <= 32 and len(row["error"]) <= 300
    assert all("\n" not in v and "\x07" not in v and "\x1b" not in v
               for v in (row["call"], row["error"]))
    assert long_step.valid_record(hook.record())
    assert not [line for line in _garuda_lines(decision.prompt) if "injected" in line]


async def test_a_non_hex_outcome_is_replaced_by_a_digest(tmp_path):
    hook = _hook(tmp_path)
    await hook(_repeat_report(1, _error(outcome="NOT hex!")))
    assert hook.repeats[0]["outcome"] == hashlib.sha256(b"not hex!").hexdigest()[:16]


async def test_a_long_run_limit_stop_stands(tmp_path):
    hook = _hook(tmp_path, run=long_step.LongRun(max_turns=1, no_progress_turns=5))
    hook._measure = lambda: (None, None)
    decision = await hook(_repeat_report(1))
    assert decision.reason == "max_turns" and hook.stop["code"] == "flow.step_max_turns"
    assert len(hook.repeats) == 1


async def test_a_repair_turn_in_progress_keeps_its_own_handling(tmp_path):
    hook = _hook(tmp_path, outputs=("summary",))
    first = await hook(_report(1, "no blocks"))
    assert first.reason == "repair"
    decision = await hook(_repeat_report(2))
    assert decision.reason == "repair_failed" and not hook.repeats and hook.stop is None


def test_a_plain_step_without_a_repeat_records_nothing(tmp_path):
    assert _hook(tmp_path).record() is None


def _record(**kw):
    row = {"turn": 1, "kind": "execute", "call": "ls", "count": 5,
           "outcome": "0123456789abcdef", "error": "e"}
    base = {"sessions": ["s"], "harness_sessions": [None], "turns": 1, "rotations": 1,
            "continuations": 0, "repairs": [], "repeated_failure": [row]}
    return {**base, **kw}, row


def test_valid_record_refuses_unbounded_or_malformed_repeat_evidence():
    record, row = _record()
    assert long_step.valid_record(record)
    for bad in ([row, row, row], [{**row, "extra": 1}], [{**row, "call": "x" * 301}],
                [{**row, "outcome": "XYZ"}], [{**row, "call": "a\nb"}], [], "x",
                [{k: v for k, v in row.items() if k != "kind"}]):
        assert not long_step.valid_record(_record(repeated_failure=bad)[0]), bad
    stop = {"code": CODE, "message": "m"}
    assert long_step.valid_record({**record, "stop": stop})
    assert long_step.receipt_fields({**record, "stop": stop})["repeated_failure"] == [row]
    assert "stop" not in long_step.receipt_fields({**record, "stop": stop})


def test_the_note_never_lets_agent_text_start_a_garuda_line():
    def scenario(root):
        hook = _hook(root)
        decision = asyncio.run(hook(_repeat_report(1, _error(error="no such directory"))))
        lines = _garuda_lines(decision.prompt)
        assert not [line for line in lines if "missing-dir" in line or "no such" in line], lines
        assert len(lines) >= 5 and "missing-dir" in decision.prompt
    assert_catches(scenario, Fault("unfenced-note", _unfenced, r"missing-dir"),
                   Path(os.environ.get("TMPDIR", "/tmp")) / f"planted-{uuid.uuid4().hex}")


def _unfenced(mp):
    def fenced(blocks):
        return "[garuda] fence", {kind: "[garuda] " + text for kind, text in blocks}

    mp.setattr(long_step, "_fenced", fenced)


# --- the spec ---------------------------------------------------------------------------

def test_the_spec_adds_repeat_watch_only_when_asked_and_validates_it():
    plain = _spec()
    assert "repeat_watch" not in plain and long_step._valid_spec(plain)
    watched = long_step.turn_spec(step="build", attempt=1, outputs=[], run=None,
                                  progress_path=None, baseline_session=None, repeat_watch=True)
    assert watched["repeat_watch"] is True and long_step._valid_spec(watched)
    assert {k: v for k, v in watched.items() if k != "repeat_watch"} == {
        **_spec(outputs=()), }
    for bad in (False, 1, "yes", None):
        assert not long_step._valid_spec({**plain, "repeat_watch": bad})
    assert not long_step._valid_spec({**plain, "other": True})
    # #1205 (merged first) added cut_off as the other optional key.
    assert long_step._OPTIONAL_SPEC_KEYS == frozenset({"cut_off", "repeat_watch"})
    assert long_step.repeat_kw(watched) and not long_step.repeat_kw(plain)


def test_the_code_is_registered_resumable_and_documented():
    assert CODE in long_step.LOOP_STOPS and CODE == engine.REPEATED_FAILURE_STOP
    assert CODE in engine.RESUMABLE_CHECKED_STOPS
    assert CODE not in engine.RETRYABLE_STOPS and CODE not in branching.ROUTABLE_STOPS
    assert read_model.pause_kinds()[CODE] == "repeated_failure"
    root = Path(__file__).resolve().parents[1]
    for page in ("docs/reference/troubleshooting.md", "docs/workflows/recovery.md",
                 "docs/workflows/long-running-steps.md"):
        assert CODE in (root / page).read_text(), page
    assert CODE in (root / "garuda/interfaces/web/static/views_sessions.js").read_text()
    from garuda.flows import memory

    assert CODE in memory._PAUSES and "repeated_failure" in memory.REASONS
    assert "flow.step_repeated_failure" in (
        root / "docs/reference/troubleshooting.md").read_text().split("checked flow resumes only")[1]


# --- the switch ---------------------------------------------------------------------------

class _Calls:
    def __init__(self, monkeypatch):
        from garuda.interfaces import runtime_cli

        self.kwargs = []
        real = runtime_cli.run_acp_task

        async def wrapper(*args, **kwargs):
            self.kwargs.append(kwargs)
            return await real(*args, **kwargs)

        monkeypatch.setattr(runtime_cli, "run_acp_task", wrapper)


async def test_switch_off_runs_one_plain_turn_exactly_as_today(repo, tmp_path, monkeypatch):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "1",
                     "--repeat-count", "8")
    calls = _Calls(monkeypatch)
    runner = _runner(repo, outputs=())
    step = runner.flow["steps"][0]
    digest = json.dumps(runner.flow, sort_keys=True)
    result = await asyncio.wait_for(runner.run(), 120)
    assert result.completed and runner.protections is False
    assert json.dumps(runner.flow, sort_keys=True) == digest
    receipt = _settled(result)
    for key in ("turns", "rotations", "repeated_failure", "sessions", "repairs"):
        assert key not in receipt
    assert len(_log(state)) == 1 and "gave up" in receipt.get("output", "gave up")
    assert calls.kwargs and all("repeat_watch" not in kw for kw in calls.kwargs)
    assert await runner._turn_spec(step, _Plan(), 1, None, []) is None


class _Plan:
    kind = "acp"


async def test_switch_off_spec_for_a_step_with_outputs_is_todays(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "repeat-fail")
    runner = _runner(repo)
    runner.launch_kind = "flow"
    step = runner.flow["steps"][0]
    spec = await runner._turn_spec(step, _Plan(), 1, None, [])
    assert spec is not None and "repeat_watch" not in spec and long_step._valid_spec(spec)
    runner.protections = True
    watched = await runner._turn_spec(step, _Plan(), 1, None, [])
    # The switch also adds #1205's cut_off continuation to a plain step's spec.
    assert watched == {**spec, "cut_off": True, "repeat_watch": True}
    plain = {"id": "p", "role": "coder"}
    assert (await runner._turn_spec(plain, _Plan(), 1, None, []))["repeat_watch"] is True
    runner.protections = False
    assert await runner._turn_spec(plain, _Plan(), 1, None, []) is None


async def test_a_resume_uses_the_recorded_switch_not_the_live_setting(
        repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2", "--repeat-count", "20")
    calls = _Calls(monkeypatch)
    _on(tmp_path)
    first = await asyncio.wait_for(_runner(repo, outputs=()).run(), 120)
    assert first.stopped.code == CODE
    _off()
    again = await asyncio.wait_for(
        _runner(repo, outputs=(), flow_session=first.flow_session).run(resume=True), 120)
    assert again.completed, again.stopped
    assert [("repeat_watch" in kw) for kw in calls.kwargs] == [True, True]


async def test_a_flow_started_off_stays_off_when_resumed_on(repo, tmp_path, monkeypatch):
    # Without the switch a plain step stays unwatched: three looping prompts (its turn,
    # then the repair turn of a step with outputs) stop it with output_missing.
    _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2", "--repeat-count", "20")
    calls = _Calls(monkeypatch)
    first = await asyncio.wait_for(_runner(repo).run(), 120)
    assert first.stopped is not None and first.stopped.code == "flow.output_missing"
    _on(tmp_path)
    again = await asyncio.wait_for(
        _runner(repo, flow_session=first.flow_session).run(resume=True), 120)
    assert again.completed, again.stopped
    assert calls.kwargs and all("repeat_watch" not in kw for kw in calls.kwargs)


def test_the_retry_of_a_failed_read_only_step_does_not_cover_the_code():
    from garuda.flows import protections

    assert CODE not in engine.RETRYABLE_STOPS
    assert protections.default_retries({"id": "r"}, on=True, read_only=True, refused=False) == 1


# --- redact before bounding (#1206 part 4) -------------------------------------------------

# Built at run time; each matches one of garuda/context/redact.py's own patterns.
SECRETS = {
    "github": "ghp_" + "Ab3" * 12,
    "slack": "xoxb-" + "1234567890-" + "abcDEF" * 4,
    "anthropic": "sk-" + "ant-" + "api03-" + "Zq9" * 13,
    "aws": "AKIA" + "ABCD2345EFGH6789",
}


def _secret_command(secret):
    # The old 160-character label bound fell 9 characters into the secret: short of its
    # pattern, so the cut prefix was never redacted.
    return "echo " + "x" * 145 + " " + secret


def _secret_error(secret):
    # The old 300-character error bound fell 10 characters into the secret.
    return "z" * 289 + " " + secret + " tail of the error"


def _leaks(text, secret):
    return secret[:6] in text


def _rewrite_watched_updates(monkeypatch, command, error):
    """The fake's repeated call, as the watch sees it, carries ``command`` and ``error``."""
    from garuda.acp.repeat_watch import RepeatWatch

    real = RepeatWatch.observe

    def observe(self, update):
        if isinstance(update, dict) and isinstance(update.get("rawInput"), dict):
            update = {**update, "rawInput": {**update["rawInput"], "command": command}}
            if "content" in update:
                update["content"] = [{"type": "content",
                                      "content": {"type": "text", "text": error}}]
        return real(self, update)

    monkeypatch.setattr(RepeatWatch, "observe", observe)


@pytest.mark.parametrize("name", sorted(SECRETS))
async def test_a_secret_cut_by_the_old_bounds_is_redacted_everywhere(
        repo, tmp_path, monkeypatch, capsys, name):
    from garuda.flows import protections

    secret = SECRETS[name]
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2",
                     "--repeat-count", "20")
    _rewrite_watched_updates(monkeypatch, _secret_command(secret), _secret_error(secret))
    _on(tmp_path)
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 120)
    assert result.stopped is not None and result.stopped.code == CODE
    store = SessionStore()
    receipt = _settled(result, store)
    rows = receipt["repeated_failure"]
    assert len(rows) == 2
    for row in rows:
        assert row["call"].startswith("bash(echo x") and "[REDACTED:" in row["call"]
        assert row["error"].endswith("[REDACTED:")  # redacted, then bounded at 300
        assert not _leaks(json.dumps(row), secret), row
    assert not _leaks(json.dumps(receipt), secret)
    note = _log(state)[1]["prompt"]
    assert "ended the last turn of step `build`" in note and "[REDACTED:" in note
    assert not _leaks(note, secret)
    assert not _leaks(str(result.stopped), secret)

    code, shown = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                        "--workspace", str(repo))
    assert code == 0 and "repeated failure: 5x bash(echo x" in shown, shown
    assert "[REDACTED:" in shown and not _leaks(shown, secret), shown
    # The switch put the watch on the step (no repeat_watch key): recorded and shown.
    assert store.load_meta(result.flow_session)[protections.APPLIED_KEY][
        "repeat_watch"] == ["build"]
    assert "repeated-failure watch on ACP steps build" in shown, shown


def _watched_evidence(command, error):
    """Real watch evidence for five identical failures of ``command`` with ``error``."""
    from garuda.acp.repeat_watch import RepeatWatch

    watch, evidence = RepeatWatch(), None
    for i in range(5):
        tool = f"c{i}"
        watch.observe({"sessionUpdate": "tool_call", "toolCallId": tool, "kind": "execute",
                       "status": "pending", "rawInput": {"command": command}})
        evidence = watch.observe({
            "sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": error}}]})
    assert evidence is not None
    return evidence


def test_the_watch_and_hook_together_never_leak_a_secret_prefix():
    def scenario(root):
        for secret in SECRETS.values():
            evidence = _watched_evidence(_secret_command(secret), _secret_error(secret))
            hook = _hook(root)
            decision = asyncio.run(hook(_repeat_report(
                1, AcpRepeatError("repeated", evidence=evidence))))
            row, = hook.record()["repeated_failure"]
            assert not _leaks(json.dumps(row), secret), "secret prefix leaked " + secret[:4]
            assert not _leaks(decision.prompt, secret), "secret prefix leaked " + secret[:4]
            # Checked after the leaks, so a bound-before-redact bug fails on the leak.
            assert "[REDACTED:" in row["call"] and "[REDACTED:" in decision.prompt

    assert_catches(scenario, Fault("bound-before-redact", _bound_first, r"secret prefix leaked"),
                   Path(os.environ.get("TMPDIR", "/tmp")) / f"planted-{uuid.uuid4().hex}")


def _bound_first(mp):
    # Today's bug: the watch cut the label and the error before anyone redacted them.
    from garuda.acp import repeat_watch

    mp.setattr(repeat_watch, "_EVIDENCE_CAP", 300)
    mp.setattr(repeat_watch, "_capped", lambda text: text[:300])
    real = repeat_watch.call_label
    mp.setattr(repeat_watch, "call_label", lambda call, limit=160: real(call))


async def test_control_characters_never_reach_the_receipt_or_the_note(tmp_path):
    marks = ("\x1b", "\x00", "\r", " ", "\x85", "\t", "\xa0")
    evidence = _watched_evidence(
        "echo a\x1b[31mb\x00c\rd e\x85f\tg\xa0h", "boom\x1b[0m x\x00y\rz w\x85v\tu\xa0t")
    hook = _hook(tmp_path)
    decision = await hook(_repeat_report(1, AcpRepeatError("repeated", evidence=evidence)))
    row, = hook.record()["repeated_failure"]
    for mark in marks:
        assert mark not in row["call"] and mark not in row["error"], repr(mark)
        assert mark not in decision.prompt, repr(mark)
    assert row["call"].startswith("bash(echo a [31mb c d e f g h")
    assert long_step.valid_record(hook.record())


async def test_flow_show_redacts_a_stored_call_it_did_not_write(repo, tmp_path, monkeypatch,
                                                               capsys):
    # A hand-edited or older receipt: flow show redacts before it bounds, too.
    _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2", "--repeat-count", "20")
    _on(tmp_path)
    result = await asyncio.wait_for(_runner(repo, outputs=()).run(), 120)
    assert result.stopped.code == CODE
    store = SessionStore()
    path = next((engine.flow_dir(store, result.flow_session) / "receipts").iterdir())
    receipt = json.loads(path.read_text())
    secret = SECRETS["github"]
    receipt["repeated_failure"][-1]["call"] = "bash(" + "x " * 140 + secret + ")\x1b[1m"
    path.chmod(0o600)  # receipts are written read-only
    path.write_text(json.dumps(receipt))
    code, shown = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                        "--workspace", str(repo))
    assert code == 0 and "repeated failure: 5x bash(x x" in shown, shown
    assert "[REDACTED:" in shown and not _leaks(shown, secret) and "\x1b" not in shown, shown


# --- the repeat_watch key (#1206 part 4) ---------------------------------------------------

def _keyed(repo, *, flow_key=None, step_key=None, outputs=(), **kw):
    """A runner whose flow went through the garuda.yaml loader with the given keys."""
    from garuda.config import garuda_yaml as gy
    from garuda.flows.engine import FlowRunner
    from garuda.flows.launch import launch_step

    step = {"id": "build", "role": "coder", "outputs": list(outputs)}
    if step_key is not None:
        step["repeat_watch"] = step_key
    flow = {"steps": [step]}
    if flow_key is not None:
        flow["repeat_watch"] = flow_key
    resolved = gy.resolve(gy.parse({"version": 1, "roles": {"coder": {"harness": "fakeacp"}},
                                    "flows": {"one": flow}}), None)
    flow = json.loads(json.dumps(resolved.config["flows"]["one"]))
    return FlowRunner(SessionStore(), repo, "one", flow, resolved, task="build it",
                      launcher=launch_step, **kw)


async def test_a_flow_key_false_turns_the_switch_s_watch_off(repo, tmp_path, monkeypatch):
    from garuda.flows import protections

    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "1",
                     "--repeat-count", "8")
    calls = _Calls(monkeypatch)
    _on(tmp_path)
    runner = _keyed(repo, flow_key=False)
    result = await asyncio.wait_for(runner.run(), 120)
    assert result.completed, result.stopped
    assert runner.protections is True
    receipt = _settled(result)
    for key in ("turns", "rotations", "repeated_failure", "sessions", "repairs"):
        assert key not in receipt
    assert len(_log(state)) == 1 and "gave up" in receipt.get("output", "gave up")
    assert calls.kwargs and all("repeat_watch" not in kw for kw in calls.kwargs)
    step = runner.steps[0]
    # The switch still gives the step #1205's cut_off spec, but no repeat watch.
    spec = await runner._turn_spec(step, _Plan(), 1, None, [])
    assert spec is not None and spec["cut_off"] is True and "repeat_watch" not in spec
    with_outputs = {**step, "outputs": ["summary"]}
    spec = await runner._turn_spec(with_outputs, _Plan(), 1, None, [])
    assert spec is not None and "repeat_watch" not in spec
    applied = SessionStore().load_meta(result.flow_session).get(protections.APPLIED_KEY) or {}
    assert "repeat_watch" not in applied


async def test_a_step_key_wins_over_the_flow_key(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "repeat-fail")
    off = _keyed(repo, flow_key=True, step_key=False)
    off.launch_kind = "flow"
    assert await off._turn_spec(off.steps[0], _Plan(), 1, None, []) is None
    on = _keyed(repo, flow_key=False, step_key=True)
    on.launch_kind = "flow"
    assert (await on._turn_spec(on.steps[0], _Plan(), 1, None, []))["repeat_watch"] is True
    flow_on = _keyed(repo, flow_key=True)
    flow_on.launch_kind = "flow"
    assert (await flow_on._turn_spec(flow_on.steps[0], _Plan(), 1, None, []))[
        "repeat_watch"] is True
    for runner in (off, on, flow_on):
        runner.protections = True
    # Under the switch the step gets #1205's cut_off spec, never the repeat watch.
    spec = await off._turn_spec(off.steps[0], _Plan(), 1, None, [])
    assert spec["cut_off"] is True and "repeat_watch" not in spec


def test_the_key_decides_over_the_switch_and_a_planted_bug_is_caught(repo, tmp_path,
                                                                     monkeypatch):
    _install(tmp_path, monkeypatch, "repeat-fail")
    runner = _keyed(repo, step_key=False)
    runner.launch_kind, runner.protections = "flow", True

    def scenario(root):
        spec = asyncio.run(runner._turn_spec({**runner.steps[0], "outputs": ["summary"]},
                                             _Plan(), 1, None, []))
        assert "repeat_watch" not in spec, "the step's repeat_watch: false was ignored"

    assert_catches(scenario, Fault("key-ignored", _key_ignored, r"repeat_watch: false"),
                   Path(os.environ.get("TMPDIR", "/tmp")) / f"planted-{uuid.uuid4().hex}")


def _key_ignored(mp):
    from garuda.flows import protections

    mp.setattr(protections, "repeat_watch_on", lambda flow, step, on: bool(on))


async def test_a_step_key_true_watches_without_the_switch(repo, tmp_path, monkeypatch, capsys):
    state = _install(tmp_path, monkeypatch, "repeat-fail", "--repeat-turns", "2",
                     "--repeat-count", "20")
    calls = _Calls(monkeypatch)
    runner = _keyed(repo, step_key=True)
    result = await asyncio.wait_for(runner.run(), 120)
    assert runner.protections is False
    assert result.stopped is not None and result.stopped.code == CODE
    receipt = _settled(result)
    assert receipt["stop"]["code"] == CODE and len(receipt["repeated_failure"]) == 2
    assert receipt["rotations"] == 1 and len(_log(state)) == 2
    assert [("repeat_watch" in kw) for kw in calls.kwargs] == [True]
    code, shown = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                        "--workspace", str(repo))
    assert code == 0 and "protections:" not in shown, shown


async def test_a_flow_without_the_key_keeps_its_switch_off_turns(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "repeat-fail")
    runner = _keyed(repo)
    assert "repeat_watch" not in runner.flow and "repeat_watch" not in runner.flow["steps"][0]
    assert runner.flow == _runner(repo, outputs=()).flow
