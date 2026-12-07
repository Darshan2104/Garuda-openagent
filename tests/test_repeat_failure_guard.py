"""Escalation for stuck runs (#976): repeated identical failures, ignored generic
nudges, and responses that call no tool.

Replays the two Terminal-Bench patterns — a small model running the identical
failing ``ls -la /workspace`` ~25 times while the generic failure-streak nudge
fired over and over, and ``ls -la /app`` (and ``ls -la /app 2>&1``) failing ~15
times interleaved with a working ``ls -la`` — and checks that legitimate retries
are left alone.
"""

from pathlib import Path

import pytest

from garuda.agents.loader import load_profile
from garuda.core.events import EventStore
from garuda.core.loop import DefaultAgent
from garuda.core.repeat_guard import (
    RepeatFailureGuard,
    error_summary,
    fingerprint,
    outcome_digest,
)
from garuda.core.steering import (
    CONTINUE_NUDGE,
    FAILURE_STREAK_THRESHOLD,
    REPEAT_THRESHOLD,
    Steering,
)
from garuda.model.config import ConfigError
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.types import AgentConfig, Role, ToolCall, ToolResult
from garuda.workspace.local import LocalEnvironment

MISSING = "ls -la /nonexistent-garuda-repeat-guard"


def _call(name: str, cid: str, **arguments) -> ModelResponse:
    return ModelResponse(content=None, tool_calls=[ToolCall(id=cid, name=name, arguments=arguments)])


def _bash(command: str, cid: str) -> ModelResponse:
    return _call("bash", cid, command=command)


def _done(cid: str = "done") -> ModelResponse:
    return _call("task_complete", cid, summary="Wrapped up the task fully.")


async def _run(tmp_path: Path, responses, **config):
    events = EventStore()
    config.setdefault("max_turns", 30)
    result = await DefaultAgent().run(
        task="t", model=ScriptModel(responses=responses), env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=AgentConfig(**config), events=events,
    )
    return result, events


def _guard_events(events: EventStore, action: str | None = None, kind: str | None = None) -> list[dict]:
    found = [e["payload"] for e in events.get_all() if e["type"] == "repeated_failure"]
    return [p for p in found
            if (action is None or p["action"] == action)
            and (kind is None or p.get("kind", "tool_call") == kind)]


def _tool_text(result, cid: str) -> str:
    return next(m.content for m in result.messages if m.role == Role.TOOL and m.tool_call_id == cid)


def _session_end(events: EventStore) -> dict:
    return next(e["payload"] for e in events.get_all() if e["type"] == "session_end")


def _user_notes(result, prefix: str) -> list[str]:
    return [m.content for m in result.messages if m.role == Role.USER and m.content.startswith(prefix)]


# --- the trace patterns --------------------------------------------------------

async def test_identical_failure_steers_then_blocks_without_executing(tmp_path: Path):
    # A failing command with a visible side effect, so execution can be counted.
    command = "echo x >> attempts.log; ls /nonexistent-garuda-repeat-guard"
    responses = [_bash(command, f"c{i}") for i in range(1, 6)] + [_done()]
    result, events = await _run(tmp_path, responses)

    # Four executions; the fifth identical call was refused before it ran.
    assert (tmp_path / "attempts.log").read_text().count("x") == 4
    blocked = _tool_text(result, "c5")
    assert blocked.startswith("[repeat blocked]")
    assert "No such file or directory" in blocked
    assert "identical to the call at turn 1" in blocked

    steers = _user_notes(result, "[repeated failure]")
    assert len(steers) == 1
    assert "/nonexistent-garuda-repeat-guard" in steers[0]
    assert "No such file or directory" in steers[0]
    assert "will be blocked" in steers[0]

    assert [p["action"] for p in _guard_events(events)] == ["steer", "block"]
    steer = _guard_events(events, "steer")[0]
    assert steer["failures"] == 3 and steer["tool"] == "bash"


async def test_replay_prove_plus_comm_blocks_by_the_fifth_and_winds_down(tmp_path: Path):
    # ~25 identical `ls -la /workspace`-style failures in a row, nudges ignored.
    responses = [_bash(MISSING, f"c{i}") for i in range(1, 26)]
    result, events = await _run(tmp_path, responses, max_turns=40, force_final_submission=False)

    assert _tool_text(result, "c5").startswith("[repeat blocked]")
    assert not result.success
    assert _session_end(events)["reason"] == "repeated_failure"
    actions = [p["action"] for p in _guard_events(events)]
    assert actions.count("steer") == 1
    assert actions.count("stop") == 1
    # 4 executions + 5 blocks request the stop; one final turn follows, then the run ends.
    assert result.turns <= 11
    assert _user_notes(result, "[repeated failure] The run is ending")
    final = [e["payload"] for e in events.get_all()
             if e["type"] == "budget" and e["payload"].get("stage") == "final_turn"]
    assert final and final[0]["reason"] == "repeated_failure"


async def test_replay_overfull_hbox_interleaved_with_a_working_read(tmp_path: Path):
    # `ls -la /app` failing, sometimes as `... 2>&1`, interleaved with a working
    # `ls -la` and `pwd`: never consecutive, still the same attempt.
    responses = [
        _bash(MISSING, "a1"), _bash("ls -la", "ok1"), _bash(f"{MISSING} 2>&1", "a2"),
        _bash("pwd", "ok2"), _bash(MISSING, "a3"), _bash("ls -la", "ok3"),
        _bash(f"{MISSING} 2>&1", "a4"), _bash("ls -la", "ok4"), _bash(MISSING, "a5"), _done(),
    ]
    result, events = await _run(tmp_path, responses)
    assert _tool_text(result, "a5").startswith("[repeat blocked]")
    assert [p["action"] for p in _guard_events(events)] == ["steer", "block"]
    # The working reads were never touched.
    assert all("[repeat blocked]" not in _tool_text(result, f"ok{i}") for i in range(1, 5))


# --- legitimate retries are left alone -------------------------------------------

async def test_a_changing_result_never_escalates(tmp_path: Path):
    # Polling-style: fails every time, but the output differs between calls.
    command = "echo x >> poll.log; wc -c < poll.log; exit 1"
    responses = [_bash(command, f"p{i}") for i in range(1, 8)] + [_done()]
    result, events = await _run(tmp_path, responses)
    assert (tmp_path / "poll.log").read_text().count("x") == 7
    assert _guard_events(events) == []


async def test_a_succeeding_identical_read_is_never_blocked(tmp_path: Path):
    (tmp_path / "f.txt").write_text("hello\n")
    responses = [_bash("cat f.txt", f"s{i}") for i in range(1, 9)] + [_done()]
    result, events = await _run(tmp_path, responses)
    assert _guard_events(events) == []
    assert all("[repeat blocked]" not in _tool_text(result, f"s{i}") for i in range(1, 9))


async def test_a_changed_command_runs(tmp_path: Path):
    responses = [_bash(MISSING, f"a{i}") for i in range(1, 5)] + [
        _bash("ls -la /nonexistent-garuda-other", "b1"), _done()]
    result, events = await _run(tmp_path, responses)
    assert not _tool_text(result, "b1").startswith("[repeat blocked]")
    assert _guard_events(events, "block") == []


async def test_a_write_lets_the_retry_run(tmp_path: Path):
    # The command that failed four times succeeds once the missing file exists.
    responses = [_bash("cat made.txt", f"a{i}") for i in range(1, 5)] + [
        _call("write_file", "w", path="made.txt", content="now here\n"),
        _bash("cat made.txt", "a5"), _done()]
    result, events = await _run(tmp_path, responses)
    assert "now here" in _tool_text(result, "a5")
    assert _guard_events(events, "block") == []


async def test_a_write_that_did_not_help_rearms_only_one_attempt(tmp_path: Path):
    # A write grants the identical call one real run; failing identically again
    # carries the count on, so an unrelated write cannot hide the loop.
    responses = [_bash(MISSING, f"a{i}") for i in range(1, 5)] + [
        _call("write_file", "w", path="other.txt", content="x\n"),
        _bash(MISSING, "a5"), _bash(MISSING, "a6"), _done()]
    result, events = await _run(tmp_path, responses)
    assert not _tool_text(result, "a5").startswith("[repeat blocked]")
    assert _tool_text(result, "a6").startswith("[repeat blocked]")


async def test_a_failed_workspace_change_rearms_nothing(tmp_path: Path):
    responses = [_bash(MISSING, f"a{i}") for i in range(1, 5)] + [
        _bash("cp /nonexistent-garuda-src dest.txt", "w"),
        _bash(MISSING, "a5"), _done()]
    result, events = await _run(tmp_path, responses)
    assert _tool_text(result, "a5").startswith("[repeat blocked]")


# --- empty / no-tool responses --------------------------------------------------

async def test_no_tool_responses_get_a_specific_note_then_end_the_run(tmp_path: Path):
    responses = [ModelResponse(content=None, tool_calls=[]) for _ in range(20)]
    result, events = await _run(tmp_path, responses, force_final_submission=False)

    assert not result.success
    assert _session_end(events)["reason"] == "no_tool_calls"
    # Two plain nudges, then the specific note counting responses.
    nudges = [m.content for m in result.messages if m.role == Role.USER and m.content == CONTINUE_NUDGE]
    assert len(nudges) == 2
    notes = _user_notes(result, "[no tool call] Your last 3 responses")
    assert notes and "(the latest was empty)" in notes[0] and "ends after 2 more" in notes[0]
    assert _user_notes(result, "[no tool call] The run is ending")
    assert [p["action"] for p in _guard_events(events, kind="no_tool_response")] == ["steer", "stop"]
    # 5 tool-free responses request the stop, then one final turn; the run ends at
    # the top of the next (reported like an exhausted budget: the turn it stopped on).
    assert result.turns == 7
    assert sum(1 for e in events.get_all() if e["type"] == "model_response") == 6


async def test_a_tool_call_resets_the_no_tool_streak(tmp_path: Path):
    text = ModelResponse(content="thinking about it", tool_calls=[])
    responses = [text, text, _bash("pwd", "p1"), text, text, _bash("pwd", "p2"), _done()]
    result, events = await _run(tmp_path, responses)
    assert _guard_events(events, kind="no_tool_response") == []
    assert not _user_notes(result, "[no tool call]")


async def test_no_tool_stop_can_be_turned_off(tmp_path: Path):
    responses = [ModelResponse(content=None, tool_calls=[]) for _ in range(8)]
    result, events = await _run(tmp_path, responses, max_turns=8, no_tool_stop_after=0,
                                force_final_submission=False)
    assert _session_end(events)["reason"] == "max_turns"
    assert [p["action"] for p in _guard_events(events, kind="no_tool_response")] == ["steer"]


# --- configuration ----------------------------------------------------------------

async def test_thresholds_are_configurable_and_zero_disables_blocking(tmp_path: Path):
    responses = [_bash(MISSING, f"a{i}") for i in range(1, 9)] + [_done()]
    result, events = await _run(tmp_path, responses, repeat_failure_block_after=0)
    assert [p["action"] for p in _guard_events(events)] == ["steer"]
    assert all(not _tool_text(result, f"a{i}").startswith("[repeat blocked]") for i in range(1, 9))


async def test_lower_thresholds_block_and_stop_sooner(tmp_path: Path):
    responses = [_bash(MISSING, f"a{i}") for i in range(1, 20)]
    result, events = await _run(
        tmp_path, responses, repeat_failure_steer_after=2, repeat_failure_block_after=2,
        repeat_failure_stop_after=1, force_final_submission=False)
    assert _tool_text(result, "a3").startswith("[repeat blocked]")
    assert _session_end(events)["reason"] == "repeated_failure"
    # a1, a2 run; a3 is blocked and requests the stop; a4 is the final turn.
    assert sum(1 for e in events.get_all() if e["type"] == "model_response") == 4


def _agent(tmp_path: Path, limits: str):
    agents = tmp_path / "ws" / ".agent" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "stuck.yaml").write_text("version: 1\nlimits: " + limits + "\n")
    return load_profile("stuck", extra_dir=agents)


def test_agent_definition_limits_reach_the_config(tmp_path: Path):
    config = _agent(tmp_path, "{repeat_failure_steer_after: 2, repeat_failure_block_after: 3, "
                              "repeat_failure_stop_after: 0, no_tool_stop_after: 9}").to_agent_config()
    assert (config.repeat_failure_steer_after, config.repeat_failure_block_after,
            config.repeat_failure_stop_after, config.no_tool_stop_after) == (2, 3, 0, 9)


def test_defaults():
    config = AgentConfig()
    assert (config.repeat_failure_steer_after, config.repeat_failure_block_after,
            config.repeat_failure_stop_after, config.no_tool_stop_after) == (3, 4, 5, 5)


@pytest.mark.parametrize("key", ["repeat_failure_block_after", "no_tool_stop_after"])
def test_negative_limits_are_refused(tmp_path: Path, key: str):
    with pytest.raises(ConfigError) as caught:
        _agent(tmp_path, "{" + key + ": -1}")
    assert f"limits.{key}" in str(caught.value)


# --- generic counters escalate instead of resetting ---------------------------------

def _steering() -> Steering:
    return Steering(max_turns=50, started_at=0.0, deadline_at=None)


def test_repetition_nudge_escalates_instead_of_repeating():
    steering = _steering()
    for _ in range(REPEAT_THRESHOLD * 3):
        steering.note_repetition("bash:same")
    notes = steering.pending_notes
    assert len(notes) == 3
    assert notes[0].startswith("You have now executed the exact same tool call 3 times")
    assert "6 times in a row" in notes[1] and "do NOT issue it again" in notes[1]
    assert "9 times in a row" in notes[2]


def test_failure_streak_escalates_and_names_the_failures():
    steering = _steering()
    events = EventStore()
    steered = [
        steering.record_failure_streak(True, False, events, turn, failure=f"bash(ls /x{turn % 2}): (exit 1) nope")
        for turn in range(1, FAILURE_STREAK_THRESHOLD * 2 + 1)
    ]
    assert steered.count(True) == 2
    first, second = steering.pending_notes
    assert "The last 3 tool calls all failed" in first
    assert second.startswith("[failure streak] The last 6 tool calls")
    assert "bash(ls /x0): (exit 1) nope" in second and "bash(ls /x1): (exit 1) nope" in second
    levels = [e["payload"]["level"] for e in events.get_all() if e["payload"].get("steered")]
    assert levels == [1, 2]
    # A success ends the streak and forgets the failures.
    steering.record_failure_streak(False, True, events, 9)
    assert steering.failure_streak == 0 and steering.failure_recent == []


# --- unit level ----------------------------------------------------------------

def _fail(cid: str, text: str = "exit_code: 1\nstdout:\n\nstderr:\nls: /x: No such file or directory"):
    return ToolResult(tool_call_id=cid, content=text, is_error=True)


def test_blocking_is_suspended_while_background_work_runs():
    live = [True]
    guard = RepeatFailureGuard(volatile=lambda: live[0])
    call = ToolCall(id="1", name="bash", arguments={"command": "curl localhost:8000"})
    for _ in range(6):
        guard.observe(call, _fail("1", "curl: (7) Failed to connect"))
    assert guard.check(call) is None
    live[0] = False
    assert guard.check(call) is not None


def test_task_complete_is_never_counted_or_blocked():
    guard = RepeatFailureGuard(steer_after=1, block_after=1, stop_after=1)
    call = ToolCall(id="1", name="task_complete", arguments={"summary": "done"})
    for _ in range(5):
        guard.observe(call, _fail("1", "Rejected: run the tests"))
    assert guard.check(call) is None and guard.failure_count(call) == 0


def test_fingerprint_ignores_whitespace_and_stream_redirects_but_not_arguments():
    a = ToolCall(id="1", name="bash", arguments={"command": "ls  -la   /app "})
    b = ToolCall(id="2", name="bash", arguments={"command": "ls -la /app"})
    c = ToolCall(id="3", name="bash", arguments={"command": "ls -la /app 2>&1"})
    d = ToolCall(id="4", name="bash", arguments={"command": "ls -la /app/"})
    assert fingerprint(a) == fingerprint(b) == fingerprint(c) != fingerprint(d)


def test_only_a_one_line_shell_command_is_normalised():
    # Quoted text and multi-line bodies keep their whitespace.
    quoted = [ToolCall(id=str(i), name="bash", arguments={"command": c})
              for i, c in enumerate(['grep "a  b" f', 'grep "a b" f'])]
    assert fingerprint(quoted[0]) != fingerprint(quoted[1])
    heredoc = [ToolCall(id=str(i), name="bash", arguments={"command": f"python - <<EOF\nif x:\n{pad}y()\nEOF"})
               for i, pad in enumerate(["  ", "    "])]
    assert fingerprint(heredoc[0]) != fingerprint(heredoc[1])
    edits = [ToolCall(id=str(i), name="edit",
                      arguments={"path": "a.py", "old_string": f"{pad}return x", "new_string": "return y"})
             for i, pad in enumerate(["  ", "    "])]
    assert fingerprint(edits[0]) != fingerprint(edits[1])


async def test_edits_differing_only_in_indentation_are_never_blocked(tmp_path: Path):
    # A model correcting an edit's indentation really changed the call, even when
    # every attempt fails with the same "not found" error.
    (tmp_path / "a.py").write_text("def f():\n    return 1\n")
    pads = ["", " ", "  ", "   ", "     ", "      "]
    responses = [_call("edit", f"e{i}", path="a.py", old_string=f"{pad}return 2", new_string="return 3")
                 for i, pad in enumerate(pads)] + [_done()]
    result, events = await _run(tmp_path, responses)
    texts = [_tool_text(result, f"e{i}") for i in range(len(pads))]
    assert len({error_summary(t) for t in texts}) == 1  # the same error every time
    assert all("[repeat blocked]" not in t for t in texts)
    assert _guard_events(events) == []


def test_outcome_digest_ignores_the_stream_but_not_the_exit_code():
    on_stderr = "exit_code: 1\nstdout:\n\nstderr:\nls: /x: No such file or directory"
    on_stdout = "exit_code: 1\nstdout:\nls: /x: No such file or directory\nstderr:\n"
    other_exit = "exit_code: 2\nstdout:\n\nstderr:\nls: /x: No such file or directory"
    assert outcome_digest(on_stderr) == outcome_digest(on_stdout) != outcome_digest(other_exit)


def test_error_summary_names_the_exit_code_and_first_error_line():
    assert error_summary(_fail("1").content) == "(exit 1) ls: /x: No such file or directory"
    assert error_summary("Cannot read x.txt: missing") == "Cannot read x.txt: missing"


def test_stop_is_requested_after_the_configured_number_of_blocks():
    guard = RepeatFailureGuard(steer_after=0, block_after=2, stop_after=2)
    call = ToolCall(id="1", name="bash", arguments={"command": "false"})
    guard.observe(call, _fail("1"))
    guard.observe(call, _fail("1"))
    assert guard.check(call) is not None and not guard.stop_requested
    assert guard.check(call) is not None and guard.stop_requested


def test_a_memo_pointer_to_the_same_failure_counts_as_the_same_outcome():
    """The action memo may answer a repeated failed read with a pointer to the
    earlier result instead of a copy; that is the same failure, not a new one."""
    guard = RepeatFailureGuard(steer_after=3, block_after=4, stop_after=0)
    call = ToolCall(id="r", name="read_file", arguments={"path": "/missing.py"})
    error = "Cannot read /missing.py: [Errno 2] No such file or directory"
    guard.observe(call, ToolResult(tool_call_id="r1", content=error, is_error=True))
    pointer = ("[unchanged] Identical read_file call already made at step 1; the workspace "
               "has not been modified since, and that full result is still in the conversation "
               "above. Use it instead of re-reading.")
    for n in range(2, 5):
        guard.observe(call, ToolResult(tool_call_id=f"r{n}", content=pointer, is_error=True))
    assert guard.failure_count(call) == 4
    blocked = guard.check(call)
    assert blocked is not None and "No such file or directory" in blocked.content
