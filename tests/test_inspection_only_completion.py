"""Inspection-only verification is not proof the task is done.

Reproduces Terminal-Bench `prove-plus-comm` (session 3305cc05): `coqc` failed or
was not found, the agent then offered `cat plus_comm.v` as its only verification
command, and the interactive gate approved it as `self_check: passed`. Nothing had
ever compiled; the hidden tests failed 3 of 4.
"""

import pytest

from garuda.core.completion import latest_execution
from garuda.core.events import EventStore, EventType
from garuda.core.loop import DefaultAgent
from garuda.core.modes import apply_mode_preset
from garuda.core.permissions import PermissionEngine
from garuda.core.verifier import CompletionVerifier, has_discriminating_evidence
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.types import AgentConfig, ExecResult, ToolCall
from garuda.workspace.local import LocalEnvironment

SUMMARY = "Completed the proof of plus_comm in plus_comm.v and checked the file."


class _Env:
    """Every command exits 0 unless listed in ``results``."""

    def __init__(self, results=None):
        self.results = results or {}
        self.ran = []

    async def execute(self, command, timeout=None, **kwargs):
        self.ran.append(command)
        return ExecResult(stdout="Theorem plus_comm ...", stderr="", exit_code=self.results.get(command, 0),
                          duration_ms=1)


def _config(mode="interactive"):
    config = AgentConfig(max_turns=6)
    apply_mode_preset(config, mode)
    return config


async def _verify(commands, latest=None, mode="interactive", env=None):
    return await CompletionVerifier().verify_with_commands(
        task="Fix the proof in plus_comm.v and compile it with coqc.",
        summary=SUMMARY,
        verification_commands=commands,
        env=env or _Env(),
        config=_config(mode),
        latest_execution=latest,
    )


# --- the verifier rule -------------------------------------------------------

FAILED_COMPILE = {"command": "tbx 'coqc /workspace/plus_comm.v'", "failed": True,
                                       "edited_after": False}


async def test_inspection_only_evidence_after_a_failed_execution_is_rejected():
    """The trace's exact case: cat exits 0, the last compile exited 1."""
    result = await _verify(["cat /tmp/ws/plus_comm.v"], latest=FAILED_COMPILE)
    assert result.approved is False
    assert result.checklist["latest_execution_passed"] is False
    assert "coqc /workspace/plus_comm.v" in result.feedback
    assert "cat /tmp/ws/plus_comm.v" in result.feedback
    # The evidence it judged is still reported, classified.
    assert [e["class"] for e in result.evidence] == ["inspection"]
    # Not a lockout: a report-only task may still finish without commands.
    assert result.commands_unexamined is True


async def test_inspection_only_evidence_without_a_failed_execution_is_approved_as_no_evidence():
    result = await _verify(["cat plus_comm.v"], latest={"command": "make", "failed": False})
    assert result.approved is True
    assert result.has_command_evidence is False


async def test_execution_evidence_after_a_failed_execution_still_approves():
    result = await _verify(["coqc plus_comm.v", "cat plus_comm.v"], latest=FAILED_COMPILE)
    assert result.approved is True
    assert result.has_command_evidence is True


async def test_failing_verify_command_is_still_rejected_first():
    """fix-git behaviour: a failing verification command is the rejection reason."""
    env = _Env(results={"cat /workspace/plus_comm.v": 1})
    result = await _verify(["cat /workspace/plus_comm.v"], latest=FAILED_COMPILE, env=env)
    assert result.approved is False
    assert result.feedback.startswith("Verification command failed (exit 1)")
    assert result.commands_unexamined is False


async def test_readonly_runs_may_finish_on_inspection_after_a_failure():
    result = await _verify(["cat plus_comm.v"], latest=FAILED_COMPILE, mode="readonly")
    assert result.approved is True
    assert result.has_command_evidence is False


async def test_command_free_completion_after_a_failure_stays_the_no_evidence_approval():
    result = await _verify([], latest=FAILED_COMPILE)
    assert result.approved is True
    assert result.has_command_evidence is False


@pytest.mark.parametrize("classes,expected", [
    ([], False),
    (["inspection"], False),
    (["inspection", "syntax", "noop"], False),
    (["inspection", "execution"], True),
    (["assertion"], True),
])
def test_only_execution_or_assertion_evidence_counts(classes, expected):
    assert has_discriminating_evidence([{"class": c} for c in classes]) is expected


# --- reading the run's latest execution from its events ------------------------

def _bash(events, call_id, command, failed, **extra):
    events.append(EventType.TOOL_CALL, {"id": call_id, "name": "bash", "arguments": {"command": command}})
    events.append(EventType.TOOL_RESULT, {"tool_call_id": call_id, "name": "bash", "content": "",
                                          "is_error": failed, **extra})


def test_latest_execution_is_the_newest_discriminating_bash_command():
    events = EventStore()
    assert latest_execution(events) is None
    _bash(events, "1", "tbx 'coqc /workspace/plus_comm.v'", True)
    _bash(events, "2", "which coqc", True)                 # inspection: ignored
    _bash(events, "3", "ls /usr/bin/coqc*", True)          # inspection: ignored
    _bash(events, "4", "rm -rf /", True, permission_denied=True)  # never ran: ignored
    assert latest_execution(events) == {"command": "tbx 'coqc /workspace/plus_comm.v'", "failed": True,
                                       "edited_after": False}
    _bash(events, "5", "tbx 'coqc /workspace/plus_comm.v'", False)
    assert latest_execution(events) == {"command": "tbx 'coqc /workspace/plus_comm.v'", "failed": False,
                                       "edited_after": False}


# --- end to end through the native loop -----------------------------------------

def _call(call_id, name, **arguments):
    return ModelResponse(content=None, tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)])


def _complete(call_id, commands):
    return _call(call_id, "task_complete", summary=SUMMARY, verification_commands=commands)


def _verifications(result):
    return [e["payload"] for e in result.metadata["events"] if e["type"] == EventType.VERIFICATION.value]


async def _run(tmp_path, responses, mode="interactive"):
    config = _config(mode)
    permissions = (PermissionEngine(mode="readonly", workspace_root=str(tmp_path))
                   if mode == "readonly" else None)
    return await DefaultAgent().run(
        task="Fix the proof in plus_comm.v and compile it with coqc.",
        model=ScriptModel(responses), env=LocalEnvironment(tmp_path), tools=default_tools(),
        config=config, permissions=permissions,
    )


async def test_trace_replay_cat_after_failed_compile_is_not_a_passed_self_check(tmp_path):
    (tmp_path / "plus_comm.v").write_text("Theorem plus_comm : forall n m : nat, n + m = m + n.\n")
    result = await _run(tmp_path, [
        _call("c1", "bash", command="no-such-coqc-binary plus_comm.v"),  # exits 127, like the trace
        _complete("t1", ["cat plus_comm.v"]),
    ])
    first = _verifications(result)[0]
    assert first["approved"] is False
    assert first["evidence"][0]["class"] == "inspection"
    assert "no-such-coqc-binary plus_comm.v" in first["feedback"]
    assert not any(v.get("self_check") == "passed" for v in _verifications(result))
    assert result.metadata["completion_gate"]["self_check"] != "passed"


async def test_trace_replay_a_passing_execution_then_approves_as_passed(tmp_path):
    (tmp_path / "plus_comm.v").write_text("ok\n")
    result = await _run(tmp_path, [
        _call("c1", "bash", command="no-such-coqc-binary plus_comm.v"),
        _complete("t1", ["cat plus_comm.v"]),
        _complete("t2", ["grep -q ok plus_comm.v", "cat plus_comm.v"]),
    ])
    verdicts = _verifications(result)
    assert [v["approved"] for v in verdicts] == [False, True]
    assert result.success
    assert result.metadata["completion_gate"]["self_check"] == "passed"


async def test_read_only_question_still_completes_on_inspection(tmp_path):
    (tmp_path / "plus_comm.v").write_text("ok\n")
    result = await _run(tmp_path, [
        _call("c1", "bash", command="no-such-coqc-binary plus_comm.v"),
        _complete("t1", ["cat plus_comm.v"]),
    ], mode="readonly")
    assert result.success
    assert result.metadata["completion_gate"]["self_check"] == "no_evidence"
