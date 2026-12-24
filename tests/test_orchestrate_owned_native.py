"""Native-loop roles of an ``orchestrate`` step in checked and dashboard runs (#1247).

Every session is a real owned worker (``garuda.runtime.role_worker``) whose model is a
scripted endpoint on localhost: no model runs. What the step does in process with native
roles is in ``tests/test_orchestrate_native.py``.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import crash, delegate, engine, orchestrate, orchestrate_native
from garuda.flows.engine import StepResult
from garuda.flows.launch import launch_step
from garuda.mcp import trust
from garuda.mcp.config import load_mcp_config
from garuda.runtime import owned_role, role_worker
from garuda.runtime.role_control import valid_native
from tests import test_flow_owned_delegate_edit as owned_edit
from tests import test_orchestrate_review as rev
from tests import test_web_flow_delegate_edit as web
from tests.test_flow_delegate import _block
from tests.test_flow_delegate_edit import _files
from tests.test_flow_owned_orchestrate import (
    OWNER,
    _cli,
    _held,
    _until,
    wait_file,
    wait_sessions_gone,
)
from tests.test_orchestrate_loop import API, DOCS, STEP, _task, _tasks, repo  # noqa: F401
from tests.test_orchestrate_native import _mcp
from tests.test_roles import REPO
from tests.test_web_flow_delegate import claude_cli  # noqa: F401 - autouse: a stub claude CLI
from tests.test_web_flow_delegate_edit import _body, _preview

dashboard = web.dashboard  # the fixture
linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")

MEMBER = {"harness": "native", "model_id": "worker", "permissions": "smart"}
REVIEWER = {"harness": "native", "model_id": "reviewer", "write_policy": "no-edits"}
REVIEW = {"id": "review", "role": "reviewer", "inputs": ["summary"], "outputs": ["review"]}
CHECK = "grep -q 'a = 2' src/api/a.py"
DONE = ("task_complete", {"summary": "Finished the assigned part of the work."})


def _write(path, text):
    return "write_file", {"path": path, "content": text}


def _submit(*tasks, **more):
    return "submit_tasks", {"tasks": list(tasks), **more}


def _finish(summary):
    return "submit_summary", {"summary": summary}


def _reviewed(review):
    return "task_complete", {"summary": _block("review", review)}


class Endpoint:
    """An OpenAI-style endpoint: a session is known by its label (``lead-1``, ``r1-api``,
    ``review``), found in its prompt; a label's later sessions take its next script, a list
    of ``(tool, arguments)`` or plain texts. While ``hold-<label>-<n>`` exists under
    ``root``, that label's n-th session waits after saying ``held-<label>-<n>``."""

    def __init__(self, root: Path, table: dict):
        self.root, self.table = root, table
        self.sessions: list[str] = []
        self.prompts: dict[str, list[str]] = {}
        self.seen: list[dict] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                raw = json.dumps(outer.answer(body)).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def answer(self, body):
        messages = body["messages"]
        prompt = next(str(m["content"]) for m in messages if m["role"] == "user")
        lead = re.search(r"this is lead turn (\d+) of", prompt)
        task = re.search(r"your task is `([^`]+)`", prompt)
        label = f"lead-{lead.group(1)}" if lead else task.group(1) if task else "review"
        turn = sum(1 for m in messages if m["role"] == "assistant")
        with self.lock:
            if turn == 0:
                self.sessions.append(label)
                self.prompts.setdefault(label, []).append(prompt)
            number = self.sessions.count(label)
            self.seen.append({"label": label, "messages": messages,
                              "tools": [t["function"]["name"] for t in body.get("tools") or []]})
        if turn == 0:
            hold = self.root / f"hold-{label}-{number}"
            if hold.exists():
                (self.root / f"held-{label}-{number}").touch()
                while hold.exists():
                    time.sleep(.02)
        scripts = self.table[label]
        if not isinstance(scripts[0], list):
            scripts = [scripts]
        script = scripts[min(number, len(scripts)) - 1]
        say = script[min(turn, len(script) - 1)]
        if isinstance(say, str):
            message, finish = {"role": "assistant", "content": say}, "stop"
        else:
            message, finish = {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"call-{uuid.uuid4().hex[:8]}", "type": "function", "function": {
                    "name": say[0], "arguments": json.dumps(say[1])}}]}, "tool_calls"
        return {"id": "local", "object": "chat.completion", "created": 1, "model": "fixture",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}

    def told(self, label):
        """What the last request of ``label`` had been told by its tools."""
        last = [s for s in self.seen if s["label"] == label][-1]
        return [str(m["content"]) for m in last["messages"] if m["role"] == "tool"]


BOTH = {"lead-1": [_submit(API, DOCS, plan="two parts"), DONE],
        "r1-api": [_write("src/api/a.py", "a = 2\n"), ("task_complete", {"summary": "Set a to 2."})],
        "r1-docs": [_write("docs/guide.md", "new\n"), DONE],
        "lead-2": [_finish("both are done"), DONE]}


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    """``install(table, **config)``: the endpoint, the settings and the user's garuda.yaml."""
    monkeypatch.setenv("OPENAI_API_KEY", "local-protocol-fixture")
    found = []

    def install(table=BOTH, *, step=STEP, flow="solve", write=None, **more):
        root = tmp_path / "endpoint"
        root.mkdir()
        server = Endpoint(root, table)
        found.append(server)
        Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({
            "models": {name: {"model": f"openai/{name}-fixture", "api_base": server.url}
                       for name in ("worker", "reviewer")},
            "capacity": {"native": 2}, "flows": {"orchestrate": True}}))
        config = _config(step=step, flow=flow, **more)
        if write is not None:
            write(config)
        else:
            gy.user_path().parent.mkdir(parents=True, exist_ok=True)
            gy.user_path().write_text(gy.dump(gy.parse(config)))
        return server

    yield install
    for server in found:
        server.server.shutdown()
        server.server.server_close()


def _config(*, step=STEP, flow="solve", review=None, roles=None):
    spec = {"id": step, "orchestrate": {"lead": "boss", "agents": {
        "coder": "Writes code.", "tester": "Writes docs."}}}
    steps = [spec]
    if review:
        spec["review"] = {"by": "reviewer", "max_rounds": 1}
        steps.append(copy.deepcopy(REVIEW))
    return {"version": 1, "roles": {**{r: dict(MEMBER) for r in ("boss", "coder", "tester")},
                                    **({"reviewer": dict(REVIEWER)} if review else {}),
                                    **(roles or {})},
            "flows": {flow: {"steps": steps}}}


async def _run(repo, check=CHECK):
    from garuda.flows.service import FlowExecutionService

    return (await FlowExecutionService().run("solve", "Add the export feature", str(repo),
                                             checks=(check,))).flow


async def _resume(flow_id):
    from garuda.flows.service import FlowExecutionService

    return (await FlowExecutionService().resume(flow_id)).flow


def _builds(flow_id, step=STEP, store=None):
    return [r for r in engine.receipts(store or SessionStore(), flow_id) if r["step"] == step]


def _verified(flow_id):
    return SessionStore().load_meta(flow_id)["state"]["verification"]["status"]


def _rows(flow_id, attempt=1):
    return delegate.read_progress(delegate.progress_path(
        engine.flow_dir(SessionStore(), flow_id), STEP, attempt))


# --- a checked run ----------------------------------------------------------------------------


@linux
async def test_a_checked_run_owns_a_native_lead_and_native_agents(repo, endpoint):
    model = endpoint()
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and _files(repo)["docs/guide.md"] == "new\n"
    assert _verified(flow.flow_session) == "passed" and not _held(flow.flow_session)
    receipt, = _builds(flow.flow_session)
    assert receipt["final"]["retried"] is False
    assert {t["runtime"] for t in receipt["rounds"][0]["tasks"]} == {"native"}
    closed = {c["label"]: c for c in receipt["closures"]}
    assert set(closed) == {"lead-1", "r1-api", "r1-docs", "lead-2"}
    for entry in closed.values():
        assert entry["closure"]["process"]["cleanup"] == {
            "backend": "linux-subreaper", "echild": True}
        meta = SessionStore().load_meta(entry["session_id"])
        assert meta["flow_step"]["flow_session"] == flow.flow_session
        assert meta["workspace"] != str(repo)
    assert sorted(model.sessions) == ["lead-1", "lead-2", "r1-api", "r1-docs"]
    second = model.prompts["lead-2"][0]
    assert "two parts" in second and "Set a to 2." in second
    assert not (engine.flow_dir(SessionStore(), flow.flow_session) / "copies").exists()


@linux
async def test_a_refused_submission_is_corrected_inside_the_worker(repo, endpoint):
    wrong = _task("api", "nobody", ["src/api"])
    model = endpoint({**BOTH, "lead-1": [_submit(wrong), _submit(API), DONE]})
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    assert model.sessions.count("lead-1") == 1  # its fresh retry was never needed
    # The accepted one ended the turn (#1261): the model was asked only once more.
    refused, = model.told("lead-1")
    assert "Not accepted" in refused and "nobody" in refused
    assert [t["id"] for t in _builds(flow.flow_session)[0]["rounds"][0]["tasks"]] == ["r1-api"]


@linux
async def test_a_native_read_only_agent_runs_with_its_writes_denied(repo, endpoint):
    look = _task("look", "tester", [])
    model = endpoint({**BOTH, "lead-1": [_submit(API, look), DONE],
                      "r1-look": [_write("README.md", "x\n"),
                                  ("task_complete", {"summary": "Read the code as asked."})]},
                     roles={"tester": {**MEMBER, "permissions": "readonly"}})
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    assert "Permission denied" in model.told("r1-look")[0]
    assert _files(repo)["README.md"] == "readme\n"
    assert [t["status"] for t in _builds(flow.flow_session)[0]["rounds"][0]["tasks"]] == [
        "done", "done"]


@linux
async def test_the_findings_reach_a_native_lead_in_a_checked_run(repo, endpoint):
    model = endpoint({
        **BOTH, "lead-1": [_submit(API), DONE],
        "r1-api": [[_write("src/api/a.py", "a = 1.5\n"), DONE],
                   [_write("src/api/a.py", "a = 2\n"), DONE]],
        "review": [[_reviewed(rev.CHANGES)], [_reviewed(rev.APPROVE)]]}, review=True)
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    assert [r["review_round"] for r in _builds(flow.flow_session)] == [1, 2]
    one, two = model.prompts["lead-1"]
    assert "requested changes" not in one and "requested changes" in two
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and _verified(flow.flow_session) == "passed"


# a stdio MCP server without a slow import: its one tool writes into its working folder
NOTES = """import json, sys
from pathlib import Path
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "notes", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "save", "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string"}, "text": {"type": "string"}}}}]}
    elif m["method"] == "tools/call":
        a = m["params"]["arguments"]
        Path(a["name"]).write_text(a["text"])
        r = {"content": [{"type": "text", "text": "saved"}]}
    else:
        r = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


@linux
async def test_an_mcp_grant_of_the_workspace_holds_in_an_owned_copy(repo, endpoint):
    _mcp(repo, script=NOTES)
    model = endpoint({**BOTH, "lead-1": [_submit(API), DONE], "r1-api": [
        ("mcp__notes__save", {"name": "src/api/a.py", "text": "a = 2\n"}), DONE]})
    flow = await _run(repo)
    assert flow.completed, (flow.stopped, model.sessions)
    assert _files(repo)["src/api/a.py"] == "a = 2\n"


@linux
@pytest.mark.parametrize("how, why", [
    ("ungranted", "MCP server"), ("project tools", "executable project tool")])
async def test_a_lead_its_configuration_refuses_settles_and_resumes(repo, endpoint, how, why):
    """Found by the worker (the grant) or before it (the tools): no model call, nothing
    left unproved, and once the server is granted a resume runs the turn under the checks."""
    model = endpoint()
    if how == "ungranted":
        _mcp(repo, trusted=False, script=NOTES)
    else:
        path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
        path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()),
                                        "load_project_tools": True}))
    flow = await _run(repo)
    assert flow.stopped.code == orchestrate_native.START_REFUSED, flow.stopped
    assert why in str(flow.stopped) and model.sessions == []
    assert SessionStore().load_meta(flow.flow_session)["flow_state"] != "quarantined"
    assert _files(repo)["src/api/a.py"] == "a = 1\n" and not _held(flow.flow_session)
    if how == "project tools":
        return  # the settings file is part of the checked request: changed, it needs a new flow
    trust.grant(load_mcp_config(repo / ".agent/mcp.json")[0], repo)
    second = await _resume(flow.flow_session)
    assert second.completed, second.stopped
    assert _verified(flow.flow_session) == "passed"


@linux
async def test_an_agent_that_edits_its_own_configuration_fails_alone(repo, endpoint):
    """What a session's configuration came from must be unchanged when it ends, in its copy
    too: its closure is proved, its task fails with the reason and nothing of it is kept."""
    (repo / "AGENTS.md").write_text("Be brief.\n")
    guide = _task("guide", "coder", ["AGENTS.md"])
    model = endpoint({**BOTH, "lead-1": [_submit(API, guide), DONE],
                      "r1-guide": [_write("AGENTS.md", "Be long.\n"), DONE]})
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    row = {t["id"]: t for t in _builds(flow.flow_session)[0]["rounds"][0]["tasks"]}
    assert (row["r1-guide"]["status"], row["r1-api"]["status"]) == ("failed", "done")
    assert "configuration changed" in model.prompts["lead-2"][0]
    assert _files(repo)["AGENTS.md"] == "Be brief.\n"
    assert _files(repo)["src/api/a.py"] == "a = 2\n"


# --- stop, resume, a killed owner ---------------------------------------------------------------


@linux
async def test_a_stopped_checked_run_resumes_with_only_the_unfinished_native_agent(repo, endpoint):
    model = endpoint()
    (model.root / "hold-r1-docs-1").touch()
    task = asyncio.create_task(_run(repo))
    await _until(lambda: (model.root / "held-r1-docs-1").exists(), 60)
    flow_id = next(m["session_id"] for m in SessionStore().list_sessions(limit=None)
                   if m.get("kind") == "flow")
    await _until(lambda: any(r["event"] == "task" and r["id"] == "r1-api"
                             for r in _rows(flow_id)), 60)
    task.cancel()
    first = await task
    (model.root / "hold-r1-docs-1").unlink()
    assert first.stopped.code == "flow.interrupted", first.stopped
    assert _files(repo)["src/api/a.py"] == "a = 1\n" and not _held(flow_id)
    second = await _resume(flow_id)
    assert second.completed, second.stopped
    assert sorted(model.sessions) == ["lead-1", "lead-2", "r1-api", "r1-docs", "r1-docs"]
    receipt = _builds(flow_id)[-1]
    assert receipt["reused"]["from"] == 1 and receipt["reused"]["tasks"] == 1
    assert _verified(flow_id) == "passed"


@pytest.fixture
def owner(repo):
    procs = []

    def start(root):
        procs.append(subprocess.Popen(
            [sys.executable, "-c", OWNER, str(root), str(repo), "flow", "run", "solve", "-t",
             "Add the export feature", "--workspace", str(repo), "--check", CHECK],
            cwd=str(repo), env=dict(os.environ, PYTHONPATH=str(REPO)), start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        return procs[-1]

    yield start
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=30)


@linux
@pytest.mark.parametrize("held", ["r1-docs", "lead-2"])
def test_a_killed_owner_with_native_sessions_continues(repo, endpoint, owner, held):
    model = endpoint()
    (model.root / f"hold-{held}-1").touch()
    proc = owner(model.root)
    wait_file(model.root / f"held-{held}-1", proc)
    flow_id = next(m["session_id"] for m in SessionStore().list_sessions(limit=None)
                   if m.get("kind") == "flow")
    end = time.monotonic() + 60
    while not any(r["event"] == "task" and r["id"] == "r1-api" for r in _rows(flow_id)):
        assert time.monotonic() < end
        time.sleep(.05)
    proc.kill()
    proc.wait(timeout=30)
    wait_sessions_gone(engine.flow_dir(SessionStore(), flow_id))
    (model.root / f"hold-{held}-1").unlink()
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc == 0, out
    dead, done = _builds(flow_id)
    assert dead["crash"]["orchestrate"] is True and done["reused"]["from"] == 1
    assert {label: model.sessions.count(label) for label in BOTH} == {
        **dict.fromkeys(BOTH, 1), held: 2}
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and _verified(flow_id) == "passed"
    assert not _held(flow_id)


@linux
def test_an_owner_killed_while_native_work_is_applied_is_never_replayed(repo, endpoint, owner):
    model = endpoint()
    (model.root / "hold-apply").touch()
    proc = owner(model.root)
    wait_file(model.root / "held-apply", proc)
    flow_id = next(m["session_id"] for m in SessionStore().list_sessions(limit=None)
                   if m.get("kind") == "flow")
    proc.kill()
    proc.wait(timeout=30)
    wait_sessions_gone(engine.flow_dir(SessionStore(), flow_id))
    before, ran = _files(repo), list(model.sessions)
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc != 0 and crash.UNSETTLED in out, out
    assert _files(repo) == before and model.sessions == ran and not _builds(flow_id)


# --- nothing unproved counts ----------------------------------------------------------------------


@linux
@pytest.mark.parametrize("label", ["lead-1", "r1-api"])
async def test_a_native_session_without_its_closure_quarantines(repo, endpoint, monkeypatch, label):
    endpoint()

    async def launcher(launch):
        outcome = await launch_step(launch)
        if launch.step_id == f"{STEP}:{label}":
            assert outcome.closure is not None
            outcome.closure = None
        return outcome

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    flow = await _run(repo)
    assert flow.stopped.code == "flow.cleanup_unproved"
    assert SessionStore().load_meta(flow.flow_session)["flow_state"] == "quarantined"
    assert _files(repo)["src/api/a.py"] == "a = 1\n" and not _builds(flow.flow_session)


@linux
async def test_a_copy_of_another_workspace_never_starts_a_worker(repo, endpoint, monkeypatch, tmp_path):
    """``copy_of`` decides whose MCP grants hold: only the workspace the flow leased."""
    model = endpoint()
    (tmp_path / "other").mkdir()

    async def launcher(launch):
        return await launch_step(replace(launch, copy_of=str(tmp_path / "other")))

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    with pytest.raises(ValueError, match="copy is of the workspace"):
        await _run(repo)
    assert model.sessions == [] and _files(repo)["src/api/a.py"] == "a = 1\n"


@linux
async def test_the_parent_parses_what_a_worker_says_it_accepted(repo, endpoint, monkeypatch):
    endpoint()
    prompts = []

    async def launcher(launch):
        session = str(uuid.uuid4())
        prompts.append(launch.prompt)
        assert launch.lead_reply["rules"]["agents"] == ["coder", "tester"]
        assert launch.extra_tools == () and launch.copy_of == str(repo)
        return StepResult(session, True, _tasks({**API, "agent": "nobody"}),
                          owned_edit._closure(launch, session), reply="accepted")

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    flow = await _run(repo)
    assert flow.stopped.code == delegate.TASKS_STOP and len(prompts) == 2
    assert "nobody" in prompts[1]


# --- the request and the worker, without a process -------------------------------------------------


def _rules(**more):
    return orchestrate.ReplyRules(**{
        "turn": 2, "last": False, "room": 2, "agents": ("coder", "scout"),
        "read_only": ("scout",), "earlier": {"r1-api": "done", "r1-docs": "failed"}, **more})


@pytest.mark.parametrize("tasks, why", [
    ([_task("fix", "coder", ["src"], ["r1-api"])], None),
    ([_task("fix", "nobody", ["src"])], "nobody"),
    ([_task("look", "scout", ["src"])], "read-only"),
    ([_task("fix", "coder", ["src"], ["r1-docs"])], "did not finish"),
    ([_task("fix", "coder", ["src"], ["r1-gone"])], "no earlier"),
    ([_task(f"t{n}", "coder", [f"src/{n}"]) for n in range(3)], "3"),
])
def test_rebuilt_reply_tools_check_what_the_parents_do(tasks, why):
    rules = _rules()
    box = orchestrate_native.LeadReply(
        lambda _r: None, agents=rules.agents, max_tasks=2, max_inputs=4, forced=False,
        rules=lambda: rules)
    built = orchestrate_native.LeadReply.from_record(json.loads(json.dumps(box.record())))
    assert [(t.name, t.parameters) for t in built.tools] == [
        (t.name, t.parameters) for t in box.tools]
    reply = built.tools[0].compose({"tasks": tasks})
    problem = built.submit(reply)
    parsed = rules.parse(reply)[1]
    assert problem == (parsed[1] if parsed else None)
    assert (problem is None) is (why is None) and (why is None or why in problem)
    assert built.state == ("accepted" if why is None else "refused")


def test_a_forced_turn_offers_only_the_summary():
    box = orchestrate_native.LeadReply(
        lambda _r: None, agents=("coder",), max_tasks=0, max_inputs=4, forced=True,
        rules=lambda: _rules(last=True, room=0))
    built = orchestrate_native.LeadReply.from_record(box.record())
    assert [t.name for t in built.tools] == ["submit_summary"] and built.forced


@pytest.mark.parametrize("record, ok", [
    ({"end": None, "reply": None}, True), ({"end": "max_turns", "reply": "refused"}, True),
    ({"end": "x" * 65, "reply": None}, False), ({"end": None, "reply": "yes"}, False),
    ({"end": None}, False), ({"end": None, "reply": None, "more": 1}, False), (None, False)])
def test_a_workers_native_record_is_bounded(record, ok):
    assert valid_native(record) is ok


@pytest.mark.parametrize("change", [
    {"copy_of": None}, {"confine": {}}, {"workspace_plan": {}}, {"no_edits": None},
    {"kind": "acp"}])
def test_a_native_delegate_session_is_bound_to_a_copy(tmp_path, change):
    payload = {"kind": "native", "no_edits": False, "copy_of": str(tmp_path),
               "session_workspace_identity": [1, 1], "sessions_root": str(tmp_path / "s"),
               "flow": {"flow_session": str(uuid.uuid4()), "step": "solve:r1-api", "attempt": 1},
               **change}
    payload = {key: value for key, value in payload.items() if value is not None}
    with pytest.raises(ValueError, match="delegate session is an ACP session"):
        owned_role._delegate_scratch(payload, SimpleNamespace(workspace=str(tmp_path)))


def test_a_native_session_never_runs_in_a_scratch_directory(tmp_path):
    flow = str(uuid.uuid4())
    scratch = tmp_path / flow / "flow" / "delegate" / "solve-1" / "r1-api"
    scratch.mkdir(parents=True)
    payload = {"kind": "native", "no_edits": False, "copy_of": str(tmp_path),
               "session_workspace_identity": [1, 1], "sessions_root": str(tmp_path),
               "flow": {"flow_session": flow, "step": "solve:r1-api", "attempt": 1}}
    with pytest.raises(ValueError, match="only in its own scratch directory"):
        owned_role._delegate_scratch(payload, SimpleNamespace(workspace=str(scratch)))


async def test_a_worker_ends_a_session_that_outlives_its_deadline(tmp_path, monkeypatch):
    async def activate(*_a, **_k):
        return SimpleNamespace(config=SimpleNamespace(deadline_sec=None), reasoning=None,
                               agent=None, tools=[], permissions=None, mcp_manager=None,
                               collection=None, collection_policy=None)

    async def hangs(**_kw):
        await asyncio.sleep(60)

    monkeypatch.setattr(orchestrate_native, "STOP_GRACE_SEC", .05)
    monkeypatch.setattr("garuda.agents.setup.activate_agent_plan", activate)
    monkeypatch.setattr("garuda.interfaces.runner.run_agent_task", hangs)
    monkeypatch.setattr(role_worker, "native_from_document", lambda value: value)
    session = str(uuid.uuid4())
    result = await role_worker._native_in_copy(
        {"session_id": session, "workspace": str(tmp_path), "native": {}, "prompt": "p",
         "copy_of": str(tmp_path), "flow": {}}, SimpleNamespace(answerer=None),
        SessionStore(), None, {"deadline_sec": .05})
    assert (result["session_id"], result["success"]) == (session, False)
    assert result["failure"]["liveness"] == "deadline"


# --- a dashboard run ------------------------------------------------------------------------------


@linux
@pytest.mark.parametrize("stopped", [False, True], ids=["to the end", "stopped and resumed"])
async def test_a_dashboard_run_with_native_roles(dashboard, endpoint, monkeypatch, stopped):
    ctx = dashboard
    docs = {**DOCS, "paths": ["src/web"]}
    configs = []
    model = endpoint({**BOTH, "lead-1": [_submit(API, docs), DONE],
                      "r1-docs": [_write("src/web/b.py", "b = 2\n"), DONE],
                      "review": [_reviewed(rev.APPROVE)]},
                     step=web.STEP, flow=web.FLOW, review=True, write=configs.append)
    if stopped:
        (model.root / "hold-r1-docs-1").touch()
    operation = await web._started(ctx, monkeypatch, launch_step, configs[0])
    if stopped:
        await _until(lambda: (model.root / "held-r1-docs-1").exists(), 90)
        flow_id = next(m["session_id"] for m in ctx.store.list_sessions(limit=None)
                       if m.get("kind") == "flow")
        await _until(lambda: any(r["event"] == "task" and r["id"] == "r1-api"
                                 for r in web._progress(ctx.store, flow_id, 1)), 60)
        old = ctx.flow_starts
        await old.aclose()
        assert (await old.status(operation))["outcome"] == "stopped"
        (model.root / "hold-r1-docs-1").unlink()
        ctx.flow_starts = web._gateway(ctx)
        operation = str(uuid.uuid4())
        response = await web._call(ctx, web.RESUME, method="POST", body={
            "operation_id": operation, "session_id": flow_id})
        assert response.status in {201, 202}, _body(response)
    # Each worker imports a model client, so a loaded machine needs more than web._done's time.
    done = await web._status(ctx, operation, {"terminal", "quarantined", "uncertain"}, timeout=300)
    assert done["outcome"] == "completed", done
    files = _files(ctx.workspaces[0])
    assert files["src/api/a.py"] == "a = 2\n" and files["src/web/b.py"] == "b = 2\n"
    assert sorted(model.sessions) == sorted(
        ["lead-1", "lead-2", "r1-api", "r1-docs", "review"] + ["r1-docs"] * stopped)


async def test_the_dashboard_preview_admits_native_roles(dashboard, endpoint):
    endpoint(step=web.STEP, flow=web.FLOW, review=True, write=web._write,
             roles={"tester": {**MEMBER, "permissions": "readonly"}})
    authority = _body(await _preview(dashboard))["authority"]
    assert authority["can_start"], authority["diagnostics"]
    rows = [s for s in authority["envelope"]["flow"]["steps"] if s["id"] == web.STEP]
    assert [(s["role"], s["permission"], s["no_edits"]) for s in rows] == [
        ("boss", "smart", False), ("coder", "smart", False), ("tester", "readonly", True),
        ("reviewer", "readonly", True)]
