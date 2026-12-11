"""#790, #791: `submit` refuses what the CLI refuses, before anything is queued.

No live agent runs: `_execute` is replaced, so a request that passed validation
would only be recorded, never executed.
"""

import asyncio
import json

import pytest

from garuda.core.events import EventStore
from garuda.interfaces.server import (
    INVALID_PARAMS_CODE,
    METHOD_NOT_FOUND_CODE,
    UNAUTHORIZED_CODE,
    JsonRpcServer,
    ServerConfig,
)
from garuda.types import AgentResult


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("GARUDA_SESSIONS_DIR", str(tmp_path / "sessions"))
    srv = JsonRpcServer(ServerConfig(token=None, workspace=str(tmp_path)))
    executed = []

    async def fake_execute(params, events: EventStore):
        executed.append(params)
        return AgentResult(success=True, final_message="ok", messages=[], turns=1)

    monkeypatch.setattr(srv, "_execute", fake_execute)
    srv.executed = executed
    return srv


async def _rpc(server, method, params=None, **extra):
    payload = {"jsonrpc": "2.0", "id": 7, "method": method, **extra}
    if params is not None:
        payload["params"] = params
    return await server.handle(payload)


@pytest.mark.parametrize("params,code", [
    ({"task": 5}, "task.missing"),
    ({"task": ["x"]}, "task.missing"),
    ({"task": ""}, "task.missing"),
    ({"task": "   \n"}, "task.missing"),
    ({}, "task.missing"),
    ({"task": "x", "workspace": "/nonexistent/garuda-790"}, "workspace.missing"),
    ({"task": "x", "workspace": 5}, "workspace.missing"),
    ({"task": "x", "agent": "nonexist"}, "agent.not_found"),
    ({"task": "x", "resume": "nonexist"}, "session.not_found"),
    ({"task": "x", "resume": 5}, "session.not_found"),
    ({"task": "x", "model": 5}, "model.invalid"),
    ({"task": "x", "model": " "}, "model.invalid"),
    ({"task": "x", "reasoning_model": None}, "model.invalid"),
    ({"task": "x", "mode": "bogus"}, "mode.invalid"),
    ({"task": "x", "agent": {"name": "x"}}, "agent.inline_over_http"),
    ({"task": "x", "agent_file": "x.yaml"}, "agent.inline_over_http"),
    ({"task": "x", "workspace_kind": "bogus"}, "params.invalid"),
    ({"task": "x", "workspace_kind": None}, "params.invalid"),
    ({"task": "x", "agent": "../x"}, "agent.invalid_name"),
    ({"task": "x", "agent": "a/b"}, "agent.invalid_name"),
    # #1091: wrong-typed launch fields are refused here, not after queueing.
    ({"task": "x", "mcp_config": 5}, "params.invalid"),
    ({"task": "x", "mcp_config": ""}, "params.invalid"),
    ({"task": "x", "docker_image": 7}, "params.invalid"),
    ({"task": "x", "docker_image": None}, "params.invalid"),
    ({"task": "x", "docker_host": []}, "params.invalid"),
    ({"task": "x", "agents_dir": 5}, "params.invalid"),
    ({"task": "x", "agents_dir": ""}, "params.invalid"),
])
async def test_submit_refuses_invalid_params_before_queueing(server, params, code):
    response = await _rpc(server, "submit", params)
    error = response["error"]
    assert error["code"] == INVALID_PARAMS_CODE
    assert error["data"] == {"code": code}
    assert error["message"].startswith(f"{code}: ")
    assert "Traceback" not in error["message"]
    assert server._jobs().list() == []
    assert server.executed == []
    # The listing keeps working for every caller (#790).
    assert (await _rpc(server, "jobs"))["result"] == {"jobs": []}


@pytest.mark.parametrize("limits", [{"allowed_agents": ["build"]},
                                    {"permission_ceiling": "readonly"}])
@pytest.mark.parametrize("params,code", [
    ({"workspace": "/tmp/other"}, "serve.launch_override_refused"),
    ({"mcp_config": "/tmp/mcp.yaml"}, "serve.launch_override_refused"),
    ({"workspace_kind": "docker"}, "serve.launch_override_refused"),
    ({"docker_host": "tcp://other:2375"}, "serve.launch_override_refused"),
    ({"docker_image": "other/image"}, "serve.launch_override_refused"),
    ({"agents_dir": "/tmp/agents"}, "serve.launch_override_refused"),
    ({"agent_file": "x.yaml"}, "agent.inline_over_http"),
    ({"agent_spec": {}}, "agent.inline_over_http"),
    ({"definition": {}}, "agent.inline_over_http"),
])
async def test_restricted_server_codes_launch_overrides_separately(
        tmp_path, monkeypatch, limits, params, code):
    """#657: a launch override is not an inline definition."""
    monkeypatch.setenv("GARUDA_SESSIONS_DIR", str(tmp_path / "sessions"))
    srv = JsonRpcServer(ServerConfig(token=None, workspace=str(tmp_path), **limits))

    async def fake_execute(params, events: EventStore):
        raise AssertionError("a refused request was executed")

    monkeypatch.setattr(srv, "_execute", fake_execute)
    response = await _rpc(srv, "submit", {"task": "x", **params})
    error = response["error"]
    assert error["code"] == INVALID_PARAMS_CODE
    assert error["data"] == {"code": code}
    assert error["message"].startswith(f"{code}: ")
    assert srv._jobs().list() == []


async def test_submit_refuses_a_workspace_file(server, tmp_path):
    (tmp_path / "f").write_text("x")
    response = await _rpc(server, "submit", {"task": "x", "workspace": str(tmp_path / "f")})
    assert response["error"]["data"] == {"code": "workspace.not_directory"}


async def test_run_refuses_the_same_inputs(server, monkeypatch):
    import garuda.interfaces.server as server_module

    async def prepare(*args, **kwargs):
        raise AssertionError("activation reached")

    monkeypatch.setattr(server_module, "prepare_agent_run", prepare)
    plain = JsonRpcServer(ServerConfig(token=None, workspace=server._config.workspace))
    response = await _rpc(plain, "run", {"task": "x", "mode": "bogus"})
    assert response["error"]["code"] == INVALID_PARAMS_CODE
    assert response["error"]["data"] == {"code": "mode.invalid"}


@pytest.mark.parametrize("field,value", [("mcp_config", 5), ("docker_image", 7),
                                         ("docker_host", []), ("agents_dir", 5)])
async def test_run_refuses_wrong_typed_launch_fields(server, monkeypatch, field, value):
    """#1091: `run` vets launch-field types too, with a typed message."""
    import garuda.interfaces.server as server_module

    async def prepare(*args, **kwargs):
        raise AssertionError("activation reached")

    monkeypatch.setattr(server_module, "prepare_agent_run", prepare)
    plain = JsonRpcServer(ServerConfig(token=None, workspace=server._config.workspace))
    response = await _rpc(plain, "run", {"task": "x", field: value})
    error = response["error"]
    assert error["code"] == INVALID_PARAMS_CODE
    assert error["data"] == {"code": "params.invalid"}
    assert error["message"].startswith(f"params.invalid: params.{field} must be")
    assert "PathLike" not in error["message"]


async def test_launch_fields_set_to_null_are_still_accepted(server):
    params = {"task": "x", "mcp_config": None, "docker_host": None, "agents_dir": None,
              "docker_image": "ubuntu:22.04"}
    assert server._vet(params)["task"] == "x"


async def test_sessions_skips_a_malformed_record_and_reports_it(server, tmp_path):
    """#1091: one damaged meta.json never fails the whole `sessions` call."""
    from garuda.core.sessions import SessionStore

    store = SessionStore()
    clean = await _rpc(server, "sessions")
    assert clean["result"]["unreadable_sessions"] == {"count": 0, "ids": []}
    store.begin(session_id="good1", task="t", model="script/test", agent="build",
                workspace=str(tmp_path))
    bad = tmp_path / "sessions" / "bad1"
    bad.mkdir(parents=True)
    (bad / "meta.json").write_text("[]")
    response = await _rpc(server, "sessions")
    assert "error" not in response
    result = response["result"]
    assert [row["session_id"] for row in result["sessions"]] == ["good1"]
    assert result["unreadable_sessions"] == {"count": 1, "ids": ["bad1"]}


async def test_valid_submit_is_still_queued(server):
    response = await _rpc(server, "submit", {"task": "do it", "mode": "readonly",
                                             "model": "script/x"})
    job_id = response["result"]["job_id"]
    await server._jobs().get(job_id)._task
    assert server.executed and server.executed[0]["task"] == "do it"
    jobs = (await _rpc(server, "jobs"))["result"]["jobs"]
    assert [j["task"] for j in jobs] == ["do it"]


async def test_jobs_survives_an_already_stored_non_string_task(server):
    async def work(job):
        return AgentResult(success=True, final_message="", messages=[], turns=0)

    job = server._jobs().submit(work, task=5, events=EventStore())
    await job._task
    listing = await _rpc(server, "jobs")
    assert listing["result"]["jobs"][0]["task"] == "5"


async def test_unknown_method_and_bad_params_use_spec_codes(server):
    assert (await _rpc(server, "nope"))["error"]["code"] == METHOD_NOT_FOUND_CODE
    bad_limit = await _rpc(server, "sessions", {"limit": "abc"})
    assert bad_limit["error"]["code"] == INVALID_PARAMS_CODE
    assert "invalid literal" not in bad_limit["error"]["message"]
    not_object = await _rpc(server, "submit", ["x"])
    assert not_object["error"]["code"] == INVALID_PARAMS_CODE


async def test_a_notification_gets_no_response(server):
    assert await server.handle({"jsonrpc": "2.0", "method": "health"}) is None
    # A failing notification is silent too, and a null id is still a request.
    assert await server.handle({"jsonrpc": "2.0", "method": "submit",
                                "params": {"task": 5}}) is None
    reply = await server.handle({"jsonrpc": "2.0", "id": None, "method": "health"})
    assert reply["result"]["status"] == "ok"


async def test_an_unauthorized_notification_is_still_refused():
    server = JsonRpcServer(ServerConfig(token="sekrit"))
    response = await server.handle({"jsonrpc": "2.0", "method": "health"})
    assert response["error"]["code"] == UNAUTHORIZED_CODE


async def test_http_notification_returns_204_without_a_body():
    server = JsonRpcServer(ServerConfig(token="sekrit"))
    chunks = []

    class Writer:
        def write(self, data):
            chunks.append(data)

        async def drain(self):
            pass

        def close(self):
            pass

        async def wait_closed(self):
            pass

    body = json.dumps({"jsonrpc": "2.0", "method": "health"}).encode()
    reader = asyncio.StreamReader()
    reader.feed_data(b"POST / HTTP/1.1\r\nAuthorization: Bearer sekrit\r\n"
                     + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    await asyncio.wait_for(server._connection_handler(reader, Writer()), 2)
    data = b"".join(chunks)
    assert data.startswith(b"HTTP/1.1 204 ")
    assert data.endswith(b"\r\n\r\n")


async def test_a_malformed_agent_name_carries_its_code_once(server):
    error = (await _rpc(server, "submit", {"task": "x", "agent": "../x"}))["error"]
    assert error["message"].count("agent.invalid_name") == 1


@pytest.mark.parametrize("method,params", [
    ("status", {"job_id": [1]}),
    ("status", {"job_id": {}}),
    ("status", {"job_id": 5}),
    ("status", {}),
    ("result", {"job_id": [1]}),
    ("cancel", {"job_id": {"a": 1}}),
    ("events", {"job_id": [1]}),
    ("runtime_inspect", {"runtime": [1]}),
    ("runtime_inspect", {}),
    ("list_agents", {"agents_dir": 5}),
])
async def test_a_wrongly_typed_param_is_invalid_params_not_a_server_error(server, method, params):
    """A list or number where a string belongs used to reach a dict lookup or
    pathlib and come back as -32000 with Python's wording ("unhashable type")."""
    error = (await _rpc(server, method, params))["error"]
    assert error["code"] == INVALID_PARAMS_CODE
    assert error["data"] == {"code": "params.invalid"}
    assert "unhashable" not in error["message"]
    assert "Traceback" not in error["message"]
