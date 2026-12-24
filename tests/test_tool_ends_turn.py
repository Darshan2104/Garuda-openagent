"""A tool result that ends the run (``ToolResult.ends_turn``, #1261), in the native loop."""

from garuda.core.events import EventStore, EventType
from garuda.core.loop import DefaultAgent
from garuda.core.permissions import PermissionEngine
from garuda.core.rigorous import RigorousAgent
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.plugins.hooks import HookRegistry
from garuda.tools import tools_for_names
from garuda.tools.protocol import ToolEffect
from garuda.types import AgentConfig, Role, ToolCall, ToolResult
from garuda.workspace.local import LocalEnvironment
from tests.test_code_cells import runner_for


class Decide:
    """Accepts ``good`` and ends the run; refuses anything else."""

    name = "decide"
    description = "Give the decision."
    parameters = {"type": "object", "properties": {"value": {"type": "string"}}}
    effect = ToolEffect.READ_ONLY

    def __init__(self, ends=True):
        self.ends, self.seen = ends, []

    async def execute(self, arguments, env, ctx):
        value = arguments.get("value")
        self.seen.append(value)
        # An error result never ends the run, whatever its flag says.
        return ToolResult(tool_call_id="", content=f"got {value}", is_error=value != "good",
                          ends_turn=self.ends)


def _reply(*calls, content=None):
    return ModelResponse(content=content, usage={"prompt_tokens": 5, "completion_tokens": 2},
                         tool_calls=[ToolCall(id=f"{name}-{i}-{id(calls)}", name=name,
                                              arguments=arguments)
                                     for i, (name, arguments) in enumerate(calls)])


GOOD, BAD = ("decide", {"value": "good"}), ("decide", {"value": "bad"})
DONE = ("task_complete", {"summary": "Finished the assigned part of the work."})


class Counting(ScriptModel):
    calls = 0

    async def complete(self, *args, **kwargs):
        self.calls += 1
        return await super().complete(*args, **kwargs)


async def _run(tmp_path, replies, *, tool=None, agent=None, hooks=None, **config):
    model, tool, events = Counting(list(replies)), tool or Decide(), EventStore()
    names = ["bash", "read_file", "write_file", "task_complete"]
    result = await (agent or DefaultAgent()).run(
        task="decide", model=model, env=LocalEnvironment(workspace_root=tmp_path),
        tools=[*tools_for_names(names), tool], events=events, hooks=hooks,
        config=AgentConfig(**{"max_turns": 6, "permission_mode": "yolo", **config}),
        permissions=PermissionEngine(mode="yolo"))
    return result, model, tool, events


def _of(events, kind):
    return [e["payload"] for e in events.get_all() if e["type"] == kind]


def _answers(result):
    """Each assistant message's call ids, with the ids answered right after it."""
    out, messages = [], result.messages
    for i, message in enumerate(messages):
        if message.role == Role.ASSISTANT and message.tool_calls:
            answered = []
            for later in messages[i + 1:]:
                if later.role != Role.TOOL:
                    break
                answered.append(later.tool_call_id)
            out.append(([c.id for c in message.tool_calls], answered))
    return out


async def test_an_accepted_result_ends_the_run_as_a_normal_finish(tmp_path):
    result, model, tool, events = await _run(tmp_path, [_reply(GOOD), _reply(DONE)])
    assert result.success and result.turns == 1 and model.calls == 1
    assert result.final_message == "got good" and result.metadata["ended_by_tool"] == "decide"
    end, = _of(events, EventType.SESSION_END)
    assert end == {"success": True, "turns": 1, "via": "decide"}
    metrics, = _of(events, EventType.TURN_METRICS)
    assert metrics["turn"] == 1
    assert result.metadata["usage"] == {"prompt_tokens": 5, "completion_tokens": 2}
    assert not _of(events, EventType.VERIFICATION)


async def test_a_result_without_the_flag_and_a_refused_one_keep_the_run_going(tmp_path):
    result, model, *_ = await _run(tmp_path, [_reply(GOOD), _reply(DONE)], tool=Decide(ends=False))
    assert result.success and model.calls == 2 and "ended_by_tool" not in result.metadata
    result, model, tool, _ = await _run(tmp_path, [_reply(BAD), _reply(GOOD), _reply(DONE)])
    assert result.success and model.calls == 2 and tool.seen == ["bad", "good"]


async def test_nothing_after_it_in_the_same_reply_runs_and_every_call_is_answered(tmp_path):
    (tmp_path / "a.txt").write_text("a\n")
    read = ("read_file", {"path": "a.txt"})
    late = ("write_file", {"path": "late.txt", "content": "x"})
    result, model, tool, _ = await _run(
        tmp_path, [_reply(read, read, BAD, GOOD, BAD, late, read, read, DONE)])
    assert result.success and model.calls == 1 and tool.seen == ["bad", "good"]
    assert not (tmp_path / "late.txt").exists()
    (asked, answered), = _answers(result)
    assert answered == asked and len(asked) == 9
    told = [m.content for m in result.messages if m.role == Role.TOOL]
    assert told[2:4] == ["got bad", "got good"]
    assert set(told[4:]) == {"Not executed: the run ended when decide was accepted."}


async def test_it_counts_on_the_last_turn_without_a_forced_submission(tmp_path):
    result, model, _, events = await _run(tmp_path, [_reply(GOOD), _reply(DONE)], max_turns=1)
    assert result.success and result.turns == 1 and model.calls == 1
    assert "reason" not in _of(events, EventType.SESSION_END)[0]


async def test_no_completion_check_runs_after_it(tmp_path):
    schema = {"type": "object", "required": ["x"], "properties": {"x": {"type": "string"}}}
    result, model, *_ = await _run(
        tmp_path, [_reply(GOOD), _reply(DONE)], enable_verifier=True, enable_llm_verifier=True,
        enable_acceptance_contract=True, output_schema=schema)
    assert result.success and model.calls == 1
    # The gate judged nothing, so the result claims neither a check nor a validated output.
    assert result.metadata["completion_gate"]["self_check"] is None
    assert result.output is None and result.metadata["output_contract"]["validated"] is False


async def test_an_earlier_rejected_completion_does_not_matter(tmp_path):
    made_up = ("task_complete", {"summary": "Done.", "verification_commands": ["test -f none"]})
    result, model, _, events = await _run(tmp_path, [_reply(made_up), _reply(GOOD), _reply(DONE)])
    assert result.success and result.turns == 2 and model.calls == 2
    assert [v["approved"] for v in _of(events, EventType.VERIFICATION)] == [False]
    assert all(asked == answered for asked, answered in _answers(result))


async def test_an_after_tool_hook_cannot_undo_it(tmp_path):
    hooks = HookRegistry()

    async def replace(call, result, context):
        return ToolResult(tool_call_id=call.id, content="hooked", is_error=True)

    hooks.register_after_tool(replace)
    result, model, *_ = await _run(tmp_path, [_reply(GOOD), _reply(DONE)], hooks=hooks)
    assert result.success and model.calls == 1


async def test_a_process_the_run_left_behind_is_swept(tmp_path):
    start = ("bash", {"command": "nohup sleep 312 >/dev/null 2>&1 &"})
    result, _, _, events = await _run(
        tmp_path, [_reply(start), _reply(GOOD)], enable_side_effect_sweep=True)
    assert result.success
    swept, = _of(events, EventType.SIDE_EFFECTS)
    assert swept == result.metadata["side_effects"] and "sleep 312" in str(swept)


async def test_the_rigorous_critic_does_not_judge_it(tmp_path):
    result, model, tool, events = await _run(
        tmp_path, [ModelResponse(content="1. Decide", tool_calls=[]), _reply(GOOD),
                   ModelResponse(content="REJECTED: no", tool_calls=[])],
        agent=RigorousAgent(profile_name="build"), mode="rigorous")
    assert result.success and model.calls == 2 and tool.seen == ["good"]
    end, = _of(events, EventType.SESSION_END)
    assert end["success"] is True and end["via"] == "decide"


async def test_a_call_inside_a_code_cell_counts_and_stops_the_cells_later_calls(tmp_path):
    runner = runner_for(LocalEnvironment(tmp_path), tmp_path)
    tool = Decide()
    runner.tool_map["decide"] = tool
    first = await runner._run_cell_tool("decide", {"value": "good"}, 1, 1, "cell")
    second = await runner._run_cell_tool("decide", {"value": "bad"}, 2, 1, "cell")
    assert first == {"content": "got good", "is_error": False}
    assert runner.ended_by == "decide" and tool.seen == ["good"]
    assert second["is_error"] and "Not executed" in second["content"]
    receipts = [r["payload"]["nested_index"] for r in runner.events.get_all()
                if r["type"] == "tool_result"]
    assert receipts == [1, 2] and runner.context.get_messages() == []
