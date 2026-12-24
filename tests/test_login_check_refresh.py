"""A login check never loses a login that is near expiry (#1257).

Claude Code's status command starts a refresh it does not wait for, so Garuda finishes the
safe one (:mod:`garuda.acp.login_refresh`) first. Every test uses a fake CLI that behaves
the same way, and a scratch ``HOME`` holding a fake login; tripwires named like the real
CLIs come first on ``PATH`` and fail the test if anything runs them.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from garuda.acp import login_refresh as lr
from garuda.acp.catalog import discover
from garuda.acp.login_probe import LoginState, cached_login, cached_reason, probe_login
from garuda.runtime.protocol import AuthStatus
from garuda.runtime.registry import RuntimeRegistry, parse_global_manifests

#: ``refresh`` saves the new login before it exits; ``status`` spends it and does not.
FAKE = r'''
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ["HOME"])
def log(line):
    with open(home / "calls", "a") as handle:
        handle.write(line + "\n")
login = json.loads((home / "login.json").read_text())
near = login["kind"] == "plan" and login["expires"] - time.time() < 300
command = sys.argv[1]
if command == "--version":
    print(login["version"] + " (Fake)")
elif command == "status":
    log("status")
    if near:
        log("lost")
    print("logged-in" if login["kind"] != "none" else "logged-out")
    sys.exit(login["kind"] == "none")
elif command == "other":
    log("other")
    print("logged-in")
else:
    log("refresh")
    if near:
        log("spent")
        while login["slow"] and not (home / "release").exists():
            time.sleep(0.02)
        login["expires"] = time.time() + 28800
        (home / "login.tmp").write_text(json.dumps(login))
        os.replace(home / "login.tmp", home / "login.json")
    if login["kind"] == "none" and login["refuses"]:
        print("Not logged in")
        sys.exit(1)
    print("answer: " + {"plan": "plan in use"}.get(login["kind"], "cost 0"))
'''


class Login:
    def __init__(self, home):
        self.home = home

    def set(self, left=28800, *, kind="plan", slow=False, refuses=False, version="2.1.330"):
        (self.home / "login.json").write_text(json.dumps(
            {"expires": time.time() + left, "kind": kind, "slow": slow, "refuses": refuses,
             "version": version}))

    def left(self):
        return json.loads((self.home / "login.json").read_text())["expires"] - time.time()

    def calls(self):
        path = self.home / "calls"
        return path.read_text().split() if path.exists() else []

    def release(self):
        (self.home / "release").touch()
        assert lr._RUNS["claude"].process.wait(20) == 0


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
        "status_argv": ["fakecli", "status"], "logged_in_pattern": "plan in use",
        "no_login_pattern": "Not logged in", "done_pattern": "answer",
        "version_argv": ["fakecli", "--version"],
        "version_pattern": r"^(\d+)\.(\d+)\.(\d+) \(Fake\)", "min_version": [2, 1, 330]})
    monkeypatch.setattr(lr, "_RUNS", {})
    fake = Login(home)
    fake.set()
    yield fake
    (home / "release").touch()
    for run in lr._RUNS.values():
        if run.process is not None:
            run.process.wait(20)
            lr._settle(run, lr.HARNESSES["claude"])
    assert not (tmp_path / "tripped").exists(), (tmp_path / "tripped").read_text()
    assert "lost" not in fake.calls()  # in every test: no check started an unwaited refresh


def _manifest(argv=("fakecli", "status"), rid="claude", command=("fakecli",)):
    (manifest,) = parse_global_manifests([{
        "runtime_id": rid, "kind": "acp", "command": list(command), "version": "1",
        "auth_probe": {"argv": list(argv), "authenticated_pattern": "logged-in",
                       "unauthenticated_pattern": "logged-out"}}], source="test")
    return manifest


def _found(manifest, **kwargs):
    return next(r for r in discover([manifest], **kwargs) if r.runtime_id == manifest.runtime_id)


def _check(timeout=10.0):
    return probe_login(_manifest(), timeout=timeout, cache_ttl=0)


@pytest.mark.parametrize("left", [28800, 303], ids=["hours-left", "just-over-five-minutes"])
def test_a_login_not_near_expiry_is_read_from_the_refresh_command_alone(login, left):
    """A status command run a few seconds later could find the login under five minutes."""
    login.set(left)
    assert _check() is LoginState.AUTHENTICATED
    assert _found(_manifest()).auth is AuthStatus.AUTHENTICATED
    assert login.calls() == ["refresh"]  # shared by both checks; no status command


@pytest.mark.parametrize("left", [120, -60], ids=["near-expiry", "expired"])
def test_a_login_near_or_past_expiry_is_saved_before_the_check_answers(login, left):
    login.set(left)
    assert _check() is LoginState.AUTHENTICATED
    assert login.calls() == ["refresh", "spent"] and login.left() > 28000


def test_a_slow_answer_reads_cannot_tell_and_the_next_check_gets_it(login):
    login.set(60, slow=True)
    assert _check(timeout=1.0) is LoginState.CANNOT_TELL
    manifest = _manifest()
    assert cached_login(manifest)[0] is LoginState.CANNOT_TELL
    assert "did not finish within 1 seconds and was left running" in cached_reason(manifest)
    assert lr._RUNS["claude"].process.poll() is None
    login.release()
    assert login.left() > 28000
    assert _check() is LoginState.AUTHENTICATED and cached_reason(manifest) is None
    assert login.calls() == ["refresh", "spent"]


def test_a_hanging_endpoint_is_waited_for_once_and_never_doubled(login):
    login.set(-60, slow=True)
    record = _found(_manifest(), probe_timeout=1.0)
    assert record.available and record.auth is AuthStatus.UNKNOWN
    assert any(w.startswith("login not checked: `fakecli` did not finish") for w in record.warnings)
    started = time.monotonic()
    assert [_check(timeout=1.0) for _ in range(3)] == [LoginState.CANNOT_TELL] * 3
    assert time.monotonic() - started < 1
    assert login.calls() == ["refresh", "spent"]
    process = lr._RUNS["claude"].process
    # Its own session: neither a Ctrl-C nor the end of the check reaches it.
    assert process.poll() is None and os.getsid(process.pid) == process.pid


def test_checks_at_once_share_one_refresh(login):
    login.set(-60)
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: lr.before_status(["fakecli", "status"], timeout=20),
                                range(8)))
    assert answers == [lr.Before(True)] * 8
    assert login.calls() == ["refresh", "spent"]


@pytest.mark.parametrize("version,why", [("2.1.329", "`fakecli` is older than 2.1.330"),
                                         ("odd", "`fakecli` did not report its version")])
def test_an_unproved_version_reads_cannot_tell_and_runs_neither_command(login, version, why):
    login.set(-60, version=version)
    assert _check() is LoginState.CANNOT_TELL and cached_reason(_manifest()) == why
    assert f"login not checked: {why}" in _found(_manifest()).warnings
    assert login.calls() == []


def test_cannot_tell_never_refuses_a_run(login):
    from garuda.agents.fallbacks import _skip_reason
    from garuda.agents.setup import RuntimeCatalog
    from garuda.interfaces.role_execution import login_refusal

    catalog = RuntimeCatalog(RuntimeRegistry([_manifest()]))
    login.set(version="2.0.0")
    assert login_refusal(catalog, "claude", None) is None
    assert _skip_reason(catalog, "claude", limit_check=lambda _rid: False) is None
    login.set(kind="none")
    lr.forget(["fakecli", "status"])
    assert login_refusal(catalog, "claude", None).startswith("harness.logged_out")
    assert _skip_reason(catalog, "claude", limit_check=lambda _rid: False) == "harness.logged_out"


@pytest.mark.parametrize("kind,refuses,state", [
    ("none", False, LoginState.LOGGED_OUT), ("none", True, LoginState.LOGGED_OUT),
    ("key", False, LoginState.AUTHENTICATED)])
def test_without_a_subscription_login_the_status_command_decides(login, kind, refuses, state):
    login.set(kind=kind, refuses=refuses)
    assert _check() is state
    assert _check() is state
    # Each status command directly follows its own refresh command, never an old answer.
    assert login.calls() == ["refresh", "status"] * 2


def test_a_check_after_a_login_or_logout_does_not_reuse_the_old_answer(login):
    assert _check() is LoginState.AUTHENTICATED
    login.set(kind="none")
    lr.forget(["fakecli", "status"])
    assert _check() is LoginState.LOGGED_OUT


def test_forgetting_a_running_refresh_waits_for_it_then_asks_again(login):
    login.set(-60, slow=True)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(lr.before_status, ["fakecli", "status"], timeout=20)
        until = time.monotonic() + 15
        while "spent" not in login.calls() and time.monotonic() < until:
            time.sleep(0.02)
        lr.forget(["fakecli", "status"])
        time.sleep(0.3)
        assert login.calls().count("refresh") == 1  # never two at once
        (login.home / "release").touch()
        assert waiting.result(20) == lr.Before(True)
    assert login.calls() == ["refresh", "spent", "refresh"]


def test_another_harness_runs_its_status_command_as_before(login, monkeypatch):
    login.set(-60)
    manifest = _manifest(("fakecli", "other"), rid="codex")
    monkeypatch.setattr(lr, "_begin", lambda *a, **k: pytest.fail("no refresh here"))
    assert probe_login(manifest, cache_ttl=0) is LoginState.AUTHENTICATED
    assert _found(manifest).auth is AuthStatus.AUTHENTICATED
    assert login.calls() == ["other", "other"]
    assert not lr.can_refresh(["codex", "login", "status"]) and not lr.can_refresh([])


def test_a_cli_named_by_path_is_refreshed_with_that_copy(login, tmp_path):
    exe = str(tmp_path / "bin" / "fakecli")
    login.set(-60)
    assert probe_login(_manifest((exe, "status"), rid="mine"), cache_ttl=0) is LoginState.AUTHENTICATED
    assert login.calls() == ["refresh", "spent"] and list(lr._RUNS) == [exe]


def test_doctor_says_why_it_cannot_tell(login):
    from garuda.agents.setup import RuntimeCatalog
    from garuda.interfaces.onboarding import _harness_diagnostics
    from garuda.interfaces.web.providers import login_readings

    login.set(version="2.0.0")
    catalog = RuntimeCatalog(RuntimeRegistry([_manifest()]))
    (found,) = [d for d in _harness_diagnostics(catalog, {"claude"})]
    assert (found.code, found.level) == ("harness.login_unknown", "warning")
    assert "login not checked: `fakecli` is older than 2.1.330" in found.message
    reading = login_readings([_manifest()])["claude"]
    assert (reading["state"], reading["reason"]) == ("cannot_tell", "`fakecli` is older than 2.1.330")


def test_doctor_waits_longer_for_a_check_that_may_refresh(login, monkeypatch):
    """It exits after one check, so a late answer would never be read."""
    from garuda.agents.setup import RuntimeCatalog
    from garuda.interfaces.onboarding import REFRESH_WAIT_SEC, _harness_diagnostics

    waits, real = [], lr.before_status
    monkeypatch.setattr(lr, "before_status", lambda argv, *, timeout: (
        waits.append(timeout), real(argv, timeout=timeout))[1])
    catalog = RuntimeCatalog(RuntimeRegistry([_manifest()]))
    (found,) = _harness_diagnostics(catalog, {"claude"})
    assert found.code == "harness.ok" and waits[-1] == REFRESH_WAIT_SEC


def test_the_owned_fallback_probe_runs_no_command_that_can_refresh(login):
    """Everything that probe starts is killed when it ends, detached or not."""
    from garuda.agents import fallback_probe
    from garuda.agents.setup import RuntimeCatalog
    from garuda.runtime.role_request import freeze_acp

    catalog = RuntimeCatalog(RuntimeRegistry([_manifest()]))
    payload = {"choices": [{"runtime_id": "claude", "model_id": None, "confined": False}],
               "manifests": [freeze_acp(catalog, "claude")]}
    assert fallback_probe.decide({**payload, "logins": {"claude": "logged_out"}})["reasons"] == "a"
    assert fallback_probe.decide({**payload, "logins": {"claude": "cannot_tell"}})["index"] == 0
    assert login.calls() == []


@pytest.mark.skipif(sys.platform != "linux", reason="the owned probe needs Linux supervision")
async def test_an_owned_flow_step_leaves_a_slow_refresh_running(login, tmp_path, monkeypatch):
    from garuda.acp import login_probe
    from garuda.agents import fallback_probe
    from garuda.agents.setup import RuntimeCatalog
    from garuda.runtime.roles import RolePlan

    real = login_probe.probe_login
    monkeypatch.setattr(login_probe, "probe_login",
                        lambda manifest, **kwargs: real(manifest, timeout=1.0, **kwargs))
    login.set(-60, slow=True)
    catalog = RuntimeCatalog(RuntimeRegistry([_manifest(), _manifest(("fakecli", "other"), "spare")]))
    plans = tuple(RolePlan(role="coder", runtime_id=rid, kind="acp") for rid in ("claude", "spare"))

    async def race(work):
        return await work

    async def publish(_record):
        pass

    chosen = await fallback_probe.select_owned(
        plans, catalog, str(tmp_path), SimpleNamespace(race=race), no_edits=False, publish=publish)
    assert chosen.runtime_id == "claude" and chosen.fallback["skipped"] == []
    assert lr._RUNS["claude"].process.poll() is None  # outlived the probe
    await asyncio.to_thread(login.release)
    assert login.left() > 28000 and login.calls() == ["refresh", "spent"]


def test_the_shipped_patterns_and_status_commands():
    from garuda.acp.catalog import builtin_manifest_dicts

    shipped = json.loads(Path(lr.__file__).with_name("login_refresh.json").read_text())["claude"]
    probes = {d["runtime_id"]: d["auth_probe"]["argv"]
              for d in builtin_manifest_dicts() if d.get("auth_probe")}
    assert probes["claude"][:3] == shipped["status_argv"]
    # The first line of Claude Code 2.1.330's `/usage` answer, with a subscription and without.
    text = "You are currently using your subscription to power your Claude Code usage"
    answer = json.dumps({"result": text + "\n\nCurrent session: 4% used", "local_command": "usage"})
    assert re.search(shipped["done_pattern"], answer)
    assert re.search(shipped["logged_in_pattern"], answer)
    assert re.search(shipped["logged_in_pattern"], answer.replace("subscription", "overages"))
    other = json.dumps({"result": "Total cost: $0.0000", "local_command": "usage"})
    assert not re.search(shipped["logged_in_pattern"], other)
    assert re.search(shipped["no_login_pattern"], "Not logged in \u00b7 Please run /login")
