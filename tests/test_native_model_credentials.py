"""Native model loop without a provider key: alias ``api_base`` and the credential refusal.

Hermetic. No provider is ever called: outbound connections to anything but loopback fail
the test, LiteLLM's network entry points are replaced where a refusal must come first, and
the one end-to-end call goes to a fake OpenAI-compatible server on 127.0.0.1 started here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from garuda.core.sessions import SessionStore
from garuda.model import credentials
from garuda.model.config import ConfigError, ModelSpec, resolve_model_name
from garuda.model.credentials import MissingCredentialError, credential_status
from garuda.model.factory import ModelFactory
from garuda.model.protocol import DEFAULT_MODEL

LOCAL_MODEL = "openai/qwen3.5-4b-mlx-4bit"
KEY_VARS = sorted({name for names in credentials.PROVIDER_KEY_ENV.values() for name in names}
                  | {"OPENAI_API_BASE", "OPENROUTER_API_BASE", "GARUDA_MODEL",
                     "GARUDA_REASONING_MODEL", "GARUDA_COLLECTION_MODEL"})


@pytest.fixture(autouse=True)
def no_keys_and_no_internet(monkeypatch):
    """No provider key in the environment, and no connection off this machine."""
    for name in KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    import litellm

    monkeypatch.setattr(litellm, "api_key", None, raising=False)
    attempts: list[object] = []
    real_connect = socket.socket.connect

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost") and not str(host).startswith("/"):
            attempts.append(address)
            raise AssertionError(f"test attempted a network connection to {address!r}")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    return attempts


@pytest.fixture
def no_litellm_calls(monkeypatch):
    """Any LiteLLM request at all fails the test: a refusal must come before one."""
    import litellm

    calls: list[str] = []

    def forbidden(*_args, **_kwargs):
        calls.append("called")
        raise AssertionError("a model request was attempted")

    for name in ("completion", "acompletion", "responses", "aresponses"):
        monkeypatch.setattr(litellm, name, forbidden, raising=False)
    return calls


class FakeOpenAI:
    """A tiny OpenAI-compatible chat server on loopback that records each request."""

    def __init__(self):
        self.requests: list[dict] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))
                owner.requests.append({"path": self.path, "model": body.get("model"),
                                       "auth": self.headers.get("authorization")})
                usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
                chunk = {"id": "c", "object": "chat.completion.chunk", "created": 0,
                         "model": body.get("model"),
                         "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hello"},
                                      "finish_reason": None}]}
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    chunk["choices"][0].update(delta={}, finish_reason="stop")
                    chunk["usage"] = usage
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
                    return
                reply = json.dumps({
                    "id": "c", "object": "chat.completion", "created": 0, "model": body.get("model"),
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "hello"}}],
                    "usage": usage}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *_args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()


def write_settings(api_base: str | None = None, *, default_binding: bool = False) -> None:
    """The user's global settings.yaml (the conftest points GARUDA_GLOBAL_SETTINGS at a tmp file)."""
    import os
    from pathlib import Path

    lines = ["models:", "  local:", f"    model: {LOCAL_MODEL}"]
    if api_base:
        lines.append(f"    api_base: {api_base}")
    lines.append("    timeout_sec: 30")
    if default_binding:
        lines += ["model_bindings:", "  here:", "    reasoning: local", "model_bindings_default: here"]
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("\n".join(lines) + "\n")


# --- the credential rule ------------------------------------------------------------------


def test_default_model_without_its_key_is_missing():
    status = credential_status(DEFAULT_MODEL)
    assert status.state == credentials.MISSING_KEY and not status.ready
    assert status.key_env == ("OPENROUTER_API_KEY", "OR_API_KEY")


def test_a_set_key_or_an_api_base_is_ready(monkeypatch):
    assert credential_status(LOCAL_MODEL, api_base="http://127.0.0.1:8080/v1").via == "api_base"
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy-test-value")
    status = credential_status(DEFAULT_MODEL)
    assert status.ready and status.via == "env"


def test_unknown_providers_are_not_refused_and_subscriptions_are():
    assert credential_status("bedrock/anthropic.claude").state == credentials.UNKNOWN
    assert credential_status("script/test").ready
    sub = credential_status("chatgpt/gpt-5")
    assert sub.state == credentials.SUBSCRIPTION and not sub.ready


def test_endpoint_label_drops_userinfo_path_and_query():
    assert credentials.endpoint_label("http://u:secret@127.0.0.1:8080/v1?k=1") == "http://127.0.0.1:8080"


@pytest.mark.parametrize("provider", sorted(credentials.PROVIDER_KEY_ENV))
def test_the_key_table_names_what_litellm_reads(provider):
    """Cross-check against LiteLLM for the table's providers only (never a subscription
    provider: validating ``chatgpt/`` would start a device-code login)."""
    import litellm

    missing = litellm.validate_environment(model=f"{provider}/some-model")["missing_keys"]
    assert missing and set(missing) <= set(credentials.PROVIDER_KEY_ENV[provider])


# --- the shared refusal: before any client or request --------------------------------------


def test_factory_refuses_a_model_with_no_credential_before_building(no_litellm_calls, monkeypatch):
    built = []
    monkeypatch.setattr("garuda.model.litellm_model.LitellmModel.__init__",
                        lambda *a, **k: built.append(1))
    with pytest.raises(MissingCredentialError) as raised:
        ModelFactory().build_spec(ModelSpec(model=DEFAULT_MODEL), role="reasoning")
    message = str(raised.value)
    assert "OPENROUTER_API_KEY" in message and "api_base" in message and "Starters or Flows" in message
    assert isinstance(raised.value, ConfigError)
    assert built == [] and no_litellm_calls == []


def test_factory_builds_with_a_key_or_an_api_base(monkeypatch):
    local = ModelFactory().build_spec(
        ModelSpec(model=LOCAL_MODEL, api_base="http://127.0.0.1:9/v1"), role="reasoning")
    assert local._api_base == "http://127.0.0.1:9/v1"
    assert local._api_key == credentials.LOCAL_ENDPOINT_KEY
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy-test-value")
    keyed = ModelFactory().build_spec(ModelSpec(model=DEFAULT_MODEL), role="reasoning")
    assert keyed.model_name == DEFAULT_MODEL and keyed._api_key is None


# --- alias resolution --------------------------------------------------------------------


def test_a_named_model_resolves_through_the_aliases():
    local = ModelSpec(model=LOCAL_MODEL, api_base="http://127.0.0.1:8080/v1")
    models = {"local": local}
    assert resolve_model_name("local", models) is local
    assert resolve_model_name(LOCAL_MODEL, models) is local
    assert resolve_model_name("openai/other", models) == ModelSpec(model="openai/other")
    assert resolve_model_name(LOCAL_MODEL, None) == ModelSpec(model=LOCAL_MODEL)


def test_aliases_sending_one_model_to_two_endpoints_are_ambiguous():
    models = {"a": ModelSpec(model=LOCAL_MODEL, api_base="http://127.0.0.1:1/v1"),
              "b": ModelSpec(model=LOCAL_MODEL, api_base="http://127.0.0.1:2/v1")}
    with pytest.raises(ConfigError, match="name one alias"):
        resolve_model_name(LOCAL_MODEL, models)


@pytest.mark.parametrize("named", [LOCAL_MODEL, "local"])
def test_native_role_model_id_gets_the_alias_api_base(tmp_path, named):
    """A role's `model_id` (and `--model`) reaches `plan_agent_run` as an explicit model.
    On origin/main it became a bare spec and the alias's endpoint was dropped."""
    from garuda.agents.setup import plan_agent_run

    write_settings("http://127.0.0.1:8080/v1")
    plan = plan_agent_run("build", workspace=str(tmp_path), model=named)
    assert plan.bindings.reasoning.model == LOCAL_MODEL
    assert plan.bindings.reasoning.api_base == "http://127.0.0.1:8080/v1"
    assert plan.bindings.reasoning.timeout_sec == 30


def test_garuda_model_env_gets_the_alias_api_base(tmp_path, monkeypatch):
    from garuda.agents.setup import plan_agent_run

    write_settings("http://127.0.0.1:8080/v1")
    monkeypatch.setenv("GARUDA_MODEL", LOCAL_MODEL)
    plan = plan_agent_run("build", workspace=str(tmp_path))
    assert plan.bindings.reasoning.api_base == "http://127.0.0.1:8080/v1"


async def test_native_role_calls_the_alias_endpoint_end_to_end(tmp_path):
    """The native-role path (`prepare_agent_run(model=<role model_id>)`) with no key: the
    request goes to the alias's local server, with a placeholder key, not to a provider."""
    from garuda.agents.setup import prepare_agent_run
    from garuda.types import Message, Role

    with FakeOpenAI() as server:
        write_settings(server.base)
        prepared = await prepare_agent_run("build", workspace=str(tmp_path), model=LOCAL_MODEL)
        try:
            reply = await prepared.reasoning.complete([Message(role=Role.USER, content="hi")])
        finally:
            if prepared.mcp_manager is not None:
                await prepared.mcp_manager.close()
    assert reply.content == "hello"
    assert [r["path"] for r in server.requests] == ["/v1/chat/completions"]
    assert server.requests[0]["model"] == "qwen3.5-4b-mlx-4bit"


# --- the dashboard chat -----------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    return SessionStore(root=tmp_path / "sessions")


async def test_dashboard_chat_refuses_a_keyless_model_before_opening(tmp_path, store, no_litellm_calls,
                                                                     no_keys_and_no_internet):
    from garuda.interfaces.web.live import ChatSpec, LiveRuns, ModelCredentialMissing

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
    try:
        with pytest.raises(ModelCredentialMissing) as raised:
            await live.start_chat(ChatSpec())
        assert "OPENROUTER_API_KEY" in str(raised.value)
        assert live.chats == {}
        assert store.list_sessions(unreadable=[]) == []
    finally:
        await live.aclose()
    assert no_litellm_calls == [] and no_keys_and_no_internet == []


async def test_dashboard_chat_route_returns_the_typed_refusal(tmp_path, store, no_litellm_calls):
    from urllib.parse import parse_qs

    from garuda.interfaces.web.live import LiveRuns
    from garuda.interfaces.web.routes import DashboardContext, dispatch
    from garuda.interfaces.web.security import TOKEN_HEADER
    from garuda.interfaces.web.wire import Request

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
    ctx = DashboardContext(port=8787, token="t", store=store, allow_run=True, loop=live.loop,
                           live=live, workspaces=(workspace,), workspace=workspace)
    request = Request(method="POST", path="/api/chat", query=parse_qs(""),
                      headers={"host": "127.0.0.1:8787", TOKEN_HEADER: "t",
                               "origin": "http://127.0.0.1:8787"},
                      body=json.dumps({}).encode())
    try:
        response = await asyncio.to_thread(dispatch, request, ctx)
    finally:
        await live.aclose()
    assert response.status == 400
    err = json.loads(response.body)["error"]
    assert err["code"] == "model_credential_missing"
    assert "OPENROUTER_API_KEY" in err["message"]
    assert no_litellm_calls == []


@pytest.mark.parametrize("named", ["local", LOCAL_MODEL])
async def test_dashboard_chat_uses_the_alias_endpoint(tmp_path, store, named):
    from garuda.interfaces.web.live import ChatSpec, LiveRuns

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with FakeOpenAI() as server:
        write_settings(server.base)
        live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
        try:
            opened = await live.start_chat(ChatSpec(model=named))
            turn = await live.chat_turn(opened["chat_id"], "say hello")
            await asyncio.wait_for(live.jobs.get(turn["job_id"])._task, 60)
        finally:
            await live.aclose()
    assert server.requests, "the chat turn never reached the alias's api_base"
    assert {r["model"] for r in server.requests} == {"qwen3.5-4b-mlx-4bit"}


async def test_dashboard_default_chat_with_a_local_default_binding_is_not_refused(tmp_path, store):
    from garuda.interfaces.web.live import ChatSpec, LiveRuns

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_settings("http://127.0.0.1:9/v1", default_binding=True)
    live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
    try:
        opened = await live.start_chat(ChatSpec())
        assert opened["chat_id"] in live.chats
    finally:
        await live.aclose()


def test_native_models_reports_readiness_for_default_and_aliases(monkeypatch):
    from garuda.interfaces.web.providers import native_models

    write_settings("http://127.0.0.1:8080/v1")
    out = native_models()
    assert out["default"]["model"] == DEFAULT_MODEL
    assert out["default"]["credential"]["state"] == "missing_key"
    (alias,) = out["aliases"]
    assert alias["id"] == "local" and alias["endpoint"] == "http://127.0.0.1:8080"
    assert alias["credential"]["ready"] and alias["credential"]["via"] == "api_base"
    monkeypatch.setenv("OPENROUTER_API_KEY", "dummy-test-value")
    assert native_models()["default"]["credential"]["ready"]
    assert native_models(default_model="local")["default"]["model"] == LOCAL_MODEL


def test_readiness_rows_do_not_import_litellm():
    """`/api/config` serves these on every dashboard load; importing LiteLLM there took
    seconds and delayed the first page render (the Starters browser check caught it)."""
    import subprocess
    import sys

    code = ("import sys; from garuda.interfaces.web.providers import native_models; "
            "native_models(); print('litellm' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


# --- the CLI -------------------------------------------------------------------------------------


def _chat_args(workspace):
    return argparse.Namespace(
        workspace=str(workspace), agents_dir=None, agent="build", json=True, model=None,
        mcp_config=None, mode=None, permission_mode=None, workspace_kind="local",
        docker_image="img", docker_host=None)


async def test_garuda_chat_refuses_a_keyless_model_before_calling(tmp_path, capsys, no_litellm_calls,
                                                                  monkeypatch):
    from garuda.interfaces import cli

    monkeypatch.setattr("builtins.input", lambda *_a: pytest.fail("a refused chat must not prompt"))
    assert await cli.chat_loop(_chat_args(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "model.credential_missing" in err and "OPENROUTER_API_KEY" in err
    assert no_litellm_calls == []


def test_garuda_run_refuses_a_keyless_model_before_calling(tmp_path, capsys, no_litellm_calls):
    import garuda.interfaces.main as main

    args = main.build_parser().parse_args(["run", "-t", "x", "--workspace", str(tmp_path)])
    assert main._run_with_runtime_gate(args) == 2
    err = capsys.readouterr().err
    assert "model.credential_missing" in err and "OPENROUTER_API_KEY" in err
    assert no_litellm_calls == []


# --- the model recorded is the model called; a named model is honored exactly --------------------
#
# Seen live: with a local default binding and no OpenRouter key, a chat started with the
# built-in default's string returned 201 and was answered by the local server, while the chat,
# the chat list and the session meta all said `openrouter/...`. Shared setup treated a request
# equal to the built-in as "unspecified", and the dashboard recorded the request, not the model.


def _dashboard(live, store, workspace):
    from garuda.interfaces.web.routes import DashboardContext

    return DashboardContext(port=8787, token="t", store=store, allow_run=True, loop=live.loop,
                            live=live, workspaces=(workspace,), workspace=workspace)


def _call(ctx, method, path, payload=None):
    from urllib.parse import parse_qs

    from garuda.interfaces.web.routes import dispatch
    from garuda.interfaces.web.security import TOKEN_HEADER
    from garuda.interfaces.web.wire import Request

    request = Request(method=method, path=path, query=parse_qs(""),
                      headers={"host": "127.0.0.1:8787", TOKEN_HEADER: "t",
                               "origin": "http://127.0.0.1:8787"},
                      body=json.dumps(payload).encode() if payload is not None else b"")
    return dispatch(request, ctx)


async def test_dashboard_default_chat_records_the_model_its_binding_calls(tmp_path, store):
    """"Default" resolves through the bindings, and what the chat, the chat list and the
    session meta say is the model the turn actually called."""
    from garuda.interfaces.web.live import LiveRuns

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with FakeOpenAI() as server:
        write_settings(server.base, default_binding=True)
        live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
        ctx = _dashboard(live, store, workspace)
        try:
            response = await asyncio.to_thread(_call, ctx, "POST", "/api/chat", {})
            assert response.status == 201, response.body
            opened = json.loads(response.body)
            turn = await live.chat_turn(opened["chat_id"], "say hello")
            await asyncio.wait_for(live.jobs.get(turn["job_id"])._task, 60)
            listed = json.loads((await asyncio.to_thread(_call, ctx, "GET", "/api/chat")).body)
            detail = json.loads((await asyncio.to_thread(
                _call, ctx, "GET", f"/api/chat/{opened['chat_id']}")).body)
        finally:
            await live.aclose()
    assert server.requests and {r["model"] for r in server.requests} == {"qwen3.5-4b-mlx-4bit"}
    assert opened["model"] == LOCAL_MODEL
    assert detail["model"] == LOCAL_MODEL
    assert [chat["model"] for chat in listed["chats"]] == [LOCAL_MODEL]
    assert store.load_meta(opened["session_id"])["model"] == LOCAL_MODEL
    assert [meta["model"] for meta in store.list_sessions(unreadable=[])] == [LOCAL_MODEL]


async def test_dashboard_chat_honours_an_explicit_builtin_model(tmp_path, store, no_litellm_calls):
    """The built-in default's string, named, is that model: with no OpenRouter key it is
    refused before any session or request, even though a local binding is the default."""
    from garuda.interfaces.web.live import LiveRuns

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with FakeOpenAI() as server:
        write_settings(server.base, default_binding=True)
        live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
        try:
            response = await asyncio.to_thread(
                _call, _dashboard(live, store, workspace), "POST", "/api/chat",
                {"model": DEFAULT_MODEL})
            assert live.chats == {}
        finally:
            await live.aclose()
    assert response.status == 400, response.body
    err = json.loads(response.body)["error"]
    assert err["code"] == "model_credential_missing" and "OPENROUTER_API_KEY" in err["message"]
    assert server.requests == [] and no_litellm_calls == []
    assert store.list_sessions(unreadable=[]) == []


async def test_web_model_naming_the_builtin_is_honoured(tmp_path, store, no_litellm_calls):
    """`garuda web --web-model <built-in>` is an explicit choice too: a chat that names no
    model runs it (and is refused without its key), not the local binding."""
    from garuda.interfaces.web.live import ChatSpec, LiveRuns, ModelCredentialMissing
    from garuda.interfaces.web.providers import native_models

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_settings("http://127.0.0.1:9/v1", default_binding=True)
    live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,),
                    default_model=DEFAULT_MODEL)
    try:
        with pytest.raises(ModelCredentialMissing):
            await live.start_chat(ChatSpec())
    finally:
        await live.aclose()
    assert no_litellm_calls == [] and store.list_sessions(unreadable=[]) == []
    # The Chat picker's "Default" row says the same thing the start does.
    named = native_models(default_model=DEFAULT_MODEL)["default"]
    assert named["model"] == DEFAULT_MODEL and named["source"] == "explicit"
    unset = native_models()["default"]
    assert unset["model"] == LOCAL_MODEL and unset["source"] == "global"


def test_an_explicit_builtin_model_beats_env_and_bindings(tmp_path, monkeypatch):
    """`--model <built-in>` (and the SDK/server equivalents) is explicit, so it outranks
    GARUDA_MODEL and the bindings, as the documented precedence says."""
    from garuda.agents.setup import plan_agent_run
    from garuda.model.config import Provenance

    write_settings("http://127.0.0.1:8080/v1", default_binding=True)
    plan = plan_agent_run("build", workspace=str(tmp_path), model=DEFAULT_MODEL)
    assert plan.bindings.reasoning.model == DEFAULT_MODEL
    assert plan.bindings.reasoning.api_base is None
    assert plan.provenance["reasoning"].provenance is Provenance.EXPLICIT
    monkeypatch.setenv("GARUDA_MODEL", "local")
    plan = plan_agent_run("build", workspace=str(tmp_path), reasoning_model=DEFAULT_MODEL,
                          collection_model=DEFAULT_MODEL)
    assert plan.bindings.reasoning.model == DEFAULT_MODEL
    assert plan.bindings.collection is not None and plan.bindings.collection.model == DEFAULT_MODEL
    # Unset still means "not chosen": the env, then the bindings.
    assert plan_agent_run("build", workspace=str(tmp_path)).bindings.reasoning.model == LOCAL_MODEL
    monkeypatch.delenv("GARUDA_MODEL")
    unset = plan_agent_run("build", workspace=str(tmp_path))
    assert unset.bindings.reasoning.model == LOCAL_MODEL
    assert unset.provenance["reasoning"].provenance is Provenance.GLOBAL


@pytest.mark.parametrize("how", ["flag", "env"])
def test_garuda_run_honours_the_builtin_model_over_a_local_binding(tmp_path, capsys, monkeypatch,
                                                                   no_litellm_calls, how):
    """`garuda run --model <built-in>` / `GARUDA_MODEL=<built-in>` with a local default binding:
    the named model is used, so with no key the run is refused before any request."""
    import garuda.interfaces.main as main

    write_settings("http://127.0.0.1:9/v1", default_binding=True)
    command = ["run", "-t", "x", "--workspace", str(tmp_path)]
    if how == "flag":
        command += ["--model", DEFAULT_MODEL]
    else:
        monkeypatch.setenv("GARUDA_MODEL", DEFAULT_MODEL)
    assert main._run_with_runtime_gate(main.build_parser().parse_args(command)) == 2
    err = capsys.readouterr().err
    assert "model.credential_missing" in err and "OPENROUTER_API_KEY" in err
    assert no_litellm_calls == []


async def test_sdk_and_server_name_no_model_by_default(tmp_path, no_litellm_calls):
    """The SDK and the JSON-RPC server default to None ("unspecified"), so an explicit
    built-in is distinguishable and honored."""
    from garuda.interfaces.server import ServerConfig
    from garuda.interfaces.session import AgentSession
    from garuda.interfaces.web.live import LiveRuns
    from garuda.model.credentials import MissingCredentialError
    from garuda.sdk.conversation import Conversation
    from garuda.sdk.software_agent import SoftwareAgent

    assert ServerConfig().model is None
    assert LiveRuns.__dataclass_fields__["default_model"].default is None
    assert SoftwareAgent(workspace=str(tmp_path)).model_name is None
    assert Conversation(workspace=str(tmp_path))._model_name is None
    write_settings("http://127.0.0.1:9/v1", default_binding=True)
    session = await AgentSession.create(agent_name="build", workspace=str(tmp_path))
    try:
        assert session.bindings.reasoning.model == LOCAL_MODEL
    finally:
        await session.close()
    with pytest.raises(MissingCredentialError):
        await AgentSession.create(agent_name="build", workspace=str(tmp_path), model=DEFAULT_MODEL)
    assert no_litellm_calls == []


def test_chat_preview_ignores_whitespace_only_text(tmp_path):
    """A stream of "\\n\\n" before a tool call is no text: no "writing…" bubble for it."""
    from types import SimpleNamespace

    from garuda.core.events import EventStore
    from garuda.interfaces.web.live import LiveChat
    from garuda.model.streaming import LiveDelta

    chat = LiveChat(chat_id="c", session=SimpleNamespace(events=EventStore()), env=object(),
                    env_handle=None, workspace=tmp_path, permission_mode="smart", model="m",
                    agent="build", busy=True)
    chat.on_model_delta(LiveDelta("text", "\n\n"))
    assert chat.preview() is None
    chat.on_model_delta(LiveDelta("text", "Hello"))
    assert chat.preview()["text"] == "\n\nHello"
