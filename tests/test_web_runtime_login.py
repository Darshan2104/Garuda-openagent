"""Log in to a runtime from the dashboard (Runtimes page, **Log in** / **Log out**).

Every test runs stub vendor CLIs from a scratch ``bin`` on a PATH that holds nothing else
but ``/usr/bin:/bin``, under a scratch HOME and global settings: no real login command,
credential file or login cache is ever touched. The stub ``claude`` prints a fake sign-in
URL, a fake device code and a token-shaped line, then asks for a code on its terminal.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from garuda.acp import login_probe
from garuda.acp.catalog import builtin_manifest_dicts
from garuda.core.sessions import SessionStore
from garuda.interfaces.web.routes import DashboardContext, dispatch
from garuda.interfaces.web.runtime_login import (
    LoginManager,
    LoginRefused,
    codes_in,
    links_in,
    terminal_text,
)
from garuda.interfaces.web.security import TOKEN_HEADER
from garuda.interfaces.web.wire import Request
from garuda.runtime.registry import LoginFlow, RegistryError, parse_global_manifests

PORT = 8787
TOKEN = "test-token-value"
ORIGIN = f"http://127.0.0.1:{PORT}"
FAKE_URL = "https://claude.example.test/oauth/authorize?code=true&client_id=fake&state=s7a7e"
#: Token-shaped only at run time, so no secret-shaped literal is committed.
FAKE_SECRET = "sk-" + "ant-" + "oat01-" + "FAKE" * 6 + "0123456789abcdef"

CLAUDE_STUB = f"""#!/bin/sh
# A fake Claude Code CLI: never the real one.
marker="$HOME/fake-claude-logged-in"
case "$1 $2" in
  "auth status")
    if [ -f "$marker" ]; then echo '{{"loggedIn": true}}'; exit 0; fi
    echo '{{"loggedIn": false}}'; exit 1 ;;
  "auth login")
    echo "Opening your browser to sign in..."
    printf '\\033[1mIf the browser did not open, visit:\\033[0m {FAKE_URL}\\r\\n'
    echo "Use this code if asked: WDJB-MJHT"
    echo "debug access_token={FAKE_SECRET}"
    printf "Paste code here if prompted > "
    read answer
    echo "you typed: $answer"
    if [ "$answer" = "good-code-1234" ]; then touch "$marker"; echo "Login successful."; exit 0; fi
    echo "Invalid code"; exit 1 ;;
  "auth logout")
    rm -f "$marker"; echo "Successfully logged out"; exit 0 ;;
esac
echo "unexpected arguments: $*" >&2
exit 2
"""

#: Starts a child in its own process group, records both pids, then waits forever.
SLEEPY_STUB = """#!/bin/sh
sleep 300 &
echo "$$ $!" > "$HOME/sleepy.pids.tmp" && mv "$HOME/sleepy.pids.tmp" "$HOME/sleepy.pids"
echo "Waiting for the browser..."
wait
"""

#: Asks for a code, then never reads its terminal.
DEAF_STUB = """#!/bin/sh
printf "Paste code here > "
sleep 300
"""

#: Prints its whole environment and exits.
ENV_STUB = """#!/bin/sh
env | sort
"""

#: Writes to /dev/tty, which needs a controlling terminal.
CTTY_STUB = """#!/bin/sh
if (echo CTTY-OK > /dev/tty) 2>/dev/null; then exit 0; fi
echo CTTY-MISSING
exit 1
"""


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("claude", CLAUDE_STUB), ("sleepy-cli", SLEEPY_STUB),
                       ("deaf-cli", DEAF_STUB), ("env-cli", ENV_STUB), ("ctty-cli", CTTY_STUB)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    # Nothing but the stubs and the base system: a real `claude` can never be found.
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(tmp_path / "global" / "settings.yaml"))
    return home


def _stub_manifest(runtime_id, cli):
    return {"runtime_id": runtime_id, "kind": "acp", "command": [f"{runtime_id}-acp"], "version": "1",
            "login": {"instructions": f"Run `{cli} login`.", "argv": [cli, "login"]}}


def _manifests():
    return [*builtin_manifest_dicts(), _stub_manifest("sleepy", "sleepy-cli"),
            _stub_manifest("deaf", "deaf-cli"), _stub_manifest("envdump", "env-cli"),
            _stub_manifest("ctty", "ctty-cli")]


#: The real login-check runner, captured before conftest swaps in one that never runs a
#: shipped harness's check (``claude``, ``codex``).
REAL_PROBE_RUN = login_probe._run


def _stub_probe_run(bin_dir: Path):
    """The login check, run only when its command resolves to one of this test's stubs."""
    def run(argv, timeout):
        found = shutil.which(argv[0])
        assert found and Path(found).parent == bin_dir, f"refusing to probe {found}"
        return REAL_PROBE_RUN(argv, timeout)
    return run


@pytest.fixture
def ctx(tmp_path, scratch):
    context = DashboardContext(port=PORT, token=TOKEN, store=SessionStore(root=tmp_path / "sessions"),
                               allow_run=True, extra={"manifests": _manifests()})
    context.logins = LoginManager(probe_run=_stub_probe_run(tmp_path / "bin"),
                                  on_finish=lambda _rid: context.discovery.forget())
    yield context
    if context.logins is not None:
        context.logins.close()


def call(ctx, path, method="GET", body=None, query="", headers=None):
    from urllib.parse import parse_qs

    sent = {"host": f"127.0.0.1:{PORT}", TOKEN_HEADER: TOKEN}
    if method != "GET":
        sent["origin"] = ORIGIN
    sent.update(headers or {})
    sent = {k: v for k, v in sent.items() if v is not None}
    request = Request(method=method, path=path, query=parse_qs(query), headers=sent,
                      body=json.dumps(body).encode() if body is not None else b"")
    return dispatch(request, ctx)


def payload(response):
    return json.loads(response.body)


def _status(ctx, rid, login_id):
    return payload(call(ctx, f"/api/runtimes/{rid}/login", query=f"login_id={login_id}"))


def _until(ctx, rid, login_id, predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = _status(ctx, rid, login_id)
        if predicate(state):
            return state
        time.sleep(0.05)
    raise AssertionError(f"timed out; last state {state}")


def _pids(home: Path) -> tuple[int, int]:
    """The sleepy stub's leader and child pids, once it has written both."""
    path = home / "sleepy.pids"
    deadline = time.time() + 10
    while time.time() < deadline:
        parts = path.read_text().split() if path.exists() else []
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
        time.sleep(0.05)
    raise AssertionError("the stub never wrote its pids")


def _alive(pid: int) -> bool:
    """Running, not a zombie. Works on Linux and macOS (no /proc there)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); ps reports its state as Z.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                           text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


# --- authority ------------------------------------------------------------------------


def test_read_only_dashboard_refuses_every_login_route(tmp_path, scratch):
    ro = DashboardContext(port=PORT, token=TOKEN, store=SessionStore(root=tmp_path / "s"),
                          allow_run=False, extra={"manifests": _manifests()})
    for method, path, body in (("POST", "/api/runtimes/claude/login", {}),
                               ("GET", "/api/runtimes/claude/login", None),
                               ("POST", "/api/runtimes/claude/login/input",
                                {"login_id": "0" * 32, "text": "x"}),
                               ("POST", "/api/runtimes/claude/login/cancel", {"login_id": "0" * 32})):
        response = call(ro, path, method=method, body=body)
        assert response.status == 503, response.body
        error = payload(response)["error"]
        assert error["code"] == "read_only"
        assert "so logging in to a runtime is disabled" in error["message"]
    assert ro.logins is None  # nothing was started, not even the manager


@pytest.mark.parametrize(("headers", "status"), [
    ({"origin": "http://evil.test"}, 403),          # cross-origin page
    ({"origin": None}, 403),                        # a form post / script with no Origin
    ({TOKEN_HEADER: None}, 401),                    # no dashboard token
    ({TOKEN_HEADER: "wrong-token"}, 401),           # another dashboard's token
    ({"host": "attacker.test:8787"}, 403),          # DNS rebinding / non-loopback Host
])
def test_login_start_is_refused_without_the_dashboards_authority(ctx, scratch, headers, status):
    response = call(ctx, "/api/runtimes/claude/login", method="POST", body={}, headers=headers)
    assert response.status == status, response.body
    with pytest.raises(LoginRefused):
        ctx.logins.status("claude")  # nothing was started
    assert not (scratch / "fake-claude-logged-in").exists()


def test_a_harness_with_no_documented_login_command_gets_its_guidance(ctx):
    response = call(ctx, "/api/runtimes/goose/login", method="POST", body={})
    assert response.status == 400
    error = payload(response)["error"]
    assert error["code"] == "no_login_command"
    assert "Log in to Goose" in error["message"]
    # Pi signs in and out inside its own app; Claude Code documents no login by device code.
    for rid, action in (("pi", "logout"), ("claude", "device-login")):
        response = call(ctx, f"/api/runtimes/{rid}/login", method="POST", body={"action": action})
        assert payload(response)["error"]["code"] == "no_login_command"
    assert call(ctx, "/api/runtimes/nope/login", method="POST", body={}).status == 404


def test_the_browser_cannot_name_a_command(ctx):
    for body in ({"argv": ["sh", "-c", "touch pwned"]}, {"command": "touch pwned"},
                 {"action": "login", "args": ["--with-api-key"]}, {"action": "rm -rf /"}, ["login"]):
        response = call(ctx, "/api/runtimes/claude/login", method="POST", body=body)
        assert response.status == 400, (body, response.body)
    # A runtime id with shell syntax never reaches a handler.
    assert call(ctx, "/api/runtimes/claude;touch%20x/login", method="POST", body={}).status == 404


# --- the login itself -----------------------------------------------------------------


def test_login_streams_redacted_output_takes_input_and_updates_the_row(ctx, scratch):
    started = call(ctx, "/api/runtimes/claude/login", method="POST", body={"action": "login"})
    assert started.status == 201, started.body
    login = payload(started)
    assert login["command"] == "claude auth login"  # exactly the manifest's argv
    assert login["state"] == "running"
    rid, lid = "claude", login["login_id"]

    state = _until(ctx, rid, lid, lambda s: s["awaiting_input"])
    output = state["output"]
    assert FAKE_URL in output and state["links"] == [FAKE_URL]
    assert state["codes"] == ["WDJB-MJHT"]
    assert FAKE_SECRET not in output and "[REDACTED:" in output  # token-shaped text redacted
    assert "\x1b" not in output and "\r" not in output           # a terminal's text, not its bytes

    # What the user types goes to the command's terminal as input, never to a command line.
    sent = call(ctx, f"/api/runtimes/{rid}/login/input", method="POST",
                body={"login_id": lid, "text": "good-code-1234"})
    assert sent.status == 200, sent.body
    done = _until(ctx, rid, lid, lambda s: s["done"] and s["finished_at"])
    assert done["state"] == "succeeded", json.dumps(done)
    assert done["exit_code"] == 0
    assert done["login_check"]["state"] == "authenticated"
    assert "good-code-1234" not in done["output"]  # the echo of a pasted code is masked
    assert "Login successful." in done["output"]

    rows = {row["runtime_id"]: row for row in payload(call(ctx, "/api/runtimes"))}
    assert rows["claude"]["login_check"]["state"] == "authenticated"


def test_a_failed_login_reports_the_commands_error(ctx):
    lid = payload(call(ctx, "/api/runtimes/claude/login", method="POST", body={}))["login_id"]
    _until(ctx, "claude", lid, lambda s: s["awaiting_input"])
    call(ctx, "/api/runtimes/claude/login/input", method="POST", body={"login_id": lid, "text": "bad"})
    done = _until(ctx, "claude", lid, lambda s: s["done"] and s["finished_at"])
    assert done["state"] == "failed"
    assert done["error"].startswith("claude auth login exited with code 1: Invalid code")
    assert done["login_check"]["state"] == "logged_out"


def test_input_is_passed_literally_with_no_shell(ctx, scratch):
    lid = payload(call(ctx, "/api/runtimes/claude/login", method="POST", body={}))["login_id"]
    _until(ctx, "claude", lid, lambda s: s["awaiting_input"])
    nasty = "$(touch pwned) `touch pwned2`; touch pwned3"
    call(ctx, "/api/runtimes/claude/login/input", method="POST", body={"login_id": lid, "text": nasty})
    done = _until(ctx, "claude", lid, lambda s: s["done"] and s["finished_at"])
    assert done["state"] == "failed"
    assert not any((Path.cwd() / name).exists() or (scratch / name).exists()
                   for name in ("pwned", "pwned2", "pwned3"))
    # Control characters (a second line, an escape) are refused, not forwarded.
    lid = payload(call(ctx, "/api/runtimes/claude/login", method="POST", body={}))["login_id"]
    response = call(ctx, "/api/runtimes/claude/login/input", method="POST",
                    body={"login_id": lid, "text": "a\nb"})
    assert response.status == 400
    call(ctx, "/api/runtimes/claude/login/cancel", method="POST", body={"login_id": lid})


def test_logout_runs_the_documented_logout_command(ctx, scratch):
    (scratch / "fake-claude-logged-in").touch()
    login = payload(call(ctx, "/api/runtimes/claude/login", method="POST", body={"action": "logout"}))
    assert login["command"] == "claude auth logout"
    done = _until(ctx, "claude", login["login_id"], lambda s: s["done"] and s["finished_at"])
    assert done["state"] == "succeeded", json.dumps(done)
    assert done["login_check"]["state"] == "logged_out"


def test_one_login_per_runtime_and_cancel_kills_the_process_group(ctx, scratch):
    first = call(ctx, "/api/runtimes/sleepy/login", method="POST", body={})
    assert first.status == 201, first.body
    lid = payload(first)["login_id"]
    leader, child = _pids(scratch)

    second = call(ctx, "/api/runtimes/sleepy/login", method="POST", body={})
    assert second.status == 409 and payload(second)["error"]["code"] == "login_in_progress"
    # A stale tab cannot cancel with another login's id.
    assert call(ctx, "/api/runtimes/sleepy/login/cancel", method="POST",
                body={"login_id": "f" * 32}).status == 404

    cancelled = payload(call(ctx, "/api/runtimes/sleepy/login/cancel", method="POST",
                             body={"login_id": lid}))
    assert cancelled["state"] == "cancelled"
    deadline = time.time() + 10
    while (_alive(leader) or _alive(child)) and time.time() < deadline:
        time.sleep(0.05)
    assert not _alive(leader) and not _alive(child)
    # Once it is over, a new login may start.
    again = call(ctx, "/api/runtimes/sleepy/login", method="POST", body={})
    assert again.status == 201
    call(ctx, "/api/runtimes/sleepy/login/cancel", method="POST",
         body={"login_id": payload(again)["login_id"]})


@pytest.mark.parametrize(("manager", "reason"), [
    (dict(timeout=2.0), "timed_out"),
    (dict(heartbeat_grace=2.0), "cancelled"),  # the page stopped polling: tab closed
])
def test_timeout_and_a_silent_page_kill_the_login(ctx, scratch, manager, reason):
    ctx.logins = LoginManager(**manager)
    lid = payload(call(ctx, "/api/runtimes/sleepy/login", method="POST", body={}))["login_id"]
    leader, child = _pids(scratch)
    done = ctx.logins.wait("sleepy", timeout=15)
    assert done["state"] == reason and done["login_id"] == lid
    assert not _alive(leader) and not _alive(child)


def test_closing_the_dashboard_kills_running_logins(ctx, scratch):
    payload(call(ctx, "/api/runtimes/sleepy/login", method="POST", body={}))
    leader, child = _pids(scratch)
    ctx.logins.close()
    assert not _alive(leader) and not _alive(child)
    refused = call(ctx, "/api/runtimes/claude/login", method="POST", body={})
    assert refused.status == 503


# --- the row --------------------------------------------------------------------------


def test_rows_carry_login_commands_guidance_and_why_unavailable(ctx):
    rows = {row["runtime_id"]: row for row in payload(call(ctx, "/api/runtimes"))}
    assert rows["claude"]["login_command"] == "claude auth login"
    assert rows["claude"]["logout_command"] == "claude auth logout"
    assert rows["codex"]["login_command"] == "codex login"
    assert rows["codex"]["logout_command"] == "codex logout"
    assert rows["codex"]["device_login_command"] == "codex login --device-auth"
    assert rows["omp"]["login_command"] == "omp login"
    assert rows["omp"]["logout_command"] == "omp auth-broker logout"
    assert rows["opencode"]["login_command"] == "opencode auth login"
    assert rows["opencode"]["logout_command"] == "opencode auth logout"
    assert rows["cursor"]["login_command"] == "agent login"
    assert rows["cursor"]["logout_command"] == "agent logout"
    for rid in ("goose", "pi"):
        assert rows[rid]["login_command"] is None and rows[rid]["login"]["instructions"]
    # Logged-in-but-unavailable: the launched adapter is missing, not the login.
    assert rows["claude"]["available"] is False
    assert rows["claude"]["unavailable_reason"] == "adapter not found: claude-agent-acp"
    assert rows["codex"]["unavailable_reason"] == "adapter not found: codex-acp"
    assert rows["cursor"]["unavailable_reason"] == "not found on PATH: agent"
    assert rows["native"]["unavailable_reason"] is None
    detail = payload(call(ctx, "/api/runtimes/claude"))
    assert detail["login_command"] == "claude auth login"
    assert detail["unavailable_reason"] == "adapter not found: claude-agent-acp"


# --- manifests ------------------------------------------------------------------------


def test_builtin_login_commands_are_the_documented_ones():
    """A command is offered only where it is documented: a login command named in the
    manifest's own guidance, or one the dashboard guide's command table lists for that
    runtime (Cursor's and the logout commands, from each vendor CLI's own --help). The
    manifests' guidance prose is left unchanged: it is part of saved starters'
    configuration digest."""
    guide = (Path(__file__).resolve().parents[1] / "docs" / "guides" / "web-dashboard.md").read_text()
    table = {line.split("|")[1].strip().strip("`"): line for line in guide.splitlines()
             if line.startswith("| `") and line.count("|") == 4}
    commands = {}
    for data in builtin_manifest_dicts():
        login = data.get("login") or {}
        for key in ("argv", "logout_argv", "device_argv"):
            if login.get(key):
                text = f"`{' '.join(login[key])}`"
                assert text in login["instructions"] or text in table.get(data["runtime_id"], ""), \
                    (data["runtime_id"], key)
                commands[(data["runtime_id"], key)] = login[key]
    assert commands == {
        ("claude", "argv"): ["claude", "auth", "login"],
        ("claude", "logout_argv"): ["claude", "auth", "logout"],
        ("codex", "argv"): ["codex", "login"],
        ("codex", "logout_argv"): ["codex", "logout"],
        ("codex", "device_argv"): ["codex", "login", "--device-auth"],
        ("omp", "argv"): ["omp", "login"],
        ("omp", "logout_argv"): ["omp", "auth-broker", "logout"],
        ("opencode", "argv"): ["opencode", "auth", "login"],
        ("opencode", "logout_argv"): ["opencode", "auth", "logout"],
        ("cursor", "argv"): ["agent", "login"],
        ("cursor", "logout_argv"): ["agent", "logout"],
    }


def test_login_argv_must_be_an_argv_list():
    base = {"runtime_id": "x", "kind": "acp", "command": ["x"], "version": "1"}
    for bad in ("claude auth login", [], [""], [1]):
        with pytest.raises(RegistryError):
            parse_global_manifests([{**base, "login": {"argv": bad}}], source="test")
    (manifest,) = parse_global_manifests([{**base, "login": {"argv": ["x", "login"]}}], source="t")
    assert manifest.login.argv == ("x", "login") and manifest.login.logout_argv is None
    # A frozen manifest's JSON round trip (role_request) keeps tuples.
    assert LoginFlow(**{"flow": "user-cli", "instructions": "", "argv": ["a"],
                        "logout_argv": None}).argv == ("a",)


# --- terminal text --------------------------------------------------------------------


def test_terminal_text_links_and_codes():
    raw = ("\x1b[32mVisit\x1b[0m \x1b]8;;https://a.test/x\x1b\\https://a.test/x\x1b]8;;\x1b\\.\r\n"
           "spinner 1\rspinner 2\r\nabc\bd\n")
    text = terminal_text(raw)
    assert text == "Visit https://a.test/x.\nspinner 2\nabd\n"
    # A pty turns "\r\n" into "\r\r\n": the line stays. A redraw (erase, cursor up) replaces.
    assert terminal_text("\x1b[1mvisit:\x1b[0m https://u\r\r\nnext") == "visit: https://u\nnext"
    assert terminal_text("frame 1 long\n\x1b[2K\x1b[1A\x1b[2K\x1b[Gframe 2\n") == "frame 2\n"
    assert links_in(text) == ["https://a.test/x"]
    assert codes_in("Enter this one-time code: ABCD-1234\nversion 2024-1101-0000") == ["ABCD-1234"]
    assert codes_in("open https://x.test/device?code=ABCD-EFGH") == []


# --- review hardening ---------------------------------------------------------------------


def test_huge_cursor_moves_are_clamped_to_the_screen():
    started = time.monotonic()
    text = terminal_text("x\x1b[400000000B\x1b[400000000Cx" + "\x1b[" + "9" * 5000 + "Gy")
    assert time.monotonic() - started < 1.0
    assert len(text) < 1_000_000
    assert text.startswith("x") and text.rstrip().endswith("y")


def test_a_fault_while_finishing_still_ends_the_login(ctx, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("verdict exploded")

    monkeypatch.setattr(LoginManager, "_verdict", staticmethod(boom))
    payload(call(ctx, "/api/runtimes/envdump/login", method="POST", body={}))
    done = ctx.logins.wait("envdump", timeout=10)
    assert done["done"] and done["finished_at"] and done["state"] == "failed"
    # The slot is free again.
    assert call(ctx, "/api/runtimes/envdump/login", method="POST", body={}).status == 201


def test_input_to_a_command_that_never_reads_never_hangs(ctx):
    lid = payload(call(ctx, "/api/runtimes/deaf/login", method="POST", body={}))["login_id"]
    _until(ctx, "deaf", lid, lambda s: s["awaiting_input"])
    statuses = []
    for _ in range(6):
        started = time.monotonic()
        response = call(ctx, "/api/runtimes/deaf/login/input", method="POST",
                        body={"login_id": lid, "text": "A" * 4000})
        assert time.monotonic() - started < 5.0
        statuses.append(response.status)
        assert response.status in (200, 409), response.body
        time.sleep(0.35)  # let the echo settle so the prompt reads as a question again
    started = time.monotonic()
    cancelled = call(ctx, "/api/runtimes/deaf/login/cancel", method="POST", body={"login_id": lid})
    assert cancelled.status == 200 and time.monotonic() - started < 10.0


def test_input_is_refused_unless_the_command_asks_for_it(ctx, scratch):
    lid = payload(call(ctx, "/api/runtimes/sleepy/login", method="POST", body={}))["login_id"]
    _pids(scratch)
    time.sleep(0.5)
    response = call(ctx, "/api/runtimes/sleepy/login/input", method="POST",
                    body={"login_id": lid, "text": "hello"})
    assert response.status == 409 and payload(response)["error"]["code"] == "not_awaiting_input"
    call(ctx, "/api/runtimes/sleepy/login/cancel", method="POST", body={"login_id": lid})


def test_input_longer_than_a_terminal_line_is_refused_not_truncated(ctx):
    lid = payload(call(ctx, "/api/runtimes/deaf/login", method="POST", body={}))["login_id"]
    _until(ctx, "deaf", lid, lambda s: s["awaiting_input"])
    response = call(ctx, "/api/runtimes/deaf/login/input", method="POST",
                    body={"login_id": lid, "text": "é" * 2048})  # 4096 UTF-8 bytes
    assert response.status == 400 and "4095 bytes" in payload(response)["error"]["message"]
    call(ctx, "/api/runtimes/deaf/login/cancel", method="POST", body={"login_id": lid})


def test_the_command_has_a_controlling_terminal(ctx):
    payload(call(ctx, "/api/runtimes/ctty/login", method="POST", body={}))
    done = ctx.logins.wait("ctty", timeout=10)
    assert "CTTY-OK" in done["output"] and "CTTY-MISSING" not in done["output"], done
    assert done["exit_code"] == 0


def test_the_command_environment_carries_nothing_from_the_dashboard(ctx, monkeypatch):
    monkeypatch.setenv("GARUDA_WEB_TOKEN", "dashboard-" + "must-not-leak-0123456789")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-" + "key-must-not-leak")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    payload(call(ctx, "/api/runtimes/envdump/login", method="POST", body={}))
    done = ctx.logins.wait("envdump", timeout=10)
    assert done["exit_code"] == 0, done
    names = {line.split("=", 1)[0] for line in done["output"].splitlines() if "=" in line}
    assert names, done["output"]
    assert not names & {"GARUDA_WEB_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR"}
    allowed = {"PATH", "HOME", "USER", "LANG", "TERM", "NO_COLOR", "COLUMNS", "LINES",
               "PWD", "SHLVL", "_"}
    if sys.platform == "darwin":
        allowed.add("__CF_USER_TEXT_ENCODING")  # macOS sets it in every process
    assert names <= allowed, names - allowed


def test_a_disabled_runtime_cannot_log_in_or_out(ctx, tmp_path):
    settings = tmp_path / "global" / "settings.yaml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("disabled_runtimes: [claude]\n", encoding="utf-8")
    for action in ("login", "logout"):
        response = call(ctx, "/api/runtimes/claude/login", method="POST", body={"action": action})
        assert response.status == 409, response.body
        assert payload(response)["error"]["code"] == "runtime_disabled"
    rows = {row["runtime_id"]: row for row in payload(call(ctx, "/api/runtimes"))}
    assert rows["claude"]["login_command"] is None and rows["claude"]["logout_command"] is None
    assert rows["codex"]["login_command"] == "codex login"


def test_login_commands_do_not_change_saved_starters_configuration_digest():
    """The dashboard's login commands never take part in a run, so adding or changing
    them must not make a saved starter preview stale (tests/test_starter_pins.py)."""
    from dataclasses import asdict

    from garuda.scenarios.compile import _manifest_for_digest

    base = {"runtime_id": "x", "kind": "acp", "command": ["x"], "version": "1",
            "login": {"instructions": "Run `x login`."}}
    (plain,) = parse_global_manifests([base], source="t")
    (with_commands,) = parse_global_manifests(
        [{**base, "login": {**base["login"], "argv": ["x", "login"], "logout_argv": ["x", "out"]}}],
        source="t")
    assert _manifest_for_digest(plain) == _manifest_for_digest(with_commands)
    # And the login block hashes exactly as it did before the commands existed.
    expected = asdict(plain)
    expected["login"] = {"flow": "user-cli", "instructions": "Run `x login`."}
    assert _manifest_for_digest(plain) == expected
