"""flows.keep_awake: a sleep inhibitor held while a flow runs (#1050).

Fake ``caffeinate`` / ``systemd-inhibit`` scripts on PATH log their pid and argv;
nothing real is inhibited and no model or network is used.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
import types

import pytest

from garuda.runtime import keep_awake

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(keep_awake, "_depth", 0)
    monkeypatch.setattr(keep_awake, "_proc", None)
    monkeypatch.setattr(keep_awake, "_warned", set())


def _settings(tmp_path, monkeypatch, body: str | None):
    path = tmp_path / "settings.yaml"
    if body is not None:
        path.write_text(body)
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(path))
    return path


def _fake_tools(tmp_path, monkeypatch, platform="darwin"):
    """Fake inhibitors on an otherwise empty PATH; returns the log path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "inhibitor.log"
    (bin_dir / "caffeinate").write_text(
        f'#!/bin/sh\necho "$$ caffeinate $*" >> "{log}"\nexec sleep 60\n')
    # Drops its own --options and runs the given command, like the real one.
    (bin_dir / "systemd-inhibit").write_text(textwrap.dedent(f"""\
        #!/bin/sh
        echo "$$ systemd-inhibit $*" >> "{log}"
        while [ "${{1#--}}" != "$1" ]; do shift; done
        exec "$@"
        """))
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(sys, "platform", platform)
    return log


def _wait_log(log, timeout=10.0) -> list[str]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if log.exists() and log.read_text().strip():
            return log.read_text().splitlines()
        time.sleep(0.02)
    raise AssertionError("the inhibitor never started")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie of a reaped child would not reach here; an unreaped one counts as gone.
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return True


def _wait_dead(pid: int, timeout=10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


# --- settings ---------------------------------------------------------------------------


def test_parse_settings():
    assert keep_awake.parse_settings(None) is False
    assert keep_awake.parse_settings({}) is False
    assert keep_awake.parse_settings({"keep_awake": True}) is True
    for bad in ("yes", {"keep_awake": "yes"}, {"keep_awake": 1}, {"other": True}):
        with pytest.raises(ValueError):
            keep_awake.parse_settings(bad)


def test_invalid_setting_is_off_at_run_time(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: maybe\n")
    assert keep_awake.enabled() is False
    _settings(tmp_path, monkeypatch, "flows: [\n")
    assert keep_awake.enabled() is False


# --- start and release --------------------------------------------------------------------


def test_finish_starts_then_releases_the_inhibitor(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    with keep_awake.hold():
        pid, *argv = _wait_log(log)[0].split()
        assert argv == ["caffeinate", "-i", "-w", str(os.getpid())]
        assert _alive(int(pid))
    assert not _alive(int(pid))
    assert keep_awake._proc is None


def test_linux_uses_systemd_inhibit_and_releases_the_watcher(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch, platform="linux")
    with keep_awake.hold():
        pid, *argv = _wait_log(log)[0].split()
        assert argv[0] == "systemd-inhibit" and "--mode=block" in argv
        assert argv[-1] == str(os.getpid())
    assert not _alive(int(pid))


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_stop_and_error_release_the_inhibitor(tmp_path, monkeypatch, error):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    with pytest.raises(error):
        with keep_awake.hold():
            pid = int(_wait_log(log)[0].split()[0])
            raise error()
    assert not _alive(pid)


def test_nested_holds_share_one_inhibitor(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    with keep_awake.hold():
        pid = int(_wait_log(log)[0].split()[0])
        with keep_awake.hold():
            pass
        assert _alive(pid)  # the outer flow still holds it
    assert not _alive(pid)
    assert len(log.read_text().splitlines()) == 1


_CHILD = textwrap.dedent("""\
    import asyncio, sys
    from garuda.runtime import keep_awake
    from garuda.interfaces.main import _terminable

    keep_awake._WATCH_INTERVAL = 0.1
    sys.platform = PLATFORM  # after the imports: only the inhibitor choice follows it

    async def flow():
        with keep_awake.hold():
            print("ready", flush=True)
            await asyncio.sleep(60)

    try:
        asyncio.run(_terminable(flow, []))
    except asyncio.CancelledError:
        sys.exit(143)
    """)


def _child(tmp_path, monkeypatch, platform):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch, platform=platform)
    script = tmp_path / "child.py"
    script.write_text(f"PLATFORM = {platform!r}\n" + _CHILD)
    env = {**os.environ, "PYTHONPATH": REPO}
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, env=env,
                            text=True)
    assert proc.stdout.readline().strip() == "ready"
    pid, *argv = _wait_log(log)[0].split()
    assert argv[-1] == str(proc.pid)
    return proc, int(pid)


def test_sigterm_releases_the_inhibitor(tmp_path, monkeypatch):
    proc, pid = _child(tmp_path, monkeypatch, "darwin")
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=20)
    assert _wait_dead(pid)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc and sh")
def test_hard_kill_ends_the_linux_watcher(tmp_path, monkeypatch):
    proc, pid = _child(tmp_path, monkeypatch, "linux")
    proc.kill()
    proc.wait(timeout=20)
    # The watcher shell is reparented; it ends by itself once the flow's pid is gone.
    assert _wait_dead(pid)


# --- missing tool and flag off ------------------------------------------------------------


def test_missing_tool_is_one_info_line_not_an_error(tmp_path, monkeypatch, capsys):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(sys, "platform", "darwin")
    with keep_awake.hold():
        pass
    with keep_awake.hold():
        pass
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and "caffeinate" in err[0]


@pytest.mark.parametrize("body", [None, "", "flows:\n  keep_awake: false\n", "other: 1\n"])
def test_flag_off_starts_nothing(tmp_path, monkeypatch, capsys, body):
    _settings(tmp_path, monkeypatch, body)
    log = _fake_tools(tmp_path, monkeypatch)

    def refuse(*a, **k):
        raise AssertionError("nothing may be looked up or started with the flag off")

    monkeypatch.setattr(keep_awake.subprocess, "Popen", refuse)
    monkeypatch.setattr(keep_awake.shutil, "which", refuse)
    with keep_awake.hold():
        pass
    assert not log.exists()
    assert capsys.readouterr().err == ""


# --- wiring -------------------------------------------------------------------------------


def test_flow_runner_run_holds_the_inhibitor(tmp_path, monkeypatch):
    from garuda.flows import engine

    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    seen = {}

    async def _run(**kwargs):
        seen["kwargs"] = kwargs
        seen["pid"] = int(_wait_log(log)[0].split()[0])
        return "result"

    runner = types.SimpleNamespace(_run=_run)
    assert asyncio.run(engine.FlowRunner.run(runner, resume=True)) == "result"
    assert seen["kwargs"] == {"resume": True, "checked_checkpoint": None, "crash": None}
    assert not _alive(seen["pid"])


def test_flow_runner_run_with_flag_off_starts_nothing(tmp_path, monkeypatch):
    from garuda.flows import engine

    _settings(tmp_path, monkeypatch, None)
    log = _fake_tools(tmp_path, monkeypatch)

    async def _run(**kwargs):
        return "result"

    assert asyncio.run(engine.FlowRunner.run(types.SimpleNamespace(_run=_run))) == "result"
    assert not log.exists()


def test_check_phase_rerun_on_resume_holds_the_inhibitor(tmp_path, monkeypatch):
    # flow resume of a flow interrupted during its checks: _execute(rerun_checks=True)
    # calls FlowRunner.rerun_checks, which does not go through run.
    from garuda.flows import engine

    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    seen = {}

    async def _rerun_checks():
        seen["pid"] = int(_wait_log(log)[0].split()[0])
        return "result"

    runner = types.SimpleNamespace(_rerun_checks=_rerun_checks)
    assert asyncio.run(engine.FlowRunner.rerun_checks(runner)) == "result"
    assert not _alive(seen["pid"])


def test_every_public_flow_runner_entry_point_holds_the_inhibitor():
    # Guard against a future entry point that bypasses the hold.
    import inspect

    from garuda.flows import engine

    entries = [name for name, fn in inspect.getmembers(engine.FlowRunner)
               if not name.startswith("_") and inspect.iscoroutinefunction(fn)]
    assert {"run", "rerun_checks"} <= set(entries)
    for name in entries:
        assert "keep_awake.hold()" in inspect.getsource(getattr(engine.FlowRunner, name)), name


def test_inhibitor_that_exits_early_is_reported_and_restarted(tmp_path, monkeypatch, capsys):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    with keep_awake.hold():
        first = int(_wait_log(log)[0].split()[0])
        os.kill(first, signal.SIGKILL)  # killed from outside (or refused by polkit)
        keep_awake._proc.wait(timeout=10)
        with keep_awake.hold():  # a second flow in the same host
            end = time.monotonic() + 10
            while len(lines := log.read_text().splitlines()) < 2 and time.monotonic() < end:
                time.sleep(0.02)
            assert len(lines) == 2
            second = int(lines[1].split()[0])
            assert _alive(second)
    assert not _alive(second)
    err = capsys.readouterr().err
    assert "exited early" in err and err.count("\n") == 1


def test_release_does_not_wait_long_for_an_inhibitor_ignoring_sigterm(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    (tmp_path / "bin" / "caffeinate").write_text(
        f'#!/bin/sh\ntrap "" TERM\necho "$$ caffeinate $*" >> "{log}"\n'
        'while :; do sleep 0.1; done\n')
    with keep_awake.hold():
        pid = int(_wait_log(log)[0].split()[0])
        started = time.monotonic()
    assert time.monotonic() - started < 2 * keep_awake._RELEASE_WAIT + 0.5
    assert _wait_dead(pid)


def test_usage_limit_wait_holds_the_inhibitor(tmp_path, monkeypatch):
    from garuda.flows import checked_quota, service

    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    seen = {}

    async def wait(store, pause, notify):
        seen["pid"] = int(_wait_log(log)[0].split()[0])
        return False  # stopped while waiting

    monkeypatch.setattr(checked_quota, "pending", lambda *a, **k: object())
    monkeypatch.setattr(checked_quota, "wait", wait)
    stopped = types.SimpleNamespace(code=checked_quota.QUOTA_STOP)
    outcome = types.SimpleNamespace(flow=types.SimpleNamespace(stopped=stopped))
    owner = types.SimpleNamespace(store=None)
    result = asyncio.run(service.FlowExecutionService._quota_waits(owner, "f", outcome, None))
    assert result is outcome
    assert not _alive(seen["pid"])


def test_infrastructure_wait_holds_the_inhibitor(tmp_path, monkeypatch):
    from garuda.flows import infra_wait, service

    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    log = _fake_tools(tmp_path, monkeypatch)
    seen = {}

    async def wait(store, waiting, notify):
        seen["pid"] = int(_wait_log(log)[0].split()[0])
        return False  # stopped while waiting

    monkeypatch.setattr(infra_wait, "pending", lambda *a, **k: object())
    monkeypatch.setattr(infra_wait, "wait", wait)
    stopped = types.SimpleNamespace(code=infra_wait.STOP)
    outcome = types.SimpleNamespace(flow=types.SimpleNamespace(stopped=stopped))
    owner = types.SimpleNamespace(store=None)
    result = asyncio.run(service.FlowExecutionService._quota_waits(owner, "f", outcome, None))
    assert result is outcome
    assert not _alive(seen["pid"])


# --- doctor -------------------------------------------------------------------------------


def test_doctor_reports_inhibitor_availability(tmp_path, monkeypatch):
    from garuda.interfaces.onboarding import _keep_awake_diagnostic

    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n")
    _fake_tools(tmp_path, monkeypatch)
    found = _keep_awake_diagnostic()
    assert (found.code, found.level) == ("keep_awake.available", "info")
    assert "caffeinate" in found.message and "is on" in found.message

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    missing = _keep_awake_diagnostic()
    assert (missing.code, missing.level) == ("keep_awake.unavailable", "info")
    assert "caffeinate" in missing.fix


def test_doctor_flags_an_invalid_setting(tmp_path, monkeypatch):
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: yes please\n")
    out = _global_settings_diagnostics()
    assert [(d.code, d.level) for d in out] == [("settings.invalid", "error")]
    assert "flows" in out[0].message


def test_other_features_flows_keys_do_not_invalidate_keep_awake(tmp_path, monkeypatch):
    """Several features read the global ``flows`` entry (FLOWS_SETTING_KEYS); each
    validates only its own value, so a sibling key never turns keep-awake off."""
    from garuda.config.agent_home import FLOWS_SETTING_KEYS
    from garuda.flows import infra_wait
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    assert {"keep_awake", "branching"} <= FLOWS_SETTING_KEYS
    _settings(tmp_path, monkeypatch, "flows:\n  keep_awake: true\n  branching: true\n")
    assert keep_awake.parse_settings({"keep_awake": True, "branching": True}) is True
    assert keep_awake.enabled() is True
    assert _global_settings_diagnostics() == []
    # infra_wait is set per flow in garuda.yaml, never in settings.yaml: it and a
    # global flows entry are independent and both stay on.
    assert infra_wait.enabled({"steps": [], "infra_wait": True}) is True
    assert keep_awake.enabled() is True


@pytest.mark.parametrize("key", ["bogus", "infra_wait"])
def test_unknown_flows_key_is_still_reported(tmp_path, monkeypatch, key):
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    _settings(tmp_path, monkeypatch, f"flows:\n  keep_awake: true\n  {key}: 1\n")
    assert keep_awake.enabled() is False
    out = _global_settings_diagnostics()
    assert [(d.code, d.level) for d in out] == [("settings.invalid", "error")]
    assert "flows" in out[0].message and key in out[0].message
