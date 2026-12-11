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
    DETACHED_WINDOW_S,
    RepeatFailureGuard,
    depends_on_time,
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
    call = ToolCall(id="1", name="bash", arguments={"command": "cat out/ready.txt"})
    for _ in range(6):
        guard.observe(call, _fail("1", "cat: out/ready.txt: No such file or directory"))
    assert guard.check(call) is None
    live[0] = False
    # The work ending may have changed the outcome: one more real attempt (#1017).
    assert guard.check(call) is None
    guard.observe(call, _fail("1", "cat: out/ready.txt: No such file or directory"))
    assert guard.failure_count(call) == 7  # the count carries on
    assert guard.check(call) is not None
    assert guard.check(call) is not None  # the re-arm is one-shot


def test_the_end_of_background_work_rearms_failures_counted_during_it():
    # #1017: 4 identical failures while a task runs, then the task ends.
    live = [True]
    guard = RepeatFailureGuard(steer_after=3, block_after=4, stop_after=2, volatile=lambda: live[0])
    call = ToolCall(id="r", name="read_file", arguments={"path": "out.txt"})
    error = "Cannot read out.txt: [Errno 2] No such file or directory"
    for _ in range(4):
        guard.observe(call, ToolResult(tool_call_id="r", content=error, is_error=True))
        assert guard.check(call) is None
    live[0] = False
    assert guard.check(call) is None
    guard.observe(call, ToolResult(tool_call_id="r", content=error, is_error=True))
    assert guard.failure_count(call) == 5
    assert guard.check(call) is not None
    assert guard.check(call) is not None and guard.stop_requested


def test_the_steer_does_not_promise_a_block_while_background_work_runs():
    for live, blocked_wording in ((True, False), (False, True)):
        notes: list[str] = []
        guard = RepeatFailureGuard(queue=notes.append, volatile=lambda live=live: live)
        call = ToolCall(id="r", name="read_file", arguments={"path": "out.txt"})
        for _ in range(3):
            guard.observe(call, ToolResult(tool_call_id="r", content="Cannot read out.txt: missing",
                                           is_error=True))
        assert len(notes) == 1
        assert ("will be blocked" in notes[0]) is blocked_wording
        assert ("Nothing it depends on has changed" in notes[0]) is blocked_wording
        # Nor that it is never refused: only the one attempt after the work ends is left.
        assert ("runs once more" in notes[0]) is not blocked_wording
        assert "changes over time" not in notes[0]


class _TaskIdModel(ScriptModel):
    """Fills the ``TASK`` placeholder in a ``task_output`` call with the id the
    preceding ``bash_background`` result reported, and creates ``release`` (from
    outside the run, so no tool call re-arms the guard) as it issues that call."""

    def __init__(self, release: Path, **kwargs):
        super().__init__(**kwargs)
        self._release = release

    async def complete(self, messages, tools=None, temperature=None, max_tokens=None):
        response = await super().complete(messages, tools, temperature, max_tokens)
        for call in response.tool_calls or []:
            if call.arguments.get("task_id") == "TASK":
                started = next(m.content for m in messages
                               if m.role == Role.TOOL and "Started background task" in (m.content or ""))
                call.arguments["task_id"] = started.split("Started background task ")[1].split()[0]
                self._release.touch()
        return response


async def test_a_read_after_a_background_task_finishes_is_not_refused(tmp_path: Path):
    # #1017: the flow the harness recommends — start a job, read too early a few
    # times, wait with task_output, then read the result.
    # The task writes out.txt only once released, and the release comes with the
    # wait call, so the four reads fail however slow the machine is. No
    # workspace-changing tool call comes between the reads and the wait: only
    # the task's end can re-arm the read.
    release = tmp_path.parent / f"{tmp_path.name}-release"
    command = (f"i=0; while [ ! -f '{release}' ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done; "
               f"[ -f '{release}' ] && echo RESULT-42 > out.txt")
    responses = (
        [_call("bash_background", "bg", command=command)]
        + [_call("read_file", f"r{i}", path="out.txt") for i in range(1, 5)]
        + [_call("task_output", "wait", task_id="TASK", wait_seconds=30)]
        + [_call("read_file", "final", path="out.txt"), _done()]
    )
    events = EventStore()
    result = await DefaultAgent().run(
        task="t", model=_TaskIdModel(release, responses=responses),
        env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=AgentConfig(max_turns=30), events=events,
    )
    assert all("No such file" in _tool_text(result, f"r{i}") for i in range(1, 5))
    assert "exited" in _tool_text(result, "wait")
    assert "RESULT-42" in _tool_text(result, "final")
    assert _guard_events(events, "block") == []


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


# --- review of PR #989: only a call that cannot change outcome is refused --------

async def test_polling_a_starting_service_is_steered_but_never_refused(tmp_path: Path):
    # `sleep && curl -sf .../health` fails identically while a service starts. It
    # must never be refused, and never count toward ending the run.
    probe = "sleep 0.01 && curl -sf http://127.0.0.1:9/health"
    responses = [_bash(probe, f"p{i}") for i in range(1, 9)] + [_done()]
    result, events = await _run(tmp_path, responses)
    assert all("[repeat blocked]" not in _tool_text(result, f"p{i}") for i in range(1, 9))
    assert [p["action"] for p in _guard_events(events)] == ["steer"]
    assert _guard_events(events, "steer")[0]["time_dependent"] is True
    steer = _user_notes(result, "[repeated failure]")[0]
    assert "Wait once, with a bound" in steer and "will be blocked" not in steer
    assert _session_end(events).get("reason") != "repeated_failure"


def test_a_detached_launch_suspends_refusals_for_a_while():
    # `docker compose up -d`, then a probe the classifier cannot tell is waiting.
    now = [0.0]
    guard = RepeatFailureGuard(clock=lambda: now[0])
    guard.observe(ToolCall(id="u", name="bash", arguments={"command": "docker compose up -d"}),
                  ToolResult(tool_call_id="u", content="exit_code: 0\nstarted"))
    probe = ToolCall(id="1", name="bash", arguments={"command": "cat /srv/app/ready"})
    for _ in range(6):
        guard.observe(probe, _fail("1", "cat: /srv/app/ready: No such file or directory"))
    now[0] = DETACHED_WINDOW_S - 1
    assert guard.check(probe) is None
    now[0] = DETACHED_WINDOW_S + 1
    # The window closing re-arms what was counted during it (#1017).
    assert guard.check(probe) is None
    guard.observe(probe, _fail("1", "cat: /srv/app/ready: No such file or directory"))
    assert guard.check(probe) is not None


@pytest.mark.parametrize(("name", "arguments", "expected"), [
    ("bash", {"command": "ls -la /workspace"}, False),
    ("bash", {"command": "python -m pytest -q tests/test_x.py"}, False),
    ("bash", {"command": "cat /app/out.txt | head -5"}, False),
    ("read_file", {"path": "/workspace/a.py"}, False),
    ("edit", {"path": "a.py", "old_string": "a", "new_string": "b"}, False),
    ("bash", {"command": "sleep 5 && cat ready.txt"}, True),
    ("bash", {"command": "curl -sf localhost:8080/health"}, True),
    ("bash", {"command": "until nc -z localhost 5432; do sleep 1; done"}, True),
    ("bash", {"command": "ps aux | grep server"}, True),
    ("bash", {"command": "docker logs web"}, True),
    ("bash", {"command": "python -c 'import time; time.sleep(2); print(open(\"f\").read())'"}, True),
    ("bash", {"command": "python check.py --url http://127.0.0.1:8000/"}, True),
    ("code_cell", {"code": "import time\ntime.sleep(1)\nresult = tool('ls', {})"}, True),
    ("task_output", {"task_id": "t1"}, True),
    ("web_fetch", {"url": "https://example.com"}, True),
    ("some_mcp_tool", {"q": "x"}, True),
])
def test_depends_on_time(name, arguments, expected):
    assert depends_on_time(ToolCall(id="1", name=name, arguments=arguments)) is expected


def test_a_timed_out_call_is_never_refused():
    guard = RepeatFailureGuard()
    call = ToolCall(id="1", name="bash", arguments={"command": "python -m pytest -q"})
    for _ in range(6):
        guard.observe(call, _fail("1", "Command timed out after 120s and was killed."))
    assert guard.failure_count(call) == 6 and guard.check(call) is None


def test_task_output_is_never_refused():
    guard = RepeatFailureGuard()
    call = ToolCall(id="1", name="task_output", arguments={"task_id": "t1"})
    for _ in range(6):
        guard.observe(call, _fail("1", "Unknown background task: t1"))
    assert guard.check(call) is None


def test_the_original_976_case_still_escalates_and_stops():
    guard = RepeatFailureGuard()
    call = ToolCall(id="1", name="bash", arguments={"command": "ls -la /workspace"})
    error = "exit_code: 2\nstdout:\n\nstderr:\nls: cannot access '/workspace': No such file or directory"
    for _ in range(4):
        guard.observe(call, _fail("1", error))
    refusals = [guard.check(call) for _ in range(5)]
    assert all(r is not None for r in refusals) and guard.stop_requested


def _cell_runner(tmp_path: Path):
    from garuda.context.manager import ContextManager
    from garuda.core.action_memo import ActionMemo
    from garuda.core.permissions import PermissionEngine
    from garuda.core.side_effects import SideEffectLedger
    from garuda.core.tool_runner import ToolRunner
    from garuda.plugins.hooks import HookRegistry
    from garuda.tools.protocol import ToolContext

    env = LocalEnvironment(workspace_root=tmp_path)
    runner = ToolRunner(
        tool_map={tool.name: tool for tool in default_tools()}, env=env,
        ctx=ToolContext(session_id="cells"), context=ContextManager(model=None),
        permissions=PermissionEngine(workspace_root=env.workspace_root), hooks=HookRegistry(),
        events=EventStore(session_id="cells"), ledger=SideEffectLedger(), memo=ActionMemo(),
    )
    runner.repeat_guard = RepeatFailureGuard()
    return runner


async def test_a_retry_loop_inside_one_code_cell_cannot_trip_a_refusal(tmp_path: Path):
    # The nested calls of one cell reach the guard through the ordinary runner path
    # (the same bridge a code cell's tool() uses). Ten identical failures in one
    # cell count once and are never refused.
    runner = _cell_runner(tmp_path)
    for index in range(1, 11):
        out = await runner._run_cell_tool("bash", {"command": MISSING}, index, 1, "cell-a")
        assert out["is_error"] and "[repeat blocked]" not in out["content"]
    call = ToolCall(id="x", name="bash", arguments={"command": MISSING})
    assert runner.repeat_guard.failure_count(call) == 1
    assert runner.repeat_guard.blocked_total == 0


async def test_identical_failures_across_code_cells_still_escalate(tmp_path: Path):
    runner = _cell_runner(tmp_path)
    for cell in ("c1", "c2", "c3", "c4"):
        for index in (1, 2):
            await runner._run_cell_tool("bash", {"command": MISSING}, index, 1, cell)
    out = await runner._run_cell_tool("bash", {"command": MISSING}, 1, 1, "c5")
    assert out["content"].startswith("[repeat blocked]")


def test_a_workspace_change_cancels_a_pending_stop():
    guard = RepeatFailureGuard(steer_after=0, block_after=2, stop_after=1)
    call = ToolCall(id="1", name="bash", arguments={"command": "cat made.txt"})
    guard.observe(call, _fail("1"))
    guard.observe(call, _fail("1"))
    assert guard.check(call) is not None and guard.stop_requested
    write = ToolCall(id="w", name="write_file", arguments={"path": "made.txt", "content": "x"})
    guard.observe(write, ToolResult(tool_call_id="w", content="Wrote made.txt"))
    assert not guard.stop_requested and guard.blocked_total == 0


async def test_a_write_in_the_same_response_as_the_stopping_block_keeps_the_run_going(tmp_path: Path):
    both = ModelResponse(content=None, tool_calls=[
        ToolCall(id="a3", name="bash", arguments={"command": "cat made.txt"}),
        ToolCall(id="w", name="write_file", arguments={"path": "made.txt", "content": "now here\n"}),
    ])
    responses = [_bash("cat made.txt", "a1"), _bash("cat made.txt", "a2"), both,
                 _bash("cat made.txt", "a4"), _done()]
    result, events = await _run(tmp_path, responses, repeat_failure_steer_after=0,
                                repeat_failure_block_after=2, repeat_failure_stop_after=1)
    assert _tool_text(result, "a3").startswith("[repeat blocked]")
    assert "now here" in _tool_text(result, "a4")
    assert _session_end(events).get("reason") != "repeated_failure"
    assert not _user_notes(result, "[repeated failure] The run is ending")


def test_access_refusals_are_never_counted():
    guard = RepeatFailureGuard(steer_after=1, block_after=1, stop_after=1)
    call = ToolCall(id="1", name="read_file", arguments={"path": "/etc/secret"})
    for _ in range(5):
        guard.observe(call, ToolResult(tool_call_id="1", content="Access to /etc/secret denied",
                                       is_error=True, metadata={"permission_denied": True}))
    assert guard.failure_count(call) == 0 and guard.check(call) is None


@pytest.mark.parametrize(("name", "arguments", "error", "expected"), [
    ("edit", {"path": "a.py", "old_string": "x", "new_string": "y"},
     "old_string not found in a.py", "re-read the current text"),
    ("bash", {"command": "pytest -q"}, "(exit 1) FAILED tests/test_a.py::test_x - AssertionError",
     "Fix the cause it points at"),
    ("bash", {"command": "ls /missing"}, "(exit 2) ls: /missing: No such file or directory",
     "find out what is really there"),
    ("bash", {"command": "rg foo"}, "(exit 127) bash: rg: command not found", "not available"),
])
def test_advice_fits_the_tool_and_the_error(name, arguments, error, expected):
    guard = RepeatFailureGuard(steer_after=3, block_after=4, stop_after=0)
    notes: list[str] = []
    guard.queue = notes.append
    call = ToolCall(id="1", name=name, arguments=arguments)
    for _ in range(4):
        guard.observe(call, _fail("1", error))
    blocked = guard.check(call)
    assert blocked is not None
    for text in (notes[0], blocked.content):
        assert expected in text
        assert "pwd" not in text and "parent directory" not in text
