"""Dashboard safety and approval-count findings from the live test of main 36bee86d.

F1: a browser request could override `--web-workspace-kind` (a `docker` dashboard ran a
chat on the host when asked for `local`). The operator's kind is now a floor, like the
`--max-permission` ceiling.
F2: a SIGKILLed dashboard's step approval stayed listed and counted after a restart,
although answering it is refused `owner_gone`.
F3: an ended session's detail counted its orphaned ask as pending while its list row and
the inbox did not, and `approval_summary.requested` missed the ask.
F5: an over-long session id reached the filesystem and read as a damaged session (409).
Minor: every read-only refusal said talking to an agent is disabled, even for Stop.
"""

import asyncio
import subprocess
import time

import pytest

from garuda.acp.approval_channel import FileApprovalChannel
from garuda.acp.broker import ApprovalRequest
from garuda.core.sessions import SessionStore
from garuda.interfaces.web.live import LiveRuns, SpecError
from garuda.interfaces.web.routes import DashboardContext
from garuda.runtime import session_state
from tests.test_web_live_runs import PORT, TOKEN, _FakeSession, call, payload_of


@pytest.fixture
def store(tmp_path):
    return SessionStore(root=tmp_path / "sessions")


# --- F1: the operator's workspace kind is a floor -----------------------------------


@pytest.fixture
async def dashboard(store, tmp_path, monkeypatch):
    """A write-mode dashboard whose chats build a fake session; `created` records what
    each chat was opened with. `make(kind)` sets the operator's `--web-workspace-kind`."""
    workspace = tmp_path / "project"
    workspace.mkdir()
    created = []

    async def fake_create(**kwargs):
        created.append(kwargs)
        return _FakeSession()

    async def fake_env(*args, **kwargs):
        return object(), None

    monkeypatch.setattr("garuda.interfaces.session.AgentSession.create", fake_create)
    monkeypatch.setattr("garuda.interfaces.runner.resolve_environment", fake_env)
    lives = []

    def make(kind):
        live = LiveRuns(
            loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,), workspace_kind=kind
        )
        lives.append(live)
        return DashboardContext(
            port=PORT, token=TOKEN, store=store, allow_run=True, loop=live.loop, live=live
        )

    yield make, created
    for live in lives:
        await live.aclose()


async def _open(ctx, body):
    """Open a chat and close it again (each holds the workspace lease while open)."""
    response = await call(ctx, "/api/chat", method="POST", body=body)
    if response.status == 201:
        chat_id = payload_of(response)["chat_id"]
        closed = await call(ctx, f"/api/chat/{chat_id}", method="DELETE")
        assert closed.status == 200, closed.body
    return response


async def test_a_request_cannot_take_a_docker_dashboard_chat_out_of_its_container(dashboard):
    make, created = dashboard
    ctx = make("docker")
    for kind in ("local", "tmux", "sandbox", "remote"):
        response = await _open(ctx, {"workspace_kind": kind})
        assert response.status == 400, (kind, response.body)
        message = payload_of(response)["error"]["message"]
        assert "less confined" in message and "'docker'" in message, message
    assert created == []  # refused before any session or environment existed
    # The same kind, or none, runs in the operator's kind.
    for body in ({}, {"workspace_kind": "docker"}):
        response = await _open(ctx, body)
        assert response.status == 201, response.body
    assert [c["workspace_kind"] for c in created] == ["docker", "docker"]


async def test_a_local_dashboard_lets_a_request_ask_for_more_confinement_only(dashboard):
    make, created = dashboard
    ctx = make("local")
    for kind in ("tmux", "remote", "nonsense"):
        response = await _open(ctx, {"workspace_kind": kind})
        assert response.status == 400, (kind, response.body)
    assert created == []
    for kind in ("docker", "sandbox", "local"):
        response = await _open(ctx, {"workspace_kind": kind})
        assert response.status == 201, (kind, response.body)
    assert [c["workspace_kind"] for c in created] == ["docker", "sandbox", "local"]
    # Published, as the permission ceiling is, so the composer offers what is accepted.
    config = payload_of(await call(ctx, "/api/config"))
    assert config["workspace_kind"] == "local"
    assert config["workspace_kinds"] == ["local", "sandbox", "docker"]


def test_the_floor_is_a_refusal_not_a_silent_clamp(store, tmp_path):
    live = LiveRuns(loop=None, store=store, workspaces=(tmp_path,), workspace_kind="sandbox")
    assert live.clamp_workspace_kind(None) == "sandbox"
    assert live.clamp_workspace_kind("docker") == "docker"
    assert live.allowed_workspace_kinds() == ["sandbox", "docker"]
    with pytest.raises(SpecError, match="--web-workspace-kind local"):
        live.clamp_workspace_kind("local")
    remote = LiveRuns(loop=None, store=store, workspaces=(tmp_path,), workspace_kind="remote")
    assert remote.allowed_workspace_kinds() == ["remote"]
    with pytest.raises(SpecError):
        remote.clamp_workspace_kind("docker")


# --- F2 and F3: what is listed and counted as answerable -----------------------------


@pytest.fixture
def dead_owner():
    """A real process's pid and start identity, after it exited: proved gone."""
    from garuda.runtime.recovery import _process_identity

    proc = subprocess.Popen(["sleep", "60"])
    owner = {"pid": proc.pid, "identity": _process_identity(proc.pid)}
    proc.kill()
    proc.wait()
    return owner


def _publish(store, session_id, approval_id, *, owner=None):
    """Park one ask in the session's file channel, owned by ``owner`` (default: this
    process, which is alive)."""
    with pytest.MonkeyPatch.context() as patch:
        if owner is not None:
            patch.setattr("garuda.acp.approval_channel._publishing_owner", lambda: owner)
        channel = FileApprovalChannel(store.session_dir(session_id) / "approvals", session_id)
        channel.publish(
            ApprovalRequest(approval_id, "rm -rf build", "terminal", "native", session_id),
            ceiling="smart",
            expires_at=time.time() + 3600,
        )


def _readonly(store):
    return DashboardContext(port=PORT, token=TOKEN, store=store)


async def test_a_dead_owners_approval_is_not_listed_or_counted_after_a_restart(store, dead_owner):
    # The killed dashboard's step: its record still says working, its owner is gone.
    store.begin("crashed", task="t", model="m", agent="build", workspace="/tmp")
    store.update_meta("crashed", {"state": session_state.started(owner=dead_owner)})
    _publish(store, "crashed", "dead1", owner=dead_owner)
    # A live session's ask beside it still counts.
    store.begin("waits", task="t", model="m", agent="build", workspace="/tmp")
    store.update_meta("waits", {"state": {**session_state.started(), "work": "waiting"}})
    _publish(store, "waits", "live1")
    ctx = _readonly(store)

    inbox = payload_of(await call(ctx, "/api/inbox"))
    assert [a["approval_id"] for a in inbox["approvals"]] == ["live1"]
    assert inbox["total"] == 1
    overview = payload_of(await call(ctx, "/api/overview"))
    assert overview["approvals"]["waiting"] == 1 and overview["approvals"]["sessions"] == 1
    rows = {r["session_id"]: r for r in payload_of(await call(ctx, "/api/sessions"))["sessions"]}
    assert rows["crashed"]["approvals_pending"] == rows["crashed"]["approvals_live"] == 0
    assert rows["waits"]["approvals_live"] == 1
    detail = payload_of(await call(ctx, "/api/sessions/crashed"))
    assert detail["approvals"] == [] and detail["approvals_pending"] == 0
    # It was still asked, and never allowed.
    assert detail["approval_summary"]["requested"] == 1
    assert detail["approval_summary"]["by_outcome"] == {"unanswered": 1}


def _deny_record(approval_id):
    return {
        "approval_id": approval_id,
        "outcome": "deny",
        "action": "git push",
        "family": "terminal",
        "runtime_id": "native",
    }


async def test_an_ended_sessions_detail_list_and_inbox_agree_and_count_every_ask(store):
    """Stopped while its second ask waited: one ask denied, one orphaned."""
    store.begin("stopped", task="t", model="m", agent="build", workspace="/tmp")
    store.update_meta("stopped", {"state": session_state.started(), "approval:a1": _deny_record("a1")})
    _publish(store, "stopped", "a2")  # this process owns it: alive, so not owner_gone
    store.update_meta("stopped", {"state": session_state.interrupted(cancelled=True)})
    ctx = _readonly(store)

    detail = payload_of(await call(ctx, "/api/sessions/stopped"))
    row = payload_of(await call(ctx, "/api/sessions"))["sessions"][0]
    inbox = payload_of(await call(ctx, "/api/inbox"))
    assert (detail["approvals_pending"], detail["approvals_live"]) == (0, 0)
    assert (row["approvals_pending"], row["approvals_live"]) == (0, 0)
    assert detail["approvals"] == [] and inbox["approvals"] == []
    summary = detail["approval_summary"]
    assert summary["requested"] == 2 and summary["allowed"] == 0 and summary["denied"] == 2
    assert summary["by_outcome"] == {"deny": 1, "unanswered": 1}
    assert summary["all_denied"] is True and "pending" not in summary


async def test_an_active_sessions_waiting_ask_is_requested_and_pending_not_denied(store):
    store.begin("asking", task="t", model="m", agent="build", workspace="/tmp")
    store.update_meta(
        "asking", {"state": {**session_state.started(), "work": "waiting"}, "approval:a1": _deny_record("a1")}
    )
    _publish(store, "asking", "a2")
    detail = payload_of(await call(_readonly(store), "/api/sessions/asking"))
    assert (detail["approvals_pending"], detail["approvals_live"]) == (1, 1)
    summary = detail["approval_summary"]
    assert (summary["requested"], summary["denied"], summary["pending"]) == (2, 1, 1)
    assert summary["by_outcome"] == {"deny": 1} and summary["all_denied"] is False


# --- F5: an over-long id is a malformed request ------------------------------------


@pytest.mark.parametrize(
    "path", ["/api/sessions/{}", "/api/runs/{}", "/api/sessions/{}/conversation", "/api/runs/{}/events"]
)
async def test_an_overlong_session_id_is_malformed_not_an_unreadable_session(store, path):
    store.begin("real", task="t", model="m", agent="build", workspace="/tmp")
    response = await call(_readonly(store), path.format("a" * 300))
    assert response.status in (400, 404), response.body
    assert payload_of(response)["error"]["code"] != "session_unreadable"


async def test_the_longest_possible_id_is_still_looked_up(store):
    response = await call(_readonly(store), "/api/sessions/" + "a" * 255)
    assert response.status == 404 and payload_of(response)["error"]["code"] == "not_found"


# --- Minor: each read-only refusal says what it refused -----------------------------


@pytest.mark.parametrize(
    ("method", "path", "what"),
    [
        ("POST", "/api/sessions/abc/cancel", "stopping a session"),
        ("POST", "/api/sessions/abc/approvals/a1", "answering approvals"),
        ("POST", "/api/approvals/abc", "answering approvals"),
        ("POST", "/api/providers/refresh", "refreshing provider status"),
        ("POST", "/api/runs/abc/recover", "recovering a run"),
        ("POST", "/api/chat/abc/stop", "stopping a turn"),
        ("POST", "/api/chat", "talking to an agent"),
    ],
)
async def test_each_read_only_refusal_names_what_it_refused(store, method, path, what):
    response = await call(_readonly(store), path, method=method, body={})
    assert response.status == 503, response.body
    error = payload_of(response)["error"]
    assert error["code"] == "read_only"
    assert f"so {what} is disabled" in error["message"] and "--read-only" in error["message"]
