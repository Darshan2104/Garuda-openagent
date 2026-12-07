"""The completion gate wants the final state checked (#988).

Terminal-Bench vf2-speedup: the coder re-timed its benchmark, edited the code
again, and finished without re-running anything; the speed test it skipped was
the one that failed. Checks offered at the gate run after every edit, so the
gap is a completion that offers none after the run edited past its last check.
"""

from garuda.core.completion import latest_execution
from garuda.core.events import EventStore, EventType
from garuda.core.loop import DefaultAgent
from garuda.core.modes import apply_mode_preset
from garuda.core.verifier import CompletionGateState, CompletionVerifier
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.types import AgentConfig, ExecResult, ToolCall
from garuda.workspace.local import LocalEnvironment

SUMMARY = "Sped up the matcher in vf2.py and re-timed the benchmark."
STALE = {"command": "python3 bench.py", "failed": False, "edited_after": True}


class _Env:
    def __init__(self):
        self.ran = []

    async def execute(self, command, timeout=None, **kwargs):
        self.ran.append(command)
        return ExecResult(stdout="ok", stderr="", exit_code=0, duration_ms=1)


def _config(mode="interactive"):
    config = AgentConfig(max_turns=8)
    apply_mode_preset(config, mode)
    return config


async def _verify(commands, latest, gate, mode="interactive"):
    return await CompletionVerifier().verify_with_commands(
        task="Make vf2.py faster.", summary=SUMMARY, verification_commands=commands,
        env=_Env(), config=_config(mode), latest_execution=latest, gate=gate)


async def test_a_completion_with_no_check_after_an_edit_is_refused_once():
    gate = CompletionGateState()
    first = await _verify([], STALE, gate)
    assert first.approved is False
    assert first.checklist["checked_after_last_edit"] is False
    assert "python3 bench.py" in first.feedback
    assert first.commands_unexamined is True
    # Asked once: a resubmission with a reason is judged as before, never locked out.
    second = await _verify([], STALE, gate)
    assert second.approved is True and second.has_command_evidence is False


async def test_inspection_only_evidence_after_an_edit_is_refused():
    result = await _verify(["cat vf2.py"], STALE, CompletionGateState())
    assert result.approved is False and "cat vf2.py" not in result.feedback


async def test_a_check_offered_at_the_gate_runs_after_the_edit_and_approves():
    result = await _verify(["python3 bench.py"], STALE, CompletionGateState())
    assert result.approved is True and result.has_command_evidence is True


async def test_no_edit_since_the_check_or_no_check_at_all_is_unchanged():
    assert (await _verify([], {**STALE, "edited_after": False}, CompletionGateState())).approved
    assert (await _verify([], None, CompletionGateState())).approved


async def test_a_read_only_run_is_not_asked():
    assert (await _verify([], STALE, CompletionGateState(), mode="readonly")).approved


def _bash(events, call_id, command, failed=False):
    events.append(EventType.TOOL_CALL, {"id": call_id, "name": "bash",
                                        "arguments": {"command": command}})
    events.append(EventType.TOOL_RESULT, {"tool_call_id": call_id, "name": "bash",
                                          "content": "", "is_error": failed})


def _edit(events, call_id, failed=False, denied=False):
    events.append(EventType.TOOL_RESULT, {"tool_call_id": call_id, "name": "edit", "content": "",
                                          "is_error": failed, "permission_denied": denied})


def test_latest_execution_records_an_edit_after_it():
    events = EventStore()
    _edit(events, "0")  # before any check: nothing to go stale
    _bash(events, "1", "python3 bench.py")
    assert latest_execution(events)["edited_after"] is False
    _edit(events, "2", failed=True)
    _edit(events, "3", denied=True)
    assert latest_execution(events)["edited_after"] is False
    _edit(events, "4")
    assert latest_execution(events)["edited_after"] is True
    _bash(events, "5", "cat vf2.py")  # inspection does not refresh it
    assert latest_execution(events)["edited_after"] is True
    _bash(events, "6", "python3 bench.py")
    assert latest_execution(events)["edited_after"] is False


def test_a_follow_up_run_does_not_inherit_an_earlier_turns_edit():
    """The trail spans the session's turns; the refuse-once latch is per run."""
    from garuda.core.completion import CompletionGate

    events = EventStore()
    _bash(events, "1", "python3 bench.py")
    _edit(events, "2")  # the earlier turn ended check -> edit
    assert latest_execution(events)["edited_after"] is True
    gate = CompletionGate(task="t", config=_config(), context=None, env=None, events=events,
                          tool_map={})
    assert gate.run_start == len(events.get_all())
    assert latest_execution(events, gate.run_start)["edited_after"] is False
    _edit(events, "3")  # an edit in this run after the (earlier) check still counts
    assert latest_execution(events, gate.run_start)["edited_after"] is True


def _call(call_id, name, **arguments):
    return ModelResponse(content=None, tool_calls=[ToolCall(id=call_id, name=name,
                                                            arguments=arguments)])


async def test_end_to_end_the_run_must_check_its_final_edit(tmp_path):
    (tmp_path / "vf2.py").write_text("x = 1\n")
    result = await DefaultAgent().run(
        task="Make vf2.py faster.", env=LocalEnvironment(tmp_path), tools=default_tools(),
        config=_config(), model=ScriptModel([
            _call("c1", "bash", command="python3 -c 'import vf2; assert vf2.x == 1'"),
            _call("c2", "write_file", path="vf2.py", content="x = 22  # a different size, so no stale .pyc\n"),
            _call("t1", "task_complete", summary=SUMMARY, verification_commands=[]),
            _call("t2", "task_complete", summary=SUMMARY,
                  verification_commands=["python3 -c 'import vf2; assert vf2.x == 22'"]),
        ]))
    verdicts = [e["payload"] for e in result.metadata["events"]
                if e["type"] == EventType.VERIFICATION.value]
    assert [v["approved"] for v in verdicts] == [False, True]
    assert "assert vf2.x == 1" in verdicts[0]["feedback"]
    assert result.success
    assert result.metadata["completion_gate"]["self_check"] == "passed"
