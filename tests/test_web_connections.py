"""The Connections page's data and both directions of every login (#1274).

Every vendor command is a stand-in from ``tests/browser/seed_connections.py`` on a PATH that
holds nothing else but ``/usr/bin:/bin``, under a scratch HOME and settings: no real login or
logout can be found, let alone run.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from garuda.acp import catalog, login_probe
from garuda.acp.catalog import builtin_manifest_dicts
from garuda.core.sessions import SessionStore
from garuda.interfaces.web import connections, runtime_login
from garuda.interfaces.web.routes import DashboardContext, dispatch
from garuda.interfaces.web.security import TOKEN_HEADER
from garuda.interfaces.web.terminal_prompts import prompt_in
from garuda.interfaces.web.wire import Request
from tests.planted_bugs import Fault, assert_catches

sys.path.insert(0, str(Path(__file__).parent / "browser"))
import seed_connections as seed  # noqa: E402

#: Captured before conftest swaps in a runner that never runs a shipped harness's check.
REAL_PROBE_RUN, REAL_CATALOG_RUN = login_probe._run, catalog._run_probe


class World:
    """One dashboard whose whole PATH is the stand-in CLIs."""

    def __init__(self, root: Path, *, allow_run: bool = True, timeout: float = 60.0):
        bin_dir = root / "bin"

        def probe(argv, limit):
            found = shutil.which(argv[0])
            assert found and Path(found).parent == bin_dir, f"refusing to probe {found}"
            return REAL_PROBE_RUN(argv, limit)

        self.home, self.probe = root / "home", probe
        self.ctx = DashboardContext(
            port=8787, token="t", store=SessionStore(root=root / "sessions"), allow_run=allow_run,
            extra={"manifests": builtin_manifest_dicts()}, workspace=root)
        if allow_run:
            self.ctx.logins = runtime_login.LoginManager(
                probe_run=probe, timeout=timeout, on_finish=lambda _rid: self.ctx.discovery.forget())

    def call(self, path, body=None, *, query=""):
        method = "GET" if body is None else "POST"
        headers = {"host": "127.0.0.1:8787", TOKEN_HEADER: "t"}
        if body is not None:
            headers["origin"] = "http://127.0.0.1:8787"
        response = dispatch(Request(method=method, path=path, query=parse_qs(query), headers=headers,
                                    body=json.dumps(body).encode() if body is not None else b""), self.ctx)
        return response.status, json.loads(response.body)

    def cards(self):
        return {c["id"]: c for c in self.call("/api/connections")[1]["connections"]}

    def start(self, rid, action="login", **extra):
        status, payload = self.call(f"/api/runtimes/{rid}/login", {"action": action, **extra})
        assert status == 201, payload
        return payload["login_id"]

    def answer(self, rid, login_id, **what):
        return self.call(f"/api/runtimes/{rid}/login/input", {"login_id": login_id, **what})

    def until(self, rid, login_id, ready, timeout=20.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = self.call(f"/api/runtimes/{rid}/login", query=f"login_id={login_id}")[1]
            if ready(state):
                return state
            time.sleep(0.05)
        raise AssertionError(f"timed out; last state {state}")

    def asked(self, rid, login_id, title):
        return self.until(rid, login_id, lambda s: s["prompt"] and s["prompt"]["title"].startswith(title))["prompt"]

    def over(self, rid, login_id):
        return self.until(rid, login_id, lambda s: s["done"] and s["finished_at"])


@contextmanager
def world(root: Path, **options):
    seed.write_clis(root)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", f"{root / 'bin'}:/usr/bin:/bin")
        mp.setenv("HOME", str(root / "home"))
        mp.setenv("GARUDA_GLOBAL_SETTINGS", str(root / "global" / "settings.yaml"))
        seed.write_config()
        this = World(root, **options)
        mp.setattr(login_probe, "_run", this.probe)
        # PATH holds only the stand-ins, so the version and refresh probes find nothing else.
        mp.setattr(catalog, "_run_probe", REAL_CATALOG_RUN)
        try:
            yield this
        finally:
            if this.ctx.logins is not None:
                this.ctx.logins.close()


@pytest.fixture
def here(tmp_path):
    with world(tmp_path) as this:
        yield this


# --- the page's data ------------------------------------------------------------------------


def test_reading_the_page_checks_nothing_and_says_so(here):
    cards = here.cards()
    assert cards["claude"]["state"] == "unknown" and cards["claude"]["why"] == "not_checked"
    assert cards["pi"]["state"] == "not_installed"
    here.call("/api/providers/refresh", {})
    cards = here.cards()
    assert {rid: c["state"] for rid, c in cards.items()} == {
        "claude": "ready", "codex": "ready", "opencode": "signed_out", "cursor": "signed_out",
        "goose": "unknown", "omp": "unknown", "pi": "not_installed"}
    assert cards["goose"]["why"] == cards["omp"]["why"] == "no_check"
    assert cards["claude"]["roles"] == ["planner", "reviewer"]
    assert cards["codex"]["roles"] == ["coder"] and cards["codex"]["fallback_roles"] == ["planner"]


def test_every_harness_has_a_way_in_a_way_out_and_an_install_step(here):
    for rid, card in here.cards().items():
        for action in ("login", "logout"):
            guide = card["manual"][action]
            assert card["commands"][action] or (guide["text"] and guide["command"]), (rid, action)
        assert connections.INSTALL[rid], rid
    pi = here.cards()["pi"]
    assert [step["program"] for step in pi["install"]] == ["pi", "pi-acp"]


def test_install_steps_name_the_adapter_versions_the_manifests_pin():
    setups = {d["runtime_id"]: d["setup"] for d in builtin_manifest_dicts() if d["runtime_id"] != "native"}
    for rid, steps in connections.INSTALL.items():
        for _what, command, program in steps:
            if program.endswith("-acp"):
                assert command.removeprefix("npm install -g ") in setups[rid], (rid, command)


def test_only_the_missing_program_is_offered(here, tmp_path):
    (tmp_path / "bin" / "codex-acp").unlink()
    card = here.cards()["codex"]
    assert card["state"] == "not_installed" and card["can_log_in"] is True
    assert [step["program"] for step in card["install"]] == ["codex-acp"]


def test_a_changed_manifest_gets_no_vendor_steps(here):
    """A user's own runtime under a shipped id starts another program: the vendor's install
    and sign-out steps are not claimed for it."""
    here.ctx.extra["manifests"] = [{"runtime_id": "goose", "kind": "acp", "command": ["my-goose"],
                                    "version": "1", "setup": "Ask the platform team."}]
    card = here.cards()["goose"]
    assert card["install"] == [] and card["setup"] == "Ask the platform team."
    assert card["manual"] == {"login": None, "logout": None}


def test_a_key_is_reported_by_name_never_by_value(here, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "value-" + "that-must-not-leave")
    here.ctx.live = None
    payload = here.call("/api/connections")[1]
    row = next(r for r in payload["keys"] if "OPENROUTER_API_KEY" in r["names"])
    assert row["state"] == "ready" and "must-not-leave" not in json.dumps(payload)


def test_a_read_only_dashboard_shows_the_page_and_refuses_every_change(tmp_path):
    with world(tmp_path, allow_run=False) as here:
        assert here.call("/api/connections")[1]["can_write"] is False
        for body in ({"action": "login"}, {"action": "logout"}, {"action": "logout", "while_running": True},
                     {"action": "device-login"}):
            assert here.call("/api/runtimes/claude/login", body)[0] == 503
        assert here.answer("claude", "0" * 32, choose="x")[0] == 503
        assert here.ctx.logins is None and (here.home / "claude-in").exists()


# --- in and out -------------------------------------------------------------------------------


def test_out_and_in_again_with_a_code(here):
    done = here.over("claude", here.start("claude", "logout"))
    assert done["state"] == "succeeded" and done["login_check"]["state"] == "logged_out"
    assert here.cards()["claude"]["state"] == "signed_out"
    login = here.start("claude")
    state = here.until("claude", login, lambda s: s["awaiting_input"])
    assert state["sign_in_link"].startswith("https://claude.example.test/")
    here.answer("claude", login, text="demo-ok")
    assert here.over("claude", login)["login_check"]["state"] == "authenticated"
    assert here.cards()["claude"]["state"] == "ready"


def test_a_device_login_shows_its_code(here):
    here.over("codex", here.start("codex", "logout"))
    login = here.start("codex", "device-login")
    state = here.until("codex", login, lambda s: s["codes"])
    assert state["codes"] == ["Q7RT-9KDMP"] and state["sign_in_link"] == "https://auth.example.test/codex/device"
    (here.home / "codex-code-entered").touch()
    assert here.over("codex", login)["state"] == "succeeded"


def test_the_page_to_open_is_never_this_computers_own(here):
    login = here.start("codex")
    state = here.until("codex", login, lambda s: s["sign_in_link"])
    assert state["sign_in_link"].startswith("https://auth.example.test/")
    assert here.call("/api/runtimes/codex/login/cancel", {"login_id": login})[0] == 200
    done = here.over("codex", login)
    assert done["state"] == "cancelled" and done["login_check"]["state"] == "authenticated"


def test_an_arrow_key_menu_is_answered_by_naming_an_option(here):
    login = here.start("opencode")
    assert here.asked("opencode", login, "Select integration")["options"] == ["OpenCode", "OpenAI", "GitHub Copilot"]
    status, refusal = here.answer("opencode", login, choose="Not there")
    assert status == 409 and refusal["error"]["code"] == "no_such_option"
    assert here.answer("opencode", login, text="OpenAI")[0] == 409  # a menu takes no typed line
    here.answer("opencode", login, choose="GitHub Copilot")
    here.asked("opencode", login, "Select login method")
    here.answer("opencode", login, choose="Sign in with an account")
    assert here.over("opencode", login)["login_check"]["state"] == "authenticated"
    login = here.start("opencode", "logout")
    here.asked("opencode", login, "Select an account")
    here.answer("opencode", login, choose="OpenAI")
    assert here.over("opencode", login)["state"] == "succeeded"
    assert here.cards()["opencode"]["state"] == "signed_out"


def test_cancelling_a_logout_menu_changes_nothing(here):
    (here.home / "opencode-in").touch()
    login = here.start("opencode", "logout")
    here.asked("opencode", login, "Select an account")
    here.call("/api/runtimes/opencode/login/cancel", {"login_id": login})
    done = here.over("opencode", login)
    assert done["state"] == "cancelled" and done["login_check"]["state"] == "authenticated"


def test_a_logout_nobody_finishes_times_out(tmp_path):
    with world(tmp_path, timeout=1.0) as here:
        (here.home / "opencode-in").touch()
        done = here.over("opencode", here.start("opencode", "logout"))
        assert done["state"] == "timed_out" and done["login_check"]["state"] == "authenticated"


def test_a_numbered_list_both_ways_ends_unknown_without_a_check(here):
    for action, title, choice in (("login", "Select a provider", "OpenAI"),
                                  ("logout", "Select a provider to logout", "Anthropic")):
        login = here.start("omp", action)
        assert choice in here.asked("omp", login, title)["options"]
        here.answer("omp", login, choose=choice)
        done = here.over("omp", login)
        assert done["state"] == "succeeded" and done["login_check"]["state"] == "no_probe"
        assert here.cards()["omp"]["state"] == "unknown"  # never "logged in" or "logged out"


def test_a_failed_login_says_what_the_tool_said(here):
    done = here.over("cursor", here.start("cursor"))
    assert done["state"] == "failed" and "connection refused" in done["error"]


def test_one_answer_at_a_time(here):
    login = here.start("opencode")
    here.asked("opencode", login, "Select integration")
    for body in ({}, {"text": "a", "choose": "OpenAI"}, {"keys": "\x1b[B"}):
        assert here.answer("opencode", login, **body)[0] == 400


# --- guarantees, each with the bug it must catch -------------------------------------------------


def _a_logout_that_did_nothing(root):
    with world(root) as here:
        (here.home / "codex-stuck").touch()
        done = here.over("codex", here.start("codex", "logout"))
        assert done["exit_code"] == 0 and done["login_check"]["state"] == "authenticated"
        assert done["state"] == "failed", "a logout that did nothing reads as done"
        assert here.cards()["codex"]["state"] == "ready"


def test_a_logout_that_did_not_take_effect_never_reads_as_logged_out(tmp_path):
    assert_catches(_a_logout_that_did_nothing, Fault(
        "the command's exit code decides",
        lambda mp: mp.setattr(runtime_login.LoginManager, "_verdict", staticmethod(
            lambda session, code, check: (runtime_login.SUCCEEDED if code == 0 else runtime_login.FAILED, None))),
        "reads as done"), tmp_path)


def _logout_under_a_running_flow(root):
    with world(root) as here:
        seed.write_running_flow(root / "sessions")
        assert [run["name"] for run in here.cards()["codex"]["active"]] == ["the flow pair"]
        status, refusal = here.call("/api/runtimes/codex/login", {"action": "logout"})
        assert status == 409 and refusal["error"]["code"] == "runtime_in_use", "logged out under a running flow"
        assert "the flow pair" in refusal["error"]["message"] and (here.home / "codex-in").exists()
        assert here.call("/api/runtimes/codex/login", {"action": "logout", "while_running": "yes"})[0] == 400
        assert here.over("codex", here.start("codex", "logout", while_running=True))["state"] == "succeeded"
        # A harness the flow does not use, and a login, are not held back.
        assert here.start("cursor", "logout")


def test_a_logout_during_a_running_flow_asks_first(tmp_path):
    assert_catches(_logout_under_a_running_flow, Fault(
        "running work is not looked at", lambda mp: mp.setattr(connections, "in_use", lambda ctx, rid: []),
        "logged out under a running flow"), tmp_path)


def _an_api_key_question(root):
    with world(root) as here:
        login = here.start("opencode")
        here.asked("opencode", login, "Select integration")
        here.answer("opencode", login, choose="OpenAI")
        here.asked("opencode", login, "Select login method")
        here.answer("opencode", login, choose="API key")
        prompt = here.asked("opencode", login, "Enter your API key")
        status, refusal = here.answer("opencode", login, text="k" * 20)
        assert status == 409, "the browser sent a key"
        assert prompt["kind"] == "secret" and refusal["error"]["code"] == "secret_input"


def test_a_question_for_a_key_is_never_answered_from_the_browser(tmp_path):
    import re

    from garuda.interfaces.web import terminal_prompts

    assert_catches(_an_api_key_question, Fault(
        "a key reads as any other question",
        lambda mp: mp.setattr(terminal_prompts, "_SECRET", re.compile(r"(?!)")),
        "the browser sent a key"), tmp_path)


# --- what a screen asks ----------------------------------------------------------------------------


@pytest.mark.parametrize(("screen", "kind"), [
    ("Paste code here if prompted > ", "text"),
    ("◆  Paste the authorization code\n│  _\n└", "text"),
    ("◆  Enter your OpenAI API key\n│  _\n└", "secret"),
    ("Password: ", "secret"),
    ("Set ANTHROPIC_API_KEY: ", "secret"),
    ("GitHub personal access token: ", "secret"),
    ("Press any key to continue", "text"),
    ("◆  Pick some\n│  ◻ One\n│  ◻ Two\n└", "unsupported"),
    ("◆  Continue?\n│  ● Yes / ○ No\n└", "choice"),
    ("Pick:\n  1. One\n  2. Two\nEnter number (1-2): ", "choice"),
])
def test_what_a_screen_asks(screen, kind):
    assert prompt_in(screen)["kind"] == kind


@pytest.mark.parametrize("screen", ["", "Waiting for the browser...", "◇  Select integration\n│  OpenAI\n└  Done",
                                    "Successfully logged in"])
def test_a_screen_that_asks_nothing(screen):
    assert prompt_in(screen) is None


def test_a_menus_marked_row_may_carry_a_hint():
    prompt = prompt_in("◆  Select\n│  ○ OpenCode\n│  ● OpenAI (work)\n└")
    assert runtime_login._row(prompt, "OpenAI") == 1 and runtime_login._row(prompt, "Open") is None
