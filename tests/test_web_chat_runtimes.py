"""A dashboard chat on an external harness: the picker's Runtimes group and its start.

The Chat page's model picker offers, beside Garuda's own models, every ACP harness this
machine has configured, labelled with what the dashboard already knows (installed, logged
in, the models it can select, the permissions it can honour). The browser's choice is never
trusted: a start repeats every gate on the server and refuses with the CLI's typed codes
before any session, lease or harness process exists, and the chat itself is
``run_acp_task`` — the path ``garuda run --runtime`` takes.

No real harness runs here: ``claude`` and ``codex`` are ``garuda.acp.fake_agent`` behind
shims on PATH, and their login checks are scripts that print a fixed answer.
"""

import asyncio
import os
import shlex
import stat
import subprocess
import sys

import pytest

from garuda.core.sessions import SessionStore
from garuda.interfaces.web import DashboardConfig, build_context
from garuda.interfaces.web.live import ChatSpec, SpecError
from garuda.workspace.lease import LeaseStore
from tests.test_web_live_runs import PORT, TOKEN, call, payload_of

REPO = __import__("pathlib").Path(__file__).resolve().parents[1]


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def _script(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _fake_agent(bin_dir, name, version, *extra):
    _script(bin_dir / name,
            f"PYTHONPATH={shlex.quote(str(REPO))} exec {shlex.quote(sys.executable)} "
            "-m garuda.acp.fake_agent --profile config-options "
            "--extra-modes default,acceptEdits --initial-mode acceptEdits "
            f"--agent-info '{{\"version\": \"{version}\"}}' " + " ".join(extra) + ' "$@"')


@pytest.fixture
def harnesses(tmp_path, monkeypatch):
    """`claude` (fake agent 0.110.1, logged in), `codex` (logged out) and `opencode` (not
    installed), as trusted global runtimes. Returns a function that rewrites the shims."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_agent(bin_dir, "claude-fake", "0.110.1")
    _fake_agent(bin_dir, "codex-fake", "2.9.0")
    _script(bin_dir / "claude-status", "echo '{\"loggedIn\": true}'")
    _script(bin_dir / "codex-status", "echo 'Not logged in'")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    settings = tmp_path / "settings" / "settings.yaml"
    settings.parent.mkdir()

    def write(extra=""):
        settings.write_text(
            "runtimes:\n"
            "  - {runtime_id: claude, kind: acp, command: [claude-fake], version: '0.110.1', "
            "setup: shim, auth_probe: {argv: [claude-status], "
            "authenticated_pattern: '\"loggedIn\":\\s*true', "
            "unauthenticated_pattern: '\"loggedIn\":\\s*false'}}\n"
            "  - {runtime_id: codex, kind: acp, command: [codex-fake], version: '2.9.0', "
            "setup: shim, auth_probe: {argv: [codex-status], "
            "authenticated_pattern: 'Logged in using', unauthenticated_pattern: 'Not logged in'}}\n"
            "  - {runtime_id: opencode, kind: acp, command: [opencode-missing], version: '1', "
            "setup: Install OpenCode.}\n" + extra)

    write()
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    return {"bin": bin_dir, "settings": settings, "write": write}


@pytest.fixture
async def dashboard(tmp_path, harnesses):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _git(workspace, "init", "-q")
    (workspace / "a.txt").write_text("a\n")
    _git(workspace, "add", ".")
    _git(workspace, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    ctx = build_context(DashboardConfig(
        port=PORT, token=TOKEN, allow_run=True, sessions_dir=tmp_path / "sessions",
        workspaces=(workspace,), open_browser=False), loop=asyncio.get_running_loop())
    try:
        yield ctx
    finally:
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()


def _rows(payload):
    return {row["runtime_id"]: row for row in payload["runtimes"]}


async def _until(check, timeout=60.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await check()
        if value:
            return value
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.1)


async def _transcript(ctx, chat_id):
    response = await call(ctx, f"/api/chat/{chat_id}/transcript", query="offset=0")
    assert response.status == 200, response.body
    return payload_of(response)["events"]


# --- the picker's Runtimes group ------------------------------------------------------


async def test_the_runtimes_group_lists_ready_logged_out_and_missing_harnesses(dashboard):
    from garuda.acp.login_probe import probe_login
    from garuda.interfaces.web.runtimes import registry_from_context

    # The recorded login check every page shows (the Providers Refresh records it).
    for manifest in registry_from_context({}, str(dashboard.workspace)).manifests:
        if manifest.runtime_id in ("claude", "codex"):
            probe_login(manifest, cache_ttl=0)
    response = await call(dashboard, "/api/chat/runtimes")
    assert response.status == 200, response.body
    payload = payload_of(response)
    rows = _rows(payload)
    claude, codex, opencode = rows["claude"], rows["codex"], rows["opencode"]

    assert claude["ready"] and claude["installed"] and claude["name"] == "Claude Code"
    assert claude["login"]["state"] == "authenticated" and claude["login"]["words"] == "logged in"
    assert claude["login"]["checked_at"]  # the recorded reading, with its time
    assert claude["version"] == "0.110.1" and claude["choosable"] is True

    assert not codex["ready"] and codex["installed"]
    assert codex["code"] == "harness.logged_out" and "logged out" in codex["reason"]
    assert not opencode["ready"] and opencode["code"] == "harness.cli_missing"
    assert not opencode["installed"] and opencode["reason"] == "not installed (`opencode-missing` not found)"
    # Ready first, then installed, so the picker's order is the useful one.
    order = [row["runtime_id"] for row in payload["runtimes"]]
    assert order.index("claude") < order.index("codex") < order.index("opencode")

    # Permissions: the ceiling (smart) caps the list; readonly needs a confinement image.
    modes = {entry["mode"]: entry["reason"] for entry in claude["permission_modes"]}
    assert set(modes) == {"readonly", "smart"} and payload["max_permission"] == "smart"
    assert modes["smart"] is None and "confinement" in modes["readonly"]


async def test_models_come_from_what_the_agent_offered_and_the_user_config(dashboard, harnesses):
    store = dashboard.store
    store.begin("old-claude", task="t", model="acp:claude/fake-small", agent="claude",
                workspace=str(dashboard.workspace))
    store.update_meta("old-claude", {"acp_session": {"config_options": [
        {"id": "model", "category": "model", "current": "fake-small",
         "values": ["fake-small", "fake-mini", "bad model id"]},
        {"id": "effort", "values": ["low"]}]}})
    user_yaml = harnesses["settings"].parent / "garuda.yaml"
    user_yaml.write_text("version: 1\nroles:\n  reviewer: {harness: claude, model_id: fake-pro}\n")
    rows = _rows(payload_of(await call(dashboard, "/api/chat/runtimes")))
    assert rows["claude"]["models"] == ["fake-pro", "fake-small", "fake-mini"]

    # `allowed_models` restricts what is offered, as it restricts a role.
    user_yaml.write_text("version: 1\nharnesses:\n  claude: {allowed_models: [fake-mini]}\n")
    rows = _rows(payload_of(await call(dashboard, "/api/chat/runtimes")))
    assert rows["claude"]["models"] == ["fake-mini"]


async def test_an_unproven_adapter_offers_only_its_default_model(dashboard, harnesses):
    _fake_agent(harnesses["bin"], "claude-fake", "9.9.9")
    harnesses["write"]()
    text = harnesses["settings"].read_text().replace("version: '0.110.1'", "version: '9.9.9'")
    harnesses["settings"].write_text(text)
    rows = _rows(payload_of(await call(dashboard, "/api/chat/runtimes")))
    assert rows["claude"]["choosable"] is False and rows["claude"]["models"] == []
    assert "has not proved" in rows["claude"]["note"]
    started = await call(dashboard, "/api/chat", "POST",
                         body={"runtime": "claude", "model": "fake-mini"})
    assert started.status == 400
    assert payload_of(started)["error"]["code"] == "role.options_unproven"


async def test_a_read_only_dashboard_lists_no_runtimes_to_chat_on(tmp_path):
    from garuda.interfaces.web.routes import DashboardContext

    ctx = DashboardContext(port=PORT, token=TOKEN, store=SessionStore(root=tmp_path / "s"))
    response = await call(ctx, "/api/chat/runtimes")
    assert response.status == 503


# --- the server never trusts the picker -----------------------------------------------


@pytest.mark.parametrize("body, code", [
    ({"runtime": "codex"}, "harness.logged_out"),
    ({"runtime": "opencode"}, "harness.cli_missing"),
    ({"runtime": "nope"}, "harness.unknown"),
    ({"runtime": "claude", "permission_mode": "readonly"}, "workspace.readonly_unenforced"),
])
async def test_a_runtime_that_is_not_ready_is_refused_before_anything_exists(dashboard, body, code):
    before = dashboard.store.list_sessions(limit=None)
    response = await call(dashboard, "/api/chat", "POST", body=body)
    assert response.status == 400, response.body
    assert payload_of(response)["error"]["code"] == code
    assert dashboard.live.chats == {}
    assert dashboard.store.list_sessions(limit=None) == before
    assert LeaseStore().holders_of(dashboard.workspace) == []


async def test_a_disabled_runtime_is_refused(dashboard, harnesses):
    harnesses["write"]("disabled_runtimes: [claude]\n")
    response = await call(dashboard, "/api/chat", "POST", body={"runtime": "claude"})
    assert payload_of(response)["error"]["code"] == "harness.disabled"
    rows = _rows(payload_of(await call(dashboard, "/api/chat/runtimes")))
    assert rows["claude"]["ready"] is False and rows["claude"]["code"] == "harness.disabled"


async def test_the_authority_rules_are_unchanged_for_a_runtime(dashboard):
    # W2: a looser posture than the ceiling is refused, not clamped.
    response = await call(dashboard, "/api/chat", "POST",
                          body={"runtime": "claude", "permission_mode": "yolo"})
    assert response.status == 400 and "ceiling" in payload_of(response)["error"]["message"]
    # W1: an index, never a path.
    response = await call(dashboard, "/api/chat", "POST",
                          body={"runtime": "claude", "workspace": "/etc"})
    assert response.status == 400
    # W3: a dashboard confined to docker does not run a harness on the host.
    dashboard.live.workspace_kind = "docker"
    try:
        response = await call(dashboard, "/api/chat", "POST", body={"runtime": "claude"})
        assert payload_of(response)["error"]["code"] == "role.workspace_unsupported"
        rows = _rows(payload_of(await call(dashboard, "/api/chat/runtimes")))
        assert rows["claude"]["ready"] is False
    finally:
        dashboard.live.workspace_kind = "local"
    # Garuda's agent profiles and run modes do not apply to an external harness.
    response = await call(dashboard, "/api/chat", "POST",
                          body={"runtime": "claude", "agent": "build"})
    assert response.status == 400 and "own agent" in payload_of(response)["error"]["message"]
    assert dashboard.live.chats == {}


async def test_a_model_outside_allowed_models_is_refused(dashboard, harnesses):
    (harnesses["settings"].parent / "garuda.yaml").write_text(
        "version: 1\nharnesses:\n  claude: {allowed_models: [fake-small]}\n")
    response = await call(dashboard, "/api/chat", "POST",
                          body={"runtime": "claude", "model": "fake-mini"})
    assert payload_of(response)["error"]["code"] == "role.model_not_allowed"


def test_the_spec_keeps_runtime_ids_and_model_ids_to_tokens():
    assert ChatSpec.parse({"runtime": "claude", "model": "fake-mini"}).runtime == "claude"
    assert ChatSpec.parse({"runtime": "native"}).runtime is None
    for body in ({"runtime": "../bin/sh"}, {"runtime": "claude", "model": "a b"},
                 {"runtime": 3}, {"runtime": "claude", "model": "acp:codex"}):
        with pytest.raises(SpecError):
            ChatSpec.parse(body)


# --- a chat on a harness, end to end against the fake agent ---------------------------


async def test_a_chat_on_a_harness_takes_turns_in_one_session_and_settles_on_end(dashboard):
    started = await call(dashboard, "/api/chat", "POST",
                         body={"runtime": "claude", "model": "fake-mini"})
    assert started.status == 201, started.body
    chat = payload_of(started)
    assert chat["runtime"] == "claude" and chat["model"] == "acp:claude/fake-mini"
    assert chat["agent"] == "Claude Code" and chat["permission_mode"] == "smart"
    chat_id, session_id = chat["chat_id"], chat["session_id"]

    turn = await call(dashboard, f"/api/chat/{chat_id}/turn", "POST", body={"task": "hello"})
    assert turn.status == 202, turn.body

    async def replied(n):
        events = await _transcript(dashboard, chat_id)
        replies = [e for e in events if e["type"] == "model_response"]
        return events if len(replies) >= n else None

    events = await _until(lambda: replied(1))
    assert events[0] == {**events[0], "type": "user_message", "payload": {"content": "hello"}}
    assert "done: hello (model=fake-mini" in events[1]["payload"]["content"]
    # The workspace is leased for the chat's life, as a native chat's is.
    assert [h.session_id for h in LeaseStore().holders_of(dashboard.workspace)] == [session_id]

    await call(dashboard, f"/api/chat/{chat_id}/turn", "POST", body={"task": "again"})
    events = await _until(lambda: replied(2))
    assert "done: again" in [e for e in events if e["type"] == "model_response"][1]["payload"]["content"]
    info = payload_of(await call(dashboard, f"/api/chat/{chat_id}"))
    assert info["turns"] == 2 and info["busy"] is False and info["session_id"] == session_id

    meta = dashboard.store.load_meta(session_id)
    assert meta["model"] == "acp:claude/fake-mini" and meta["task"] == "hello"
    assert meta["acp_mode"]["mode"] == "acceptEdits"  # smart: the mode checked before the prompt

    closed = await call(dashboard, f"/api/chat/{chat_id}", "DELETE")
    assert closed.status == 200, closed.body
    meta = dashboard.store.load_meta(session_id)
    assert meta["status"] == "completed"
    assert LeaseStore().holders_of(dashboard.workspace) == []
    # The transcript was the open chat's own; it is gone with the chat.
    assert (await call(dashboard, f"/api/chat/{chat_id}/transcript")).status == 404


async def test_a_harness_ask_waits_for_the_chat_page_and_a_stop_ends_the_session(dashboard,
                                                                                 harnesses):
    _fake_agent(harnesses["bin"], "claude-fake", "0.110.1", "--approval-kind", "execute")
    chat = payload_of(await call(dashboard, "/api/chat", "POST", body={"runtime": "claude"}))
    chat_id, first_session = chat["chat_id"], chat["session_id"]
    await call(dashboard, f"/api/chat/{chat_id}/turn", "POST", body={"task": "run it"})

    async def parked():
        body = payload_of(await call(dashboard, "/api/approvals", query=f"owner={chat_id}"))
        return body["approvals"] or None

    (ask,) = await _until(parked)
    assert payload_of(await call(dashboard, f"/api/chat/{chat_id}"))["busy"] is True
    # A second message while the harness is working is a 409, as for a native chat.
    busy = await call(dashboard, f"/api/chat/{chat_id}/turn", "POST", body={"task": "more"})
    assert busy.status == 409

    stopped = payload_of(await call(dashboard, f"/api/chat/{chat_id}/stop", "POST"))
    assert stopped["stopped"] is True

    async def idle():
        return not payload_of(await call(dashboard, f"/api/chat/{chat_id}"))["busy"]

    await _until(idle)
    events = await _transcript(dashboard, chat_id)
    assert {"type": "session_end", "reason": "cancelled"} == {
        "type": events[-2]["type"], "reason": events[-2]["payload"]["reason"]}
    assert "next message starts a new one" in events[-1]["payload"]["text"]
    assert dashboard.store.load_meta(first_session)["status"] == "cancelled"
    assert LeaseStore().holders_of(dashboard.workspace) == []
    assert ask["owner"] == chat_id

    # The chat stays open; its next message starts a new harness session.
    _fake_agent(harnesses["bin"], "claude-fake", "0.110.1")
    await call(dashboard, f"/api/chat/{chat_id}/turn", "POST", body={"task": "fresh"})

    async def answered():
        events = await _transcript(dashboard, chat_id)
        return any("done: fresh" in (e["payload"].get("content") or "") for e in events)

    await _until(answered)
    info = payload_of(await call(dashboard, f"/api/chat/{chat_id}"))
    assert info["session_id"] != first_session
    await call(dashboard, f"/api/chat/{chat_id}", "DELETE")


async def test_approving_a_harness_ask_from_the_chat_page_lets_the_turn_finish(dashboard,
                                                                               harnesses):
    _fake_agent(harnesses["bin"], "claude-fake", "0.110.1", "--approval-kind", "execute")
    chat = payload_of(await call(dashboard, "/api/chat", "POST", body={"runtime": "claude"}))
    chat_id = chat["chat_id"]
    await call(dashboard, f"/api/chat/{chat_id}/turn", "POST", body={"task": "run it"})

    async def parked():
        body = payload_of(await call(dashboard, "/api/approvals", query=f"owner={chat_id}"))
        return body["approvals"] or None

    (ask,) = await _until(parked)
    answer = await call(dashboard, f"/api/approvals/{ask['ask_id']}", "POST",
                        body={"approved": True, "owner": chat_id, "digest": ask["digest"]})
    assert answer.status == 200, answer.body

    async def replied():
        events = await _transcript(dashboard, chat_id)
        return any(e["type"] == "model_response" for e in events)

    await _until(replied)
    await call(dashboard, f"/api/chat/{chat_id}", "DELETE")
    from garuda.core.approval_outcome import approval_summary

    meta = dashboard.store.load_meta(chat["session_id"])
    assert approval_summary(meta)["allowed"] == 1
    assert meta["status"] == "completed"


async def test_a_harness_no_permission_under_the_ceiling_can_run_is_not_offered(dashboard, harnesses,
                                                                                monkeypatch):
    """OpenCode's modes all decide for themselves what to ask (`auto`): under a `smart`
    ceiling nothing can run it, so the picker says so instead of offering a dead Start."""
    from garuda.interfaces.web import chat_runtimes

    assert chat_runtimes.permission_fit("opencode", "smart") is not None
    assert chat_runtimes.permission_fit("opencode", "auto") is None
    assert chat_runtimes.permission_fit("claude", "smart") is None
    _fake_agent(harnesses["bin"], "opencode-missing", "1")
    rows = _rows(payload_of(await call(dashboard, "/api/chat/runtimes")))
    opencode = rows["opencode"]
    assert opencode["installed"] and not opencode["ready"]
    assert opencode["code"] == "role.mode_exceeds_permissions"
    assert "--max-permission auto" in opencode["reason"]
    from garuda.runtime import roles

    # A harness whose modes Garuda does not know can run only at yolo, the top of the scale.
    monkeypatch.setattr(roles, "MODE_AUTHORITY", dict(roles.MODE_AUTHORITY))
    assert "only yolo" in chat_runtimes.permission_fit("someharness", "auto")
    assert chat_runtimes.permission_fit("someharness", "yolo") is None
