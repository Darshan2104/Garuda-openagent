"""Tests for MCP config loading (JSON + YAML), normalization, and auto-discovery.

Config-parsing tests do not require a live MCP server: they parse to
``McpServerConfig`` lists and assert on the fields. A single end-to-end test
reuses the echo-server fixture pattern from ``tests/test_mcp_v2.py``.
"""

import json

import pytest

from garuda.mcp.config import load_mcp_config, resolve_mcp_config
from garuda.model.config import ConfigError


def _fields(configs):
    return [
        (c.name, c.transport, c.command, c.args, c.env, c.url) for c in configs
    ]


def test_json_mcpservers_dict_matches_yaml_list():
    """A Cursor-style JSON `mcpServers` dict normalizes to the same server list
    as the equivalent Garuda YAML `servers` list."""
    yaml_servers = load_mcp_config("tests/fixtures/mcp_echo.yaml")
    json_servers = load_mcp_config("tests/fixtures/mcp_echo.json")
    assert len(json_servers) == 1
    assert _fields(json_servers) == _fields(yaml_servers)


def test_mcp_servers_snake_case_alias(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps(
            {"mcp_servers": {"echo": {"command": "python3", "args": ["srv.py"]}}}
        ),
        encoding="utf-8",
    )
    servers = load_mcp_config(config)
    assert len(servers) == 1
    assert servers[0].name == "echo"
    assert servers[0].command == "python3"
    assert servers[0].args == ["srv.py"]
    # Default transport is applied for dict-form entries.
    assert servers[0].transport == "stdio"


def test_explicit_name_field_overrides_dict_key(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps(
            {"mcpServers": {"alias": {"name": "real", "command": "echo"}}}
        ),
        encoding="utf-8",
    )
    servers = load_mcp_config(config)
    assert servers[0].name == "real"


def test_env_interpolation_in_json(tmp_path, monkeypatch):
    monkeypatch.setenv("GARUDA_TEST_JSON_TOKEN", "sekret")
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "github": {
                        "command": "${GARUDA_TEST_JSON_TOKEN}",
                        "args": ["-y", "${GARUDA_TEST_JSON_TOKEN}"],
                        "env": {"TOKEN": "${GARUDA_TEST_JSON_TOKEN}"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    servers = load_mcp_config(config)
    assert servers[0].command == "sekret"
    assert servers[0].args == ["-y", "sekret"]
    assert servers[0].env["TOKEN"] == "sekret"


def test_nested_mcp_key(tmp_path):
    """Some editors nest the block under a top-level `mcp` key."""
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps({"mcp": {"mcpServers": {"echo": {"command": "python3"}}}}),
        encoding="utf-8",
    )
    servers = load_mcp_config(config)
    assert [s.name for s in servers] == ["echo"]
    assert servers[0].command == "python3"


# --- Auto-discovery -------------------------------------------------------


def _isolate_home(tmp_path, monkeypatch):
    """Point HOME at an empty dir and clear GARUDA_GLOBAL_SETTINGS so the global
    fallback never accidentally matches a real user file."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GARUDA_GLOBAL_SETTINGS", raising=False)
    return home


def test_discovery_precedence_order(tmp_path, monkeypatch):
    _isolate_home(tmp_path, monkeypatch)
    ws = tmp_path / "ws"
    (ws / ".garuda").mkdir(parents=True)
    (ws / ".cursor").mkdir(parents=True)
    garuda_json = ws / ".garuda" / "mcp.json"
    garuda_yaml = ws / ".garuda" / "mcp.yaml"
    cursor_json = ws / ".cursor" / "mcp.json"
    garuda_json.write_text("{}", encoding="utf-8")
    garuda_yaml.write_text("servers: []", encoding="utf-8")
    cursor_json.write_text("{}", encoding="utf-8")

    # 1. .garuda/mcp.json wins over everything.
    assert resolve_mcp_config(ws) == str(garuda_json)
    # 2. Then .garuda/mcp.yaml.
    garuda_json.unlink()
    assert resolve_mcp_config(ws) == str(garuda_yaml)
    # 3. Then .cursor/mcp.json.
    garuda_yaml.unlink()
    assert resolve_mcp_config(ws) == str(cursor_json)
    # 4. Nothing left -> None (MCP disabled).
    cursor_json.unlink()
    assert resolve_mcp_config(ws) is None


def test_discovery_global_fallback(tmp_path, monkeypatch):
    home = _isolate_home(tmp_path, monkeypatch)
    (home / ".garuda").mkdir(parents=True)
    global_json = home / ".garuda" / "mcp.json"
    global_json.write_text("{}", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert resolve_mcp_config(ws) == str(global_json)


def test_discovery_global_settings_env_dir(tmp_path, monkeypatch):
    """GARUDA_GLOBAL_SETTINGS points at a settings *file*; mcp.json lives beside
    it (mirrors hooks.global_settings_path)."""
    _isolate_home(tmp_path, monkeypatch)
    global_dir = tmp_path / "custom_global"
    global_dir.mkdir()
    (global_dir / "settings.yaml").write_text("", encoding="utf-8")
    global_json = global_dir / "mcp.json"
    global_json.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(global_dir / "settings.yaml"))
    ws = tmp_path / "ws"
    ws.mkdir()
    assert resolve_mcp_config(ws) == str(global_json)


def test_explicit_path_overrides_discovery(tmp_path, monkeypatch):
    _isolate_home(tmp_path, monkeypatch)
    ws = tmp_path / "ws"
    (ws / ".garuda").mkdir(parents=True)
    (ws / ".garuda" / "mcp.json").write_text("{}", encoding="utf-8")
    explicit = tmp_path / "custom.yaml"
    explicit.write_text("servers: []", encoding="utf-8")
    assert resolve_mcp_config(ws, str(explicit)) == str(explicit)


# --- Robustness: empty / None / malformed ---------------------------------


def test_empty_files_yield_no_servers(tmp_path):
    for name in ("mcp.yaml", "mcp.json"):
        config = tmp_path / name
        config.write_text("", encoding="utf-8")
        assert load_mcp_config(config) == []


def test_yaml_none_no_crash(tmp_path):
    # A YAML file that parses to None (only comments) must not crash (P1 fix).
    config = tmp_path / "mcp.yaml"
    config.write_text("# just a comment\n", encoding="utf-8")
    assert load_mcp_config(config) == []


def test_malformed_entry_missing_name_skipped(tmp_path, caplog):
    config = tmp_path / "mcp.yaml"
    config.write_text(
        "servers:\n"
        "  - command: echo\n"  # no name -> skipped
        "  - name: good\n"
        "    command: echo\n",
        encoding="utf-8",
    )
    with caplog.at_level("WARNING", logger="garuda.mcp.config"):
        servers = load_mcp_config(config)
    assert [s.name for s in servers] == ["good"]
    assert any("no name" in record.message for record in caplog.records)


@pytest.mark.parametrize("name,text", [
    # #673: one trailing comma used to drop the file, required server and all.
    ("mcp.json", '{"mcpServers": {"broken": {"command": "/nonexistent", "required": true},}}'),
    ("mcp.json", "{not valid json"),
    ("mcp.yaml", "servers:\n  - name: broken\n    required: true\n   command: [x\n"),
])
def test_unparseable_config_refuses_instead_of_loading_nothing(tmp_path, name, text):
    config = tmp_path / name
    config.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="Failed to parse MCP config") as refused:
        load_mcp_config(config)
    assert str(config) in str(refused.value)
    assert len(str(refused.value)) < 600


@pytest.mark.parametrize("data,detail", [
    ({"mcpServers": [{"name": "x", "command": "y", "required": True}]}, "'mcpServers' is a list"),
    ({"mcp_servers": "x"}, "'mcp_servers' is a str"),
    ({"servers": {"x": {"command": "y", "required": True}}}, "'servers' is a dict"),
    ({"mcp": [{"name": "x"}]}, "'mcp' is a list"),
    ([{"name": "x", "command": "y", "required": True}], "top level is a list"),
])
def test_malformed_container_refuses_instead_of_loading_nothing(tmp_path, data, detail):
    """A container of the wrong shape can hide required servers: refuse (#673)."""
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigError, match=detail):
        load_mcp_config(config)


def test_non_dict_server_entry_skipped(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps({"mcpServers": {"bad": "not-a-mapping", "ok": {"command": "x"}}}),
        encoding="utf-8",
    )
    servers = load_mcp_config(config)
    assert [s.name for s in servers] == ["ok"]


# --- End-to-end (reuses echo-server fixture pattern) -----------------------


async def test_from_config_json_starts_echo():
    """JSON `mcpServers` config loads the same live echo tool as the YAML form."""
    # Import the tools package first: garuda.tools <-> garuda.mcp.client have a
    # pre-existing import cycle that only bites when the client is imported first
    # (e.g. running this module in isolation).
    import garuda.tools  # noqa: F401
    from garuda.mcp.client import McpClientManager

    manager = await McpClientManager.from_config("tests/fixtures/mcp_echo.json")
    try:
        tools = manager.get_tools()
        assert any(tool.name == "mcp__echo__ping" for tool in tools)
    finally:
        await manager.close()


# --- #1103: config validation gaps -------------------------------------------


def test_missing_config_file_raises_config_error(tmp_path):
    missing = tmp_path / "missing.json"
    with pytest.raises(ConfigError, match="Cannot read MCP config") as refused:
        load_mcp_config(missing)
    assert str(missing) in str(refused.value)


def test_non_utf8_config_file_raises_config_error(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_bytes(b'{"mcpServers": {"a": {"command": "caf\xe9"}}}')
    with pytest.raises(ConfigError, match="Cannot read MCP config") as refused:
        load_mcp_config(config)
    assert str(config) in str(refused.value)


def test_list_command_is_split_into_command_and_args(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "a": {"command": ["npx", "-y", "foo"]},
        "b": {"command": ["npx", "-y", "foo"], "args": ["--port", "1"]},
    }}), encoding="utf-8")
    a, b = load_mcp_config(config)
    assert (a.command, a.args) == ("npx", ["-y", "foo"])
    assert (b.command, b.args) == ("npx", ["-y", "foo", "--port", "1"])


@pytest.mark.parametrize("command", [[], [1, 2], {"x": 1}, 5])
def test_invalid_command_shape_is_refused(tmp_path, command):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "bad": {"command": command}, "good": {"command": "echo"}}}), encoding="utf-8")
    assert [s.name for s in load_mcp_config(config)] == ["good"]
    config.write_text(json.dumps({"mcpServers": {
        "bad": {"command": command, "required": True}}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="command must be a string"):
        load_mcp_config(config)


def test_null_env_and_header_values_never_become_none_string(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "a": {"command": "x", "env": {"A": None, "B": "b", "PORT": 8080}},
        "r": {"url": "https://example.invalid/mcp", "headers": {"X": None, "Y": "y"}},
    }}), encoding="utf-8")
    a, r = load_mcp_config(config)
    assert a.env == {"B": "b", "PORT": "8080"}
    assert r.headers == {"Y": "y"}


def test_nested_env_value_is_refused(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "a": {"command": "x", "env": {"A": {"nested": 1}}, "required": True}}}),
        encoding="utf-8")
    with pytest.raises(ConfigError, match="env.A must be a string"):
        load_mcp_config(config)


def test_yaml_non_string_server_keys_never_become_names(tmp_path):
    config = tmp_path / "mcp.yaml"
    config.write_text(
        "mcpServers:\n"
        "  on:\n    command: x\n"
        "  123:\n    command: y\n"
        "  ok:\n    command: z\n"
        "servers:\n"
        "  - name: 7\n    command: w\n",
        encoding="utf-8",
    )
    servers = load_mcp_config(config)
    assert [s.name for s in servers] == ["ok"]
    assert all(isinstance(s.name, str) for s in servers)


def test_yaml_non_string_required_server_name_is_refused(tmp_path):
    config = tmp_path / "mcp.yaml"
    config.write_text("mcpServers:\n  on:\n    command: x\n    required: true\n",
                      encoding="utf-8")
    with pytest.raises(ConfigError, match="name must be a non-empty string"):
        load_mcp_config(config)


def test_token_shorthand_does_not_duplicate_lowercase_authorization(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        "a": {"url": "https://example.invalid/mcp", "token": "T1",
              "headers": {"authorization": "Bearer H1"}},
        "b": {"url": "https://example.invalid/mcp", "token": "T1"},
    }}), encoding="utf-8")
    a, b = load_mcp_config(config)
    auth = {k: v for k, v in a.headers.items() if k.lower() == "authorization"}
    assert auth == {"authorization": "Bearer H1"}
    assert b.headers == {"Authorization": "Bearer T1"}
