"""The context window comes from the model, and the budget scales with it.

Covers the window resolution (known model, unknown model, explicit override),
the summarize-threshold alias and its scaling, the tool schemas a posture
cannot use, and where Anthropic cache breakpoints land.
"""

from pathlib import Path

import litellm
import pytest

from garuda.agents.loader import load_profile
from garuda.context import window as window_mod
from garuda.context.manager import ContextManager
from garuda.context.window import (
    DEFAULT_CONTEXT_TOKENS,
    MAX_DERIVED_WINDOW,
    SOURCE_CONFIG,
    SOURCE_DEFAULT,
    SOURCE_MODEL,
    resolve_context_window,
    summarize_free_threshold,
)
from garuda.core.run_state import prepare_run, reserved_output_tokens
from garuda.model.config import ConfigError
from garuda.model.litellm_model import LitellmModel
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.types import AgentConfig
from garuda.workspace.local import LocalEnvironment


@pytest.fixture
def model_table(monkeypatch):
    """A fake litellm model table: name -> max_input_tokens."""
    table: dict[str, int] = {}

    def get_model_info(name, *args, **kwargs):
        if name not in table:
            raise Exception(f"unknown model {name}")
        return {"max_input_tokens": table[name], "max_output_tokens": 8192}

    monkeypatch.setattr(litellm, "get_model_info", get_model_info)
    return table


# --- window resolution ---------------------------------------------------------


def test_a_known_model_supplies_its_window(model_table):
    model_table["anthropic/claude-x"] = 200_000
    window = resolve_context_window(None, "anthropic/claude-x")
    assert (window.tokens, window.source) == (200_000, SOURCE_MODEL)


def test_an_unknown_model_falls_back_to_128k(model_table):
    window = resolve_context_window(None, "openai/local-qwen")
    assert (window.tokens, window.source) == (DEFAULT_CONTEXT_TOKENS, SOURCE_DEFAULT)


def test_an_explicit_window_wins_and_is_not_clamped(model_table):
    model_table["anthropic/claude-x"] = 200_000
    window = resolve_context_window(500_000, "anthropic/claude-x")
    assert (window.tokens, window.source) == (500_000, SOURCE_CONFIG)


def test_a_derived_window_is_clamped(model_table):
    model_table["gemini/huge"] = 1_048_576
    model_table["tiny"] = 2_048
    assert resolve_context_window(None, "gemini/huge").tokens == MAX_DERIVED_WINDOW
    assert resolve_context_window(None, "tiny").tokens == window_mod.MIN_DERIVED_WINDOW


def test_an_openrouter_id_is_looked_up_without_its_prefix(model_table):
    model_table["deepseek/deepseek-chat"] = 131_072
    assert resolve_context_window(None, "openrouter/deepseek/deepseek-chat").tokens == 131_072


def test_the_context_manager_reports_the_window_and_its_source(model_table):
    model_table["anthropic/claude-x"] = 200_000
    manager = ContextManager(ScriptModel([], model_name="anthropic/claude-x"),
                             max_context_tokens=None, proactive_threshold=None,
                             reserved_output_tokens=16_000, safety_margin_tokens=2_000)
    snapshot = manager.budget_snapshot()
    assert snapshot["max_context_tokens"] == 200_000
    assert snapshot["context_window_source"] == SOURCE_MODEL
    assert snapshot["capacity_tokens"] == 182_000
    assert manager.fork(mode="none").context_window_source == SOURCE_MODEL


def test_a_small_derived_window_keeps_half_for_the_prompt(model_table):
    model_table["local/32k"] = 32_768
    manager = ContextManager(ScriptModel([], model_name="local/32k"), max_context_tokens=None,
                             reserved_output_tokens=16_000, safety_margin_tokens=2_000)
    assert manager.capacity() == 32_768 // 2
    # An explicit window is the user's arithmetic: the reserve is left alone.
    explicit = ContextManager(ScriptModel([], model_name="local/32k"), max_context_tokens=32_768,
                              reserved_output_tokens=16_000, safety_margin_tokens=2_000)
    assert explicit.capacity() == 32_768 - 18_000


async def test_a_run_budgets_against_the_model_window(model_table, tmp_path: Path):
    model_table["anthropic/claude-x"] = 200_000
    state = await _prepare(tmp_path, AgentConfig(), ScriptModel([], model_name="anthropic/claude-x"))
    assert state.context.context_window == 200_000
    assert state.context.context_window_source == SOURCE_MODEL
    state.note_context_budget(1)
    budget = [e for e in state.events.get_all() if e["type"] == "budget"][-1]["payload"]
    assert budget["context_window_source"] == SOURCE_MODEL
    assert budget["max_context_tokens"] == 200_000


# --- summarize threshold: alias and scaling -----------------------------------


@pytest.fixture
def project(tmp_path):
    agents = tmp_path / "ws" / ".agent" / "agents"
    agents.mkdir(parents=True)
    return agents


def _agent(project, text, name="a"):
    (project / f"{name}.yaml").write_text("version: 1\n" + text)
    return load_profile(name, extra_dir=project)


@pytest.mark.parametrize("key", ["summarize_when_free_below_tokens", "summarize_after_tokens"])
def test_both_spellings_set_the_free_token_threshold(project, key):
    config = _agent(project, f"context: {{{key}: 5000}}\n").to_agent_config()
    assert config.proactive_summarize_threshold == 5000


def test_setting_both_spellings_in_one_file_is_refused(project):
    with pytest.raises(ConfigError, match="summarize"):
        _agent(project, "context: {summarize_after_tokens: 5000, "
                        "summarize_when_free_below_tokens: 6000}\n")


def test_a_child_file_replaces_the_parents_spelling(project):
    (project / "base.yaml").write_text("version: 1\ncontext: {summarize_after_tokens: 5000}\n")
    config = _agent(project, "extends: base\ncontext: {summarize_when_free_below_tokens: 7000}\n"
                    ).to_agent_config()
    assert config.proactive_summarize_threshold == 7000


def test_the_new_spelling_is_checked_against_the_window(project):
    with pytest.raises(ConfigError, match="context.summarize_when_free_below_tokens"):
        _agent(project, "context: {max_tokens: 64000, summarize_when_free_below_tokens: 64000}\n")


def test_an_unset_profile_window_and_threshold_stay_unset(project):
    config = _agent(project, "description: x\n").to_agent_config()
    assert config.max_context_tokens is None
    assert config.proactive_summarize_threshold is None


@pytest.mark.parametrize("window, expected", [
    # (window, (capacity, free threshold)) with the default 16k reserve, 2k margin.
    (32_768, (16_384, 2_000)),
    (128_000, (110_000, 7_700)),
    (200_000, (182_000, 12_740)),
])
def test_the_default_thresholds_scale_with_the_window(model_table, window, expected):
    model_table["m"] = window
    manager = ContextManager(ScriptModel([], model_name="m"), max_context_tokens=None,
                             proactive_threshold=None, reserved_output_tokens=16_000,
                             safety_margin_tokens=2_000)
    capacity, free = expected
    assert manager.capacity() == capacity
    assert manager.summarize_threshold() == free
    # Summarizing stays a late guard: past 85% of capacity in every case, and
    # after the 75% prune.
    assert (capacity - free) / capacity > 0.85


def test_an_explicit_threshold_is_used_as_is():
    assert summarize_free_threshold(8_000, 182_000) == 8_000
    assert summarize_free_threshold(0, 182_000) == 0


def test_a_tiny_capacity_never_summarizes_before_pruning():
    # 25% ceiling: the 2k floor must not put summarize ahead of the 75% prune.
    assert summarize_free_threshold(None, 4_000) == 1_000


# --- tool schemas the posture cannot use ----------------------------------------


async def _prepare(tmp_path, config, model=None, buffer=None):
    return await prepare_run(
        task="t", profile_name="build", model=model or ScriptModel([]),
        env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(), config=config,
        events=None, permissions=None, hooks=None, subagent_runner=None, agents_dir=None,
        context=None, checkpoint=None, buffer=buffer, emit_session_events=False,
    )


def _schema_names(state) -> set[str]:
    return {schema["function"]["name"] for schema in state.tools_schema}


async def test_contract_is_offered_only_with_the_acceptance_contract(tmp_path: Path):
    off = await _prepare(tmp_path, AgentConfig(enable_acceptance_contract=False))
    on = await _prepare(tmp_path, AgentConfig(enable_acceptance_contract=True))
    assert "contract" not in _schema_names(off) and "contract" not in off.tool_map
    assert "contract" in _schema_names(on) and "contract" in on.tool_map


async def test_buffer_readers_need_a_buffer(tmp_path: Path):
    readers = {"buffer_grep", "buffer_slice", "buffer_list", "buffer_query"}
    without = await _prepare(tmp_path, AgentConfig(buffer_tool_output=False))
    with_buffer = await _prepare(tmp_path, AgentConfig())
    assert not readers & _schema_names(without)
    assert readers <= _schema_names(with_buffer)


async def test_subagents_still_delegate_from_the_full_toolset(tmp_path: Path):
    state = await _prepare(tmp_path, AgentConfig(enable_acceptance_contract=False))
    runner = state.runner.ctx.subagent_runner
    assert runner is not None
    assert "contract" in {tool.name for tool in runner.parent_tools}


# --- cache breakpoints -----------------------------------------------------------


def _marks(payload) -> int:
    content = payload.get("content")
    if not isinstance(content, list):
        return 0
    return sum(1 for block in content if block.get("cache_control"))


def test_the_previous_request_tail_is_a_breakpoint():
    model = LitellmModel("anthropic/claude-sonnet-4-20250514")
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}]},
        {"role": "tool", "content": "r1", "tool_call_id": "a"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "b"}, {"id": "c"}]},
        {"role": "tool", "content": "r2", "tool_call_id": "b"},
        {"role": "tool", "content": "r3", "tool_call_id": "c"},
        {"role": "user", "content": "nudge"},
    ]
    marked = model._apply_cache_control([dict(m) for m in messages])
    assert [_marks(m) for m in marked] == [1, 0, 0, 1, 0, 0, 0, 1]


def test_the_last_tool_schema_is_a_breakpoint_on_a_copy():
    model = LitellmModel("anthropic/claude-sonnet-4-20250514")
    tools = [{"type": "function", "function": {"name": n}} for n in ("a", "b")]
    kwargs = model._build_kwargs([], tools=tools)
    assert kwargs["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in kwargs["tools"][0]
    assert all("cache_control" not in t for t in tools)  # the run's list is untouched


@pytest.mark.parametrize("name", ["openai/gpt-4o-mini", "openrouter/anthropic/claude-sonnet-4"])
def test_no_tool_breakpoint_where_it_is_not_supported(name):
    tools = [{"type": "function", "function": {"name": "a"}}]
    kwargs = LitellmModel(name)._build_kwargs([], tools=tools)
    assert kwargs["tools"] is tools


def test_never_more_than_four_breakpoints():
    from garuda.types import Message, Role, ToolCall

    model = LitellmModel("anthropic/claude-sonnet-4-20250514")
    history = [Message(role=Role.SYSTEM, content="sys"), Message(role=Role.USER, content="task")]
    for i in range(5):
        history.append(Message(role=Role.ASSISTANT, content="",
                               tool_calls=[ToolCall(id=f"c{i}", name="ls", arguments={})]))
        history.append(Message(role=Role.TOOL, content=f"out {i}", name="ls", tool_call_id=f"c{i}"))
    tools = [{"type": "function", "function": {"name": "ls"}}]
    kwargs = model._build_kwargs(history, tools=tools)
    total = sum(_marks(m) for m in kwargs["messages"]) + sum(
        1 for t in kwargs["tools"] if t.get("cache_control"))
    assert total == 4


def test_reserve_helper_unchanged():
    assert reserved_output_tokens(AgentConfig()) == 16_000
