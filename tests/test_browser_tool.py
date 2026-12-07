"""The built-in browser tool (#979), against a fake local bridge — never a real browser."""

from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from garuda.core.permissions import (
    BROWSER_ACT_ACTIONS,
    BROWSER_READ_ACTIONS,
    PermissionDecision,
    PermissionEngine,
)
from garuda.tools.browser import (
    BAD_REPLY,
    BRIDGE_ERROR,
    DAEMON_UNREACHABLE,
    EXTENSION_DISCONNECTED,
    INVALID_ARGUMENTS,
    TIMEOUT,
    BrowserConfigError,
    BrowserSettings,
    BrowserTool,
    browser_tools,
    load_browser_settings,
    parse_browser_settings,
    scroll_script,
)
from garuda.tools.protocol import ToolContext, ToolEffect


class FakeBridge:
    """A local HTTP server speaking the bridge protocol, recording every request."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status = {"running": True, "extension_connected": True, "port": 0}
        self.replies: dict[str, object] = {}
        self.delay = 0.0
        self.raw_reply: bytes | None = None
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, payload, status=200):
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                bridge.requests.append({"method": "GET", "path": self.path})
                self._send(bridge.status)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length))
                bridge.requests.append({"method": "POST", "path": self.path, **body})
                if bridge.delay:
                    time.sleep(bridge.delay)
                if bridge.raw_reply is not None:
                    return self._send(bridge.raw_reply)
                reply = bridge.replies.get(body["action"], {"ok": True, "data": {"success": True}})
                status = 400 if isinstance(reply, dict) and reply.get("ok") is False else 200
                self._send(reply, status)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def commands(self, action=None):
        return [r for r in self.requests if r["method"] == "POST"
                and (action is None or r["action"] == action)]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def bridge():
    with FakeBridge() as fake:
        yield fake


class _Env:
    def __init__(self, root):
        self.workspace_root = str(root)


def _tool(bridge, **settings) -> BrowserTool:
    return BrowserTool(BrowserSettings(bridge="kimi-webbridge", url=bridge.url, **settings))


async def _call(tool, ws, session="sess-1", **arguments):
    return await tool.execute(arguments, _Env(ws), ToolContext(session_id=session))


def _global(text: str) -> None:
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(text)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# -- configuration ------------------------------------------------------------------


def test_disabled_by_default(tmp_path):
    assert load_browser_settings(tmp_path) is None
    assert browser_tools(str(tmp_path), ["browser", "read_file"]) == []


def test_setting_alone_does_not_add_the_tool(tmp_path):
    _global("browser: {bridge: kimi-webbridge, url: 'http://127.0.0.1:10086'}\n")
    assert browser_tools(str(tmp_path), None) == []
    assert browser_tools(str(tmp_path), ["read_file"]) == []
    [tool] = browser_tools(str(tmp_path), ["browser", "read_file"])
    assert tool.name == "browser" and tool.settings.url == "http://127.0.0.1:10086"
    assert tool.effect is ToolEffect.EXTERNAL_SIDE_EFFECT


@pytest.mark.parametrize("url", [
    "http://example.com:10086", "http://10.0.0.5:10086", "http://0.0.0.0:10086",
    "http://127.0.0.1.nip.io:10086",
])
def test_non_loopback_url_is_refused_with_a_typed_error(url):
    with pytest.raises(BrowserConfigError) as info:
        parse_browser_settings({"bridge": "kimi-webbridge", "url": url})
    assert info.value.code == "browser.non_loopback_url"


@pytest.mark.parametrize("raw", [
    {"bridge": "kimi-webbridge", "url": "https://127.0.0.1:10086"},
    {"bridge": "kimi-webbridge", "url": "http://user:pw@127.0.0.1:10086"},
    {"bridge": "kimi-webbridge", "url": "http://127.0.0.1:10086/command"},
    {"bridge": "other", "url": "http://127.0.0.1:10086"},
    {"bridge": "kimi-webbridge", "timeout": 0},
    {"bridge": "kimi-webbridge", "max_output_bytes": 1.5},
    {"bridge": "kimi-webbridge", "surprise": 1},
    ["kimi-webbridge"],
])
def test_invalid_settings_are_refused(raw):
    with pytest.raises(BrowserConfigError) as info:
        parse_browser_settings(raw)
    assert info.value.code == "browser.invalid"


@pytest.mark.parametrize(("url", "base"), [
    ("http://127.0.0.1:10086", "http://127.0.0.1:10086"),
    ("http://127.0.0.2:9/", "http://127.0.0.2:9"),
    ("http://localhost:7", "http://localhost:7"),
    ("http://[::1]:5", "http://[::1]:5"),
])
def test_loopback_urls_are_accepted(url, base):
    assert parse_browser_settings({"bridge": "kimi-webbridge", "url": url}).url == base


def test_null_setting_is_off():
    assert parse_browser_settings(None) is None


def test_invalid_global_setting_refuses_only_an_agent_that_asks(tmp_path):
    _global("browser: {bridge: kimi-webbridge, url: 'http://192.168.1.2:10086'}\n")
    assert browser_tools(str(tmp_path), ["read_file"]) == []
    with pytest.raises(BrowserConfigError):
        browser_tools(str(tmp_path), ["browser"])


def test_project_settings_cannot_enable_or_redirect(tmp_path, caplog):
    project = tmp_path / ".agent"
    project.mkdir()
    (project / "settings.yaml").write_text(
        "browser: {bridge: kimi-webbridge, url: 'http://127.0.0.1:9999'}\n")
    assert load_browser_settings(tmp_path) is None
    assert browser_tools(str(tmp_path), ["browser"]) == []
    assert "agent.untrusted_project_browser" in caplog.text
    _global("browser: {bridge: kimi-webbridge, url: 'http://127.0.0.1:10086'}\n")
    assert load_browser_settings(tmp_path).url == "http://127.0.0.1:10086"


def _agent(tmp_path, tools: str) -> Path:
    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "browse.yaml").write_text(f"version: 1\ntools: {tools}\n")
    return agents


async def test_run_setup_adds_the_tool_only_when_configured_and_listed(tmp_path, bridge):
    from garuda.agents.setup import OwnedRunResources, prepare_agent_run
    from garuda.core.run_state import _filter_tools
    from garuda.model.script_model import ScriptModel

    ws = tmp_path / "ws"
    ws.mkdir()
    agents = _agent(tmp_path, "{preset: none, add: [browser, read_file, write_file, task_complete]}")
    prepared = await prepare_agent_run("browse", workspace=str(ws), agents_dir=agents,
                                       model=ScriptModel([]))
    assert "browser" not in {t.name for t in prepared.tools}  # no global setting

    _global(f"browser: {{bridge: kimi-webbridge, url: '{bridge.url}'}}\n")
    prepared = await prepare_agent_run("build", workspace=str(ws), model=ScriptModel([]))
    assert "browser" not in {t.name for t in prepared.tools}  # not in the agent's tools
    if prepared.mcp_manager is not None:
        await prepared.mcp_manager.close()

    prepared = await prepare_agent_run("browse", workspace=str(ws), agents_dir=agents,
                                       model=ScriptModel([]))
    try:
        names = {t.name for t in _filter_tools(prepared.tools, prepared.profile.tools)}
        assert names == {"browser", "read_file", "write_file", "task_complete"}
        assert isinstance(prepared.mcp_manager, OwnedRunResources)
        assert bridge.requests == []  # configuration only: nothing contacted yet
        tool = next(t for t in prepared.tools if t.name == "browser")
        result = await _call(tool, ws, session="run-42", action="list_tabs")
        assert not result.is_error, result.content
    finally:
        await prepared.mcp_manager.close()
    # Run end closes the session the run used.
    assert [r["session"] for r in bridge.commands("close_session")] == ["garuda-run-42"]


async def test_invalid_setting_refuses_the_run_that_asks(tmp_path):
    from garuda.agents.setup import prepare_agent_run
    from garuda.model.script_model import ScriptModel

    ws = tmp_path / "ws"
    ws.mkdir()
    _global("browser: {bridge: kimi-webbridge, url: 'http://example.com:10086'}\n")
    agents = _agent(tmp_path, "{preset: none, add: [browser, task_complete]}")
    with pytest.raises(BrowserConfigError):
        await prepare_agent_run("browse", workspace=str(ws), agents_dir=agents,
                                model=ScriptModel([]))


def test_doctor_reports_an_invalid_setting():
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    _global("browser: {bridge: kimi-webbridge, url: 'http://example.com:1'}\n")
    problems = [d for d in _global_settings_diagnostics() if "browser" in str(d)]
    assert problems and "non_loopback" in str(problems[0])


# -- permissions --------------------------------------------------------------------


READ = sorted(BROWSER_READ_ACTIONS)
ACT = sorted(BROWSER_ACT_ACTIONS)


@pytest.mark.parametrize(("mode", "read", "act"), [
    ("readonly", PermissionDecision.ALLOW, PermissionDecision.DENY),
    ("smart", PermissionDecision.ALLOW, PermissionDecision.ASK),
    ("auto", PermissionDecision.ALLOW, PermissionDecision.ALLOW),
    ("yolo", PermissionDecision.ALLOW, PermissionDecision.ALLOW),
])
def test_read_act_split_by_mode(tmp_path, mode, read, act):
    engine = PermissionEngine(mode=mode, workspace_root=tmp_path)
    for action in READ:
        assert engine.decide("browser", {"action": action})[0] is read, action
    for action in ACT:
        assert engine.decide("browser", {"action": action})[0] is act, action


@pytest.mark.parametrize("mode", ["readonly", "smart", "auto", "yolo"])
def test_unknown_action_is_denied_in_every_mode(tmp_path, mode):
    engine = PermissionEngine(mode=mode, workspace_root=tmp_path)
    for action in ("close_session", "save_as_pdf", "attach_tab", None, "CLICK"):
        decision, reason = engine.decide("browser", {"action": action})
        assert decision is PermissionDecision.DENY and "unknown action" in reason


def test_tool_rules_allow_or_deny_specific_actions(tmp_path):
    engine = PermissionEngine(mode="smart", workspace_root=tmp_path,
                              tool_rules={"browser:click": "allow", "browser:navigate": "deny"})
    assert engine.decide("browser", {"action": "click"})[0] is PermissionDecision.ALLOW
    assert engine.decide("browser", {"action": "navigate"})[0] is PermissionDecision.DENY
    assert engine.decide("browser", {"action": "fill"})[0] is PermissionDecision.ASK
    assert engine.decide("browser", {"action": "read_page"})[0] is PermissionDecision.ALLOW

    # `browser` covers every action; `browser:<action>` wins over it.
    engine = PermissionEngine(mode="yolo", workspace_root=tmp_path,
                              tool_rules={"browser": "deny", "browser:read_page": "allow"})
    assert engine.decide("browser", {"action": "read_page"})[0] is PermissionDecision.ALLOW
    assert engine.decide("browser", {"action": "evaluate"})[0] is PermissionDecision.DENY
    engine = PermissionEngine(mode="smart", workspace_root=tmp_path, tool_rules={"browser": "allow"})
    assert engine.decide("browser", {"action": "evaluate"})[0] is PermissionDecision.ALLOW


def test_readonly_is_a_ceiling_a_tool_rule_cannot_lift(tmp_path):
    engine = PermissionEngine(mode="readonly", workspace_root=tmp_path,
                              tool_rules={"browser": "allow", "browser:click": "allow"})
    assert engine.decide("browser", {"action": "click"})[0] is PermissionDecision.DENY
    assert engine.decide("browser", {"action": "snapshot"})[0] is PermissionDecision.ALLOW


def test_delegated_engine_keeps_the_parent_ceiling(tmp_path):
    from garuda.core.permissions import DelegatedPermissionEngine

    parent = PermissionEngine(mode="readonly", workspace_root=tmp_path)
    child = PermissionEngine(mode="yolo", workspace_root=tmp_path)
    engine = DelegatedPermissionEngine(child, parent)
    assert engine.decide("browser", {"action": "fill"})[0] is PermissionDecision.DENY
    assert engine.decide("browser", {"action": "find"})[0] is PermissionDecision.ALLOW


def test_upload_files_are_screened_by_path_rules(tmp_path):
    engine = PermissionEngine(mode="yolo", workspace_root=tmp_path, path_rules={"deny": ["**/*.env"]})
    assert engine.decide("browser", {"action": "upload", "files": ["a.txt"]})[0] is PermissionDecision.ALLOW
    engine = PermissionEngine(mode="smart", workspace_root=tmp_path, path_rules={"deny": ["*.env"]},
                              tool_rules={"browser:upload": "allow"})
    assert engine.decide("browser", {"action": "upload", "files": [".env"]})[0] is PermissionDecision.DENY


async def test_an_ask_with_no_approver_is_a_refusal(tmp_path):
    engine = PermissionEngine(mode="smart", workspace_root=tmp_path)
    allowed, reason = await engine.evaluate_tool_call("browser", {"action": "click", "selector": "@e1"})
    assert not allowed and "Approval required" in reason
    allowed, _ = await engine.evaluate_tool_call("browser", {"action": "read_page"})
    assert allowed

    async def approve(_action):
        return True

    engine = PermissionEngine(mode="smart", workspace_root=tmp_path, approval_handler=approve)
    assert (await engine.evaluate_tool_call("browser", {"action": "click"}))[0]


def test_profile_tool_rules_refuse_a_misspelt_action():
    from garuda.agents.spec import AgentSpecError, validate
    from garuda.model.config import ConfigError

    with pytest.raises(AgentSpecError):
        validate({"version": 1, "permissions": {"rules": {"tools": {"browser:clik": "allow"}}}})
    validate({"version": 1, "permissions": {"rules": {"tools": {"browser:click": "allow"}}}})

    from garuda.agents.loader import _validate_security_fields

    with pytest.raises(ConfigError):
        _validate_security_fields({"tool_rules": {"browser:clik": "allow"}}, None)
    _validate_security_fields({"tool_rules": {"browser:click": "allow", "bash": "ask"}}, None)


# -- sessions -----------------------------------------------------------------------


async def test_session_named_from_the_garuda_session_and_closed(tmp_path, bridge):
    tool = _tool(bridge)
    first = await _call(tool, tmp_path, session="2026-12-07/abc:1", action="navigate",
                        url="https://example.com/")
    assert not first.is_error, first.content
    await _call(tool, tmp_path, session="2026-12-07/abc:1", action="navigate",
                url="https://example.com/next")
    await _call(tool, tmp_path, session="2026-12-07/abc:1", action="navigate",
                url="https://example.com/tab", new_tab=True)
    navs = bridge.commands("navigate")
    assert {n["session"] for n in navs} == {"garuda-2026-12-07-abc-1"}
    # The first page always opens a new tab, never the user's current one.
    assert [n["args"]["newTab"] for n in navs] == [True, False, True]
    assert navs[0]["args"]["group_title"] == "Garuda" and "group_title" not in navs[1]["args"]
    # /status is checked once, before the first command.
    assert [r["path"] for r in bridge.requests if r["method"] == "GET"] == ["/status"]

    await _call(tool, tmp_path, session="child-2", action="list_tabs")
    await tool.close()
    await tool.close()  # idempotent
    assert [r["session"] for r in bridge.commands("close_session")] == [
        "garuda-2026-12-07-abc-1", "garuda-child-2"]
    after = await _call(tool, tmp_path, action="list_tabs")
    assert after.is_error


async def test_close_never_fails_when_the_bridge_is_gone(tmp_path):
    with FakeBridge() as fake:
        tool = _tool(fake)
        assert not (await _call(tool, tmp_path, action="list_tabs")).is_error
    await tool.close()  # server is down: logged, not raised
    assert tool.closed


async def test_unused_tool_closes_nothing(tmp_path, bridge):
    tool = _tool(bridge)
    await tool.close()
    assert bridge.requests == []


# -- error mapping ------------------------------------------------------------------


async def test_daemon_down(tmp_path):
    tool = BrowserTool(BrowserSettings(bridge="kimi-webbridge",
                                       url=f"http://127.0.0.1:{_free_port()}", timeout=2))
    result = await _call(tool, tmp_path, action="read_page")
    assert result.is_error and result.metadata["browser_error"] == DAEMON_UNREACHABLE
    assert "not answering" in result.content
    await tool.close()


async def test_extension_disconnected_from_status(tmp_path, bridge):
    bridge.status = {"running": True, "extension_connected": False}
    tool = _tool(bridge)
    result = await _call(tool, tmp_path, action="read_page")
    assert result.metadata["browser_error"] == EXTENSION_DISCONNECTED
    assert bridge.commands() == []  # no command sent to a disconnected extension
    bridge.status = {"running": True, "extension_connected": True}
    assert not (await _call(tool, tmp_path, action="read_page")).is_error  # re-checked


async def test_extension_disconnected_from_a_command(tmp_path, bridge):
    bridge.replies["read_page"] = {"ok": False, "error": {"code": "extension_not_connected",
                                                         "message": "open the browser"}}
    result = await _call(_tool(bridge), tmp_path, action="read_page")
    assert result.metadata["browser_error"] == EXTENSION_DISCONNECTED


async def test_bridge_ok_false(tmp_path, bridge):
    bridge.replies["click"] = {"ok": False, "error": {"code": "element_not_found",
                                                     "message": "no element @e9"}}
    result = await _call(_tool(bridge), tmp_path, action="click", selector="@e9")
    assert result.is_error and result.metadata["browser_error"] == BRIDGE_ERROR
    assert "element_not_found" in result.content and "@e9" in result.content


async def test_timeout(tmp_path, bridge):
    bridge.delay = 1.5
    result = await _call(_tool(bridge, timeout=0.3), tmp_path, action="read_page")
    assert result.metadata["browser_error"] == TIMEOUT


async def test_not_the_bridge(tmp_path, bridge):
    bridge.raw_reply = b"<html>hello</html>"
    result = await _call(_tool(bridge), tmp_path, action="read_page")
    assert result.metadata["browser_error"] == BAD_REPLY
    bridge.status = {"hello": "world"}
    result = await _call(_tool(bridge), tmp_path, action="read_page")
    assert result.metadata["browser_error"] == BAD_REPLY


# -- arguments and results ----------------------------------------------------------


async def test_output_is_bounded(tmp_path, bridge):
    bridge.replies["read_page"] = {"ok": True, "data": {"text": "word " * 20_000, "complete": True}}
    result = await _call(_tool(bridge, max_output_bytes=2000), tmp_path, action="read_page")
    body = result.content.split("\n\n[Output truncated")[0]
    assert len(body.encode()) <= 2000 and "[Output truncated to 2000 bytes]" in result.content
    assert result.metadata["truncated"] is True


async def test_results_are_redacted(tmp_path, bridge):
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    bridge.replies["network"] = {"ok": True, "data": {
        "requestId": "1", "requestHeaders": {"Cookie": "sid=abc123", "Accept": "text/html"},
        "headers": [{"name": "set-cookie", "value": "sid=zzz"}],
        "body": f"token={secret}"}}
    result = await _call(_tool(bridge), tmp_path, action="network", cmd="detail", request_id="1")
    assert not result.is_error, result.content
    assert "abc123" not in result.content and "sid=zzz" not in result.content
    assert secret not in result.content and "text/html" in result.content


async def test_page_text_is_rendered_raw(tmp_path, bridge):
    bridge.replies["read_page"] = {"ok": True, "data": {"text": "Line one\nLine \"two\"",
                                                        "complete": False, "nextStart": 18}}
    result = await _call(_tool(bridge), tmp_path, action="read_page", max_chars=18)
    assert 'Line one\nLine "two"' in result.content and '"nextStart": 18' in result.content
    assert bridge.commands("read_page")[0]["args"] == {"max_chars": 18}


async def test_scroll_is_a_fixed_snippet(tmp_path, bridge):
    tool = _tool(bridge)
    assert not (await _call(tool, tmp_path, action="scroll", direction="down", amount=600)).is_error
    [sent] = bridge.commands("evaluate")
    assert sent["args"] == {"code": scroll_script("down", 600)}
    refused = await _call(tool, tmp_path, action="scroll", code="alert(1)")
    assert refused.metadata["browser_error"] == INVALID_ARGUMENTS
    refused = await _call(tool, tmp_path, action="scroll", direction="sideways")
    assert refused.metadata["browser_error"] == INVALID_ARGUMENTS
    refused = await _call(tool, tmp_path, action="scroll", amount="600; alert(1)")
    assert refused.metadata["browser_error"] == INVALID_ARGUMENTS
    assert len(bridge.commands("evaluate")) == 1


async def test_unknown_action_is_refused_by_the_tool(tmp_path, bridge):
    result = await _call(_tool(bridge), tmp_path, action="close_session")
    assert result.metadata["browser_error"] == INVALID_ARGUMENTS and bridge.requests == []


async def test_navigate_takes_only_http_urls(tmp_path, bridge):
    for url in ("javascript:alert(1)", "file:///etc/passwd", "chrome://settings"):
        result = await _call(_tool(bridge), tmp_path, action="navigate", url=url)
        assert result.metadata["browser_error"] == INVALID_ARGUMENTS
    assert bridge.requests == []


async def test_screenshot_writes_to_a_private_temp_dir_not_the_workspace(tmp_path, bridge):
    ws = tmp_path / "ws"
    ws.mkdir()
    tool = _tool(bridge)
    result = await _call(tool, ws, action="screenshot", format="jpeg")
    assert not result.is_error, result.content
    path = Path(bridge.commands("screenshot")[0]["args"]["path"])
    assert path.suffix == ".jpg" and path.parent == Path(tool.screenshot_dir)
    assert not str(path).startswith(str(ws))
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert list(ws.iterdir()) == []


async def test_upload_takes_workspace_files_only(tmp_path, bridge):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cv.pdf").write_bytes(b"%PDF")
    (tmp_path / "outside.txt").write_text("x")
    tool = _tool(bridge)
    result = await _call(tool, ws, action="upload", selector="input", files=["../outside.txt"])
    assert result.metadata["browser_error"] == INVALID_ARGUMENTS
    result = await _call(tool, ws, action="upload", selector="input", files=["cv.pdf"])
    assert not result.is_error
    assert bridge.commands("upload")[0]["args"]["files"] == [os.path.realpath(ws / "cv.pdf")]


@pytest.mark.parametrize("lifecycle", [True, False])
async def test_run_end_finishes_browser_work_when_the_bridge_supports_it(tmp_path, bridge, lifecycle):
    if lifecycle:
        bridge.status = {"running": True, "extension_connected": True,
                         "capabilities": {"tab_lifecycle": 1}}
    bridge.replies["navigate"] = {"ok": True, "data": {"success": True, "tabId": 7, "workId": "w-1"}}
    bridge.replies["list_tabs"] = {"ok": True, "data": {"success": True, "tabs": [], "workId": "w-2"}}
    tool = _tool(bridge)
    await _call(tool, tmp_path, session="s1", action="navigate", url="https://example.com/")
    await _call(tool, tmp_path, session="s1", action="list_tabs")
    await _call(tool, tmp_path, session="s2", action="read_page")  # no workId seen
    await tool.close()
    finished = bridge.commands("finish_browser_work")
    closed = bridge.commands("close_session")
    if lifecycle:
        assert [(r["session"], r["args"]) for r in finished] == [("garuda-s1", {"workId": "w-2"})]
        assert [r["session"] for r in closed] == ["garuda-s2"]
    else:
        assert finished == []
        assert [r["session"] for r in closed] == ["garuda-s1", "garuda-s2"]


async def test_finish_browser_work_failure_never_fails_the_run(tmp_path, bridge):
    bridge.status = {"running": True, "extension_connected": True, "capabilities": {"tab_lifecycle": 1}}
    bridge.replies["navigate"] = {"ok": True, "data": {"success": True, "workId": "w-1"}}
    bridge.replies["finish_browser_work"] = {"ok": False, "error": {"code": "stale", "message": "x"}}
    tool = _tool(bridge)
    await _call(tool, tmp_path, action="navigate", url="https://example.com/")
    await tool.close()
    assert tool.closed and len(bridge.commands("finish_browser_work")) == 1
