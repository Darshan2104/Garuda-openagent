"""A harness refreshes its own login before a session locked to its copy starts (#1190).

:mod:`garuda.runtime.login_refresh` runs the harness's own command outside the lock.
Every test uses a fake CLI and a scratch ``HOME`` holding a fake login; tripwires named
like the real CLIs come first on ``PATH`` and fail the test if anything runs them. The
flow tests run the real checked flow service with the fake owned launcher of
tests/test_flow_owned_delegate_edit.py.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.flows.engine import StepResult
from garuda.runtime import login_refresh as lr
from tests.test_confined_copies import _config as _confined_config
from tests.test_confined_copies import confinable, linux
from tests.test_confined_copies import repo as _repo_fixture
from tests.test_flow_delegate_edit import _files
from tests.test_flow_owned_delegate_edit import (
    STEP,
    Owned,
    _closure,
    _install,
    _journal,
    _resume,
    _run,
    _table,
    _write_config,
)

repo = _repo_fixture

#: A harness CLI: ``--version``, or the refresh command. It refreshes a login with under
#: five minutes left; ``mode`` in the fake login file makes it fail, wait or answer oddly.
FAKE = r'''
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ["HOME"])
def log(line):
    with open(home / "calls", "a") as handle:
        handle.write(line + "\n")
login = json.loads((home / "login.json").read_text())
if sys.argv[1:] == ["--version"]:
    print(login.get("version", "2.1.330") + " (Fake)")
    sys.exit(0)
log("refresh " + os.getcwd())
if login["mode"] == "fail":
    sys.exit(3)
if login["expires"] - time.time() < 300:
    log("spent")
    while login["mode"] == "hang" and not (home / "release").exists():
        time.sleep(0.02)
    time.sleep(0.2)
    login["expires"] = time.time() + 28800
    (home / "login.tmp").write_text(json.dumps(login))
    os.replace(home / "login.tmp", home / "login.json")
print("nonsense" if login["mode"] == "odd" else '{"answer": "ok"}')
'''


class Login:
    def __init__(self, home):
        self.home = home

    def set(self, left, mode="ok", **extra):
        (self.home / "login.json").write_text(
            json.dumps({"expires": time.time() + left, "mode": mode, **extra}))

    def left(self):
        return json.loads((self.home / "login.json").read_text())["expires"] - time.time()

    def calls(self, kind="refresh"):
        path = self.home / "calls"
        lines = path.read_text().splitlines() if path.exists() else []
        return [line for line in lines if line.split()[0] == kind]


@pytest.fixture(autouse=True)
def login(tmp_path, monkeypatch):
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_dir.mkdir()
    (tmp_path / "fake.py").write_text(FAKE)
    scripts = {"fakecli": f'exec "{sys.executable}" "{tmp_path / "fake.py"}" "$@"'}
    for real in ("claude", "codex", "claude-agent-acp", "codex-acp"):
        scripts[real] = f'echo "$0 $@" >> "{tmp_path / "tripped"}"; exit 97'
    for name, body in scripts.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setitem(lr.HARNESSES, "claude", {
        "login": "fakecli login", "argv": ["fakecli", "refresh"],
        "done_pattern": '"answer"', "version_argv": ["fakecli", "--version"],
        "version_pattern": r"^(\d+)\.(\d+)\.(\d+) \(Fake\)", "min_version": [2, 1, 330]})
    monkeypatch.setattr(lr, "_RUNS", {})
    fake = Login(home)
    fake.set(28800)
    yield fake
    for run in lr._RUNS.values():  # a command a test left waiting
        (home / "release").touch()
        if run.process is not None:
            run.process.wait(20)
            lr._settle(run, lr.HARNESSES["claude"])  # removes its directory
    assert not (tmp_path / "tripped").exists(), (tmp_path / "tripped").read_text()


# --- the command ------------------------------------------------------------------------------


async def test_a_login_that_is_not_near_expiry_is_left_alone(login):
    login.set(3600)
    assert await lr.refresh("claude") is None
    assert len(login.calls()) == 1 and login.calls("spent") == []
    assert login.left() < 3601


@pytest.mark.parametrize("left", [120, -60], ids=["near-expiry", "expired"])
async def test_a_login_near_or_past_expiry_is_refreshed_and_saved_first(login, left):
    login.set(left)
    assert await lr.refresh("claude") is None
    assert len(login.calls("spent")) == 1 and login.left() > 28000


async def test_the_command_runs_in_an_empty_directory_that_is_removed(login):
    await lr.refresh("claude")
    cwd = Path(login.calls()[0].split(" ", 1)[1])
    assert cwd.name == "cwd" and cwd.parent.name.startswith("garuda-login-")
    assert not cwd.parent.exists()


@pytest.mark.parametrize("mode,why", [("fail", "`fakecli` exited 3"),
                                      ("odd", "`fakecli` gave an answer Garuda does not know")])
async def test_a_failed_refresh_says_why_and_never_raises(login, mode, why):
    login.set(3600, mode)
    assert await lr.refresh("claude") == why


async def test_a_refresh_that_hangs_is_left_running_and_never_doubled(login, monkeypatch):
    """Stopping it between the answer and the save would lose the login."""
    monkeypatch.setattr(lr, "TIMEOUT_SEC", 1.5)
    login.set(-60, "hang")
    problem = await lr.refresh("claude")
    process = lr._RUNS["claude"].process
    assert "did not finish within 1.5 seconds and was left running" in problem
    assert process.poll() is None
    # The next session does not start another beside it, nor wait again.
    started = time.monotonic()
    assert await lr.refresh("claude") == problem
    assert time.monotonic() - started < 1
    assert len(login.calls()) == 1
    (login.home / "release").touch()
    assert await asyncio.to_thread(process.wait, 20) == 0
    assert login.left() > 28000
    assert await lr.refresh("claude") is None and len(login.calls()) == 1


async def test_a_cancelled_wait_leaves_the_command_to_save_the_login(login):
    login.set(-60, "hang")
    task = asyncio.create_task(lr.refresh("claude"))
    while not login.calls("spent"):
        await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    process = lr._RUNS["claude"].process
    # Its own session: a Ctrl-C of the flow's terminal does not reach it either.
    assert process.poll() is None and os.getsid(process.pid) == process.pid
    (login.home / "release").touch()
    assert await asyncio.to_thread(process.wait, 20) == 0
    assert login.left() > 28000


async def test_sessions_that_start_together_share_one_refresh(login, monkeypatch):
    login.set(-60)
    assert await asyncio.gather(*(lr.refresh("claude") for _ in range(6))) == [None] * 6
    assert len(login.calls()) == len(login.calls("spent")) == 1
    # One that starts soon after reuses it; a later one checks again.
    await lr.refresh("claude")
    assert len(login.calls()) == 1
    monkeypatch.setattr(lr, "REUSE_SEC", 0.0)
    await lr.refresh("claude")
    assert len(login.calls()) == 2 and len(login.calls("spent")) == 1


@pytest.mark.parametrize("runtime_id", ["codex", "owned-acp", None])
async def test_a_harness_without_a_safe_command_runs_nothing(login, runtime_id):
    login.set(-60)
    assert await lr.refresh(runtime_id) is None
    assert login.calls() == [] and lr._RUNS == {}


@pytest.mark.parametrize("version,why", [("2.1.329", "`fakecli` is older than 2.1.330"),
                                         ("unknown", "`fakecli` did not report its version")])
async def test_an_unproved_version_never_runs_the_command(login, version, why):
    login.set(-60, version=version)
    assert await lr.refresh("claude") == why
    assert login.calls() == []
    login.set(-60, version="2.10.0")
    lr._RUNS.clear()
    assert await lr.refresh("claude") is None and len(login.calls()) == 1


async def test_a_missing_cli_is_a_reason_not_an_error(login, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    assert await lr.refresh("claude") == "`fakecli` did not report its version"


def test_the_shipped_commands():
    shipped = json.loads(Path(lr.__file__).with_name("login_refresh.json").read_text())
    claude = shipped["claude"]
    # Not `auth status`, which exits without waiting for its refresh to be saved.
    assert claude["argv"][:3] == ["claude", "-p", "/usage"]
    # A CLI that did not know the command would send it to a model: none exists.
    assert claude["argv"][claude["argv"].index("--model") + 1] == "garuda-no-model-call"
    assert json.loads(claude["argv"][-1]) == {"disableAllHooks": True}
    assert claude["min_version"] == [2, 1, 330]
    assert "argv" not in shipped["codex"] and shipped["codex"]["login"] == "codex login"


@pytest.mark.parametrize("cause,yes", [
    ({"code": "AcpRemoteError", "detail": "Authentication required"}, True),
    ({"code": "AcpRemoteError", "detail": "login required: sign in to the harness first"}, True),
    ({"code": "AcpRemoteError", "detail": "503 overloaded"}, False),
    ({"code": "AcpExitError", "detail": "Authentication required"}, False),
    ({"code": "AcpRemoteError", "detail": None}, False), (None, False)])
def test_only_the_harness_refusing_its_login_counts_as_expired(cause, yes):
    assert lr.expired(cause) is yes


# --- in a flow --------------------------------------------------------------------------------


def _config(**kwargs):
    """The confined split-build flow with Claude workers beside its Claude lead."""
    config = _confined_config(**kwargs)
    assert config["roles"]["coder"]["harness"] == "codex"
    config["roles"]["coder"]["harness"] = "claude"
    return config


async def _signed_out(launch, session):
    return StepResult(session, False, "", _closure(launch, session),
                      error="Authentication required", error_code="AcpRemoteError")


@confinable
async def test_each_locked_session_starts_after_a_refresh(repo, monkeypatch, login):
    monkeypatch.setattr(lr, "REUSE_SEC", 0.0)
    login.set(-60)
    left = []

    class Watching(Owned):
        async def __call__(self, launch):
            if launch.step_id != "review":
                left.append(login.left())
            return await super().__call__(launch)

    _install(monkeypatch, Watching(_table()))
    _write_config(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert len(left) == 4 and min(left) > 28000
    assert len(login.calls("spent")) == 1
    assert 3 <= len(login.calls()) <= 4  # the two workers may share one


@linux
@pytest.mark.parametrize("confined", [None, False])
async def test_with_the_setting_off_nothing_is_refreshed(repo, monkeypatch, login, confined):
    login.set(-60)
    launcher = Owned(_table(**{f"{STEP}:r1-web": _signed_out}))
    _install(monkeypatch, launcher)
    _write_config(_config(confined=confined))
    outcome = await _run(repo)
    assert login.calls() == [] and lr._RUNS == {}
    # A failed login reads exactly as before.
    assert outcome.flow.stopped.code == "flow.step_failed"
    assert "r1-web: its session failed" in str(outcome.flow.stopped)
    assert lr.EXPIRED not in str(outcome.flow.stopped)


@confinable
async def test_an_expired_worker_login_stops_resumably_and_names_the_command(
        repo, monkeypatch, login):
    login.set(-60, "fail")
    before = _files(repo)
    launcher = Owned(_table(**{f"{STEP}:r1-web": _signed_out}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    stopped = outcome.flow.stopped
    assert stopped.code == "flow.step_failed"
    for part in (lr.EXPIRED, "the claude login has expired", "`fakecli` exited 3",
                 "run `fakecli login`, then resume", "`garuda flow resume`"):
        assert part in str(stopped)
    assert _files(repo) == before
    # Logged in again, the resume runs only that worker again.
    login.set(28800)
    lr._RUNS.clear()
    launcher.table = _table()
    launcher.launches.clear()
    resumed = await _resume(outcome.flow.flow_session)
    assert resumed.flow.completed, resumed.flow.stopped
    assert launcher.ids() == [f"{STEP}:r1-web", f"{STEP}:lead-2", "review"]
    assert _journal(outcome.flow.flow_session)[:4] == [
        ("intent", STEP, 1), ("receipt", STEP, 1), ("intent", STEP, 2), ("receipt", STEP, 2)]
    files = _files(repo)
    assert files["src/web/b.py"] == "b = 2\n" and files["src/api/new.py"] == "n = 1\n"


@confinable
async def test_a_codex_worker_runs_no_command_and_names_its_own_login(repo, monkeypatch, login):
    monkeypatch.setattr(lr, "REUSE_SEC", 0.0)
    launcher = Owned(_table(**{f"{STEP}:r1-web": _signed_out}))
    _install(monkeypatch, launcher)
    _write_config(_confined_config())  # a Claude lead, Codex workers
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.step_failed"
    assert "the codex login has expired" in str(outcome.flow.stopped)
    assert "run `codex login`, then resume" in str(outcome.flow.stopped)
    assert len(login.calls()) == 1 and list(lr._RUNS) == ["claude"]  # the lead only


@confinable
async def test_an_expired_lead_login_stops_resumably_with_its_own_cause(
        repo, monkeypatch, login):
    launcher = Owned(_table(**{f"{STEP}:lead-1": _signed_out}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    stopped = outcome.flow.stopped
    assert stopped.code == "flow.step_failed" and stopped.cause["code"] == lr.EXPIRED
    assert "run `fakecli login`, then resume" in str(stopped)
    assert "refreshing it before the session" not in str(stopped)  # the command had answered
    receipt, = engine.receipts(SessionStore(), outcome.flow.flow_session)
    assert receipt["stop"]["cause"]["code"] == lr.EXPIRED
    launcher.table = _table()
    resumed = await _resume(outcome.flow.flow_session)
    assert resumed.flow.completed, resumed.flow.stopped


@confinable
async def test_a_login_failure_still_starts_the_session(repo, monkeypatch, login):
    """The access token may still be good: only the harness decides."""
    login.set(3600, "fail")
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
