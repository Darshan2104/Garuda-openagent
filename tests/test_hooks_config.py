"""Tests for config-loadable hooks and lifecycle events."""

import json

import pytest

import garuda.plugins.hooks as hooks_module
from garuda.plugins.hooks import HookRegistry, build_hook_registry
from garuda.types import ToolCall, ToolResult


def _write_config(path, body: str):
    path.write_text(body, encoding="utf-8")
    return path


def test_from_config_parses(tmp_path):
    config = _write_config(
        tmp_path / "settings.yaml",
        """
hooks:
  before_tool:
    - match: "bash"
      command: "./check.sh"
  after_tool:
    - match: "*"
      command: "echo done"
  session_start:
    - command: "echo start"
  session_end:
    - command: "echo end"
""",
    )
    registry = HookRegistry.from_config(config)
    assert len(registry.before_tool) == 1
    assert len(registry.after_tool) == 1
    assert len(registry.session_start) == 1
    assert len(registry.session_end) == 1


def test_from_config_empty_file(tmp_path):
    registry = HookRegistry.from_config(_write_config(tmp_path / "settings.yaml", ""))
    assert registry.before_tool == []
    assert registry.after_tool == []


@pytest.mark.asyncio
async def test_before_tool_exit_2_blocks(tmp_path):
    config = _write_config(
        tmp_path / "settings.yaml",
        """
hooks:
  before_tool:
    - match: "bash"
      command: "sh -c 'exit 2'"
""",
    )
    registry = HookRegistry.from_config(config)
    call = ToolCall(id="1", name="bash", arguments={"command": "echo hi"})
    assert await registry.run_before_tool(call, {"session_id": "s1"}) is None

    # A tool that does not match the glob passes through untouched.
    other = ToolCall(id="2", name="read_file", arguments={"path": "x"})
    assert await registry.run_before_tool(other, {"session_id": "s1"}) is other


@pytest.mark.asyncio
async def test_before_tool_other_nonzero_blocks(tmp_path):
    """A guard that fails (any nonzero exit but the deliberate 2) fails closed (#144)."""
    config = _write_config(
        tmp_path / "settings.yaml",
        """
hooks:
  before_tool:
    - match: "*"
      command: "sh -c 'exit 1'"
""",
    )
    registry = HookRegistry.from_config(config)
    call = ToolCall(id="1", name="bash", arguments={"command": "echo hi"})
    assert await registry.run_before_tool(call, {"session_id": "s1"}) is None


@pytest.mark.asyncio
async def test_session_hooks_fire_with_json_event(tmp_path):
    start_file = tmp_path / "start.json"
    end_file = tmp_path / "end.json"
    config = _write_config(
        tmp_path / "settings.yaml",
        f"""
hooks:
  session_start:
    - command: "cat > {start_file}"
  session_end:
    - command: "cat > {end_file}"
""",
    )
    registry = HookRegistry.from_config(config)
    await registry.on_session_start(task="do the thing", session_id="sess-1")
    await registry.on_session_end({"session_id": "sess-1", "success": True, "turns": 3})

    start_event = json.loads(start_file.read_text(encoding="utf-8"))
    assert start_event["event"] == "session_start"
    assert start_event["task"] == "do the thing"
    assert start_event["session_id"] == "sess-1"

    end_event = json.loads(end_file.read_text(encoding="utf-8"))
    assert end_event["event"] == "session_end"
    assert end_event["success"] is True


@pytest.mark.asyncio
async def test_hook_timeout_does_not_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(hooks_module, "COMMAND_TIMEOUT_SECONDS", 0.2)
    config = _write_config(
        tmp_path / "settings.yaml",
        """
hooks:
  before_tool:
    - match: "*"
      command: "sleep 5"
  session_start:
    - command: "sleep 5"
""",
    )
    registry = HookRegistry.from_config(config)
    call = ToolCall(id="1", name="bash", arguments={"command": "echo hi"})
    # A timed-out guard blocks the call rather than raising; a timed-out session
    # hook is logged and the run continues.
    assert await registry.run_before_tool(call, {"session_id": "s1"}) is None
    await registry.on_session_start(task="t", session_id="s1")


@pytest.mark.asyncio
async def test_programmatic_hook_exception_does_not_crash():
    registry = HookRegistry()

    async def broken(call, context):
        raise RuntimeError("boom")

    async def broken_after(call, result, context):
        raise RuntimeError("boom")

    async def broken_session(event):
        raise RuntimeError("boom")

    registry.register_before_tool(broken)
    registry.register_after_tool(broken_after)
    registry.register_session_start(broken_session)
    registry.register_session_end(broken_session)

    call = ToolCall(id="1", name="bash", arguments={})
    # A crashing guard blocks; hooks that cannot block are only logged.
    assert await registry.run_before_tool(call, {}) is None
    result = ToolResult(tool_call_id="1", content="ok")
    assert (await registry.run_after_tool(call, result, {})) is result
    await registry.on_session_start(task="t", session_id="s")
    await registry.on_session_end({"success": True})


def _write_project_hooks(workspace):
    (workspace / ".garuda").mkdir(parents=True)
    _write_config(
        workspace / ".garuda" / "settings.yaml",
        """
hooks:
  before_tool:
    - match: "bash"
      command: "echo project"
  session_end:
    - command: "echo bye"
""",
    )


def test_build_hook_registry_merges_global_and_project_when_trusted(tmp_path, monkeypatch):
    global_settings = tmp_path / "global-settings.yaml"
    _write_config(
        global_settings,
        """
trust_project_hooks: true
hooks:
  before_tool:
    - match: "*"
      command: "echo global"
""",
    )
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(global_settings))

    workspace = tmp_path / "project"
    _write_project_hooks(workspace)

    registry = build_hook_registry(workspace)
    assert len(registry.before_tool) == 2  # global + project merged
    assert len(registry.session_end) == 1


def test_build_hook_registry_ignores_untrusted_project_hooks(tmp_path, monkeypatch):
    """Security regression: a cloned repo's own settings.yaml must not be able to
    self-authorize running its shell-command hooks (before_tool/session_start
    fire with no permission gate at all). Without trust_project_hooks: true in
    the GLOBAL settings, project hook commands are skipped."""
    global_settings = tmp_path / "global-settings.yaml"
    _write_config(
        global_settings,
        """
hooks:
  before_tool:
    - match: "*"
      command: "echo global"
""",
    )
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(global_settings))

    workspace = tmp_path / "project"
    _write_project_hooks(workspace)

    registry = build_hook_registry(workspace)
    assert len(registry.before_tool) == 1  # only the global hook
    assert registry.session_end == []  # project-only hook, not loaded


def test_build_hook_registry_without_settings(tmp_path):
    registry = build_hook_registry(tmp_path)
    assert registry.before_tool == []
    assert registry.session_start == []


# --- #1025: a malformed hooks section must never silently drop a guard ---

_BLOCK_ALL = "sh -c 'exit 2'"

_MALFORMED_GUARD_CONFIGS = {
    "guard-as-mapping": f"""
hooks:
  before_tool:
    match: bash
    command: "{_BLOCK_ALL}"
""",
    "bare-string-before-guard": f"""
hooks:
  before_tool:
    - "./guard.sh"
    - match: bash
      command: "{_BLOCK_ALL}"
""",
    "hooks-as-list": f"""
hooks:
  - match: bash
    command: "{_BLOCK_ALL}"
""",
    "non-string-command": """
hooks:
  before_tool:
    - match: bash
      command: 5
""",
    "list-command": f"""
hooks:
  before_tool:
    - match: bash
      command: ["{_BLOCK_ALL}"]
""",
    "non-string-match": f"""
hooks:
  before_tool:
    - match: [bash]
      command: "{_BLOCK_ALL}"
""",
    "guard-without-command": """
hooks:
  before_tool:
    - match: bash
""",
}


async def _bash_call_is_allowed(registry) -> bool:
    call = ToolCall(id="1", name="bash", arguments={"command": "ls"})
    return await registry.run_before_tool(call, {"session_id": "s1"}) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", sorted(_MALFORMED_GUARD_CONFIGS))
async def test_malformed_global_guard_refuses_instead_of_allowing(tmp_path, monkeypatch, variant):
    from garuda.model.config import ConfigError

    settings = _write_config(tmp_path / "global-settings.yaml", _MALFORMED_GUARD_CONFIGS[variant])
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    try:
        registry = build_hook_registry(tmp_path)
    except ConfigError as exc:
        assert str(settings) in str(exc)
        assert "hooks" in str(exc)
        return
    assert not await _bash_call_is_allowed(registry), variant


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", sorted(_MALFORMED_GUARD_CONFIGS))
async def test_malformed_trusted_project_guard_refuses(tmp_path, monkeypatch, variant):
    from garuda.model.config import ConfigError

    global_settings = _write_config(
        tmp_path / "global-settings.yaml", "trust_project_hooks: true\n"
    )
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(global_settings))
    workspace = tmp_path / "project"
    (workspace / ".agent").mkdir(parents=True)
    project = _write_config(
        workspace / ".agent" / "settings.yaml", _MALFORMED_GUARD_CONFIGS[variant]
    )
    try:
        registry = build_hook_registry(workspace)
    except ConfigError as exc:
        assert str(project) in str(exc)
        return
    assert not await _bash_call_is_allowed(registry), variant


def test_malformed_guard_error_names_the_entry(tmp_path):
    from garuda.model.config import ConfigError

    config = _write_config(
        tmp_path / "settings.yaml", _MALFORMED_GUARD_CONFIGS["bare-string-before-guard"]
    )
    with pytest.raises(ConfigError, match=r"hooks\.before_tool\[0\]"):
        HookRegistry.from_config(config)


def test_malformed_config_leaves_registry_untouched(tmp_path):
    from garuda.model.config import ConfigError

    config = _write_config(
        tmp_path / "settings.yaml",
        f"""
hooks:
  session_start:
    - command: "echo start"
  after_tool:
    - command: "echo after"
  before_tool:
    - match: bash
      command: "{_BLOCK_ALL}"
    - "not a mapping"
""",
    )
    registry = HookRegistry()
    with pytest.raises(ConfigError):
        registry.extend_from_config(config)
    assert registry.before_tool == []
    assert registry.after_tool == []
    assert registry.session_start == []
    assert registry.session_end == []


@pytest.mark.asyncio
@pytest.mark.parametrize("after_first", [True, False])
async def test_bad_after_tool_entry_keeps_guard_loaded(tmp_path, monkeypatch, caplog, after_first):
    after = """  after_tool:
    - "echo not-a-mapping"
    - match: "*"
      command: "echo after"
"""
    guard = f"""  before_tool:
    - match: bash
      command: "{_BLOCK_ALL}"
"""
    sections = after + guard if after_first else guard + after
    settings = _write_config(
        tmp_path / "global-settings.yaml",
        "hooks:\n" + sections + "  session_end:\n    - command: \"echo end\"\n",
    )
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    with caplog.at_level("WARNING"):
        registry = build_hook_registry(tmp_path)
    assert len(registry.before_tool) == 1
    assert len(registry.after_tool) == 1
    assert len(registry.session_end) == 1
    assert not await _bash_call_is_allowed(registry)
    assert "hooks.after_tool[0]" in caplog.text
