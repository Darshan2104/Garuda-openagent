"""Blocking waits on background tasks, the foreground-sleep hint, and Docker,
remote and attached-container command timeouts that keep their partial output."""

import asyncio
import contextlib
import os
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest

from garuda.tools import background
from garuda.tools.background import BashBackgroundTool, TaskOutputTool
from garuda.tools.bash import SLEEP_HINT_MIN_SEC, BashTool, foreground_sleep_seconds
from garuda.tools.protocol import ToolContext
from garuda.types import ExecResult
from garuda.workspace.local import LocalEnvironment


async def _start(command: str, env, ctx) -> str:
    started = await BashBackgroundTool().execute({"command": command}, env, ctx)
    assert not started.is_error, started.content
    return started.content.split("task ")[1].split(" ")[0]


async def _cleanup(ctx) -> None:
    await background.reap_session(ctx.session_id, LocalEnvironment(workspace_root=Path.cwd()))


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(background, "TASKS_DIR", str(tmp_path / "logs"))
    return LocalEnvironment(workspace_root=tmp_path)


async def test_wait_returns_when_task_exits(local):
    ctx = ToolContext(session_id="wait-exit")
    try:
        task_id = await _start("echo begin; sleep 0.5; echo finished", local, ctx)
        started = time.monotonic()
        result = await TaskOutputTool().execute({"task_id": task_id, "wait_seconds": 30}, local, ctx)
        assert time.monotonic() - started < 10
        assert not result.is_error
        assert result.metadata["wait"]["reason"] == "exited"
        assert "the task exited" in result.content
        assert "begin" in result.content and "finished" in result.content
        assert result.metadata["background_tasks"] == 0
    finally:
        await _cleanup(ctx)


async def test_wait_returns_on_until_match_with_only_new_output(local):
    ctx = ToolContext(session_id="wait-match")
    try:
        task_id = await _start("echo old-line; sleep 0.6; echo READY on 8000; sleep 30", local, ctx)
        await asyncio.sleep(0.3)
        first = await TaskOutputTool().execute({"task_id": task_id}, local, ctx)
        assert "old-line" in first.content
        started = time.monotonic()
        result = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 30, "until": r"READY on \d+"}, local, ctx)
        assert time.monotonic() - started < 10
        assert result.metadata["wait"]["reason"] == "matched"
        assert "still running" in result.content
        new = result.content.split("--- new output since last read", 1)[1]
        assert "READY on 8000" in new
        assert "old-line" not in new
    finally:
        await _cleanup(ctx)


async def test_wait_times_out_with_task_still_running(local):
    ctx = ToolContext(session_id="wait-timeout")
    try:
        task_id = await _start("echo tick; sleep 30", local, ctx)
        started = time.monotonic()
        result = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 0.8, "until": "never-printed"}, local, ctx)
        elapsed = time.monotonic() - started
        assert 0.7 <= elapsed < 8
        assert result.metadata["wait"]["reason"] == "timeout"
        assert "Timed out" in result.content and "still running" in result.content
        assert "tick" in result.content
        assert result.metadata["background_tasks"] == 1
        # Nothing new since that read: the next wait shows an empty slice.
        again = await TaskOutputTool().execute({"task_id": task_id, "wait_seconds": 0.3}, local, ctx)
        assert "(0 bytes)" in again.content
        assert "tick" not in again.content.split("--- new output", 1)[1]
    finally:
        await _cleanup(ctx)


async def test_wait_is_clamped_by_the_run_deadline(local):
    ctx = ToolContext(session_id="wait-deadline",
                      deadline_monotonic=time.monotonic() + 2.0, command_budget_fraction=0.5)
    try:
        task_id = await _start("sleep 30", local, ctx)
        started = time.monotonic()
        result = await TaskOutputTool().execute({"task_id": task_id, "wait_seconds": 200}, local, ctx)
        assert time.monotonic() - started < 3
        wait = result.metadata["wait"]
        assert wait["reason"] == "timeout"
        assert wait["budget_sec"] <= 1.0
        assert "run has" in wait["capped"]
    finally:
        await _cleanup(ctx)


def test_wait_budget_caps_at_tool_maximum():
    budget, note = background._wait_budget(10_000, ToolContext(session_id="cap"))
    assert budget == background.MAX_WAIT_SECONDS
    assert note
    past, _ = background._wait_budget(
        50, ToolContext(session_id="cap", deadline_monotonic=time.monotonic() - 5))
    assert past == 0.0


async def test_wait_is_interrupted_by_cancellation(local):
    ctx = ToolContext(session_id="wait-cancel")
    try:
        task_id = await _start("sleep 30", local, ctx)
        call = asyncio.create_task(
            TaskOutputTool().execute({"task_id": task_id, "wait_seconds": 60}, local, ctx))
        await asyncio.sleep(0.5)
        started = time.monotonic()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert time.monotonic() - started < 5
    finally:
        await _cleanup(ctx)


async def test_invalid_until_regex_is_an_error(local):
    ctx = ToolContext(session_id="wait-regex")
    try:
        task_id = await _start("sleep 30", local, ctx)
        result = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 5, "until": "(unclosed"}, local, ctx)
        assert result.is_error and "Invalid `until` regex" in result.content
    finally:
        await _cleanup(ctx)


async def test_until_match_is_found_behind_a_flood_of_later_output(local):
    """The ready line is followed by far more than one tail's worth of output
    before the first probe; the match must still be found."""
    ctx = ToolContext(session_id="wait-flood")
    try:
        flood = background.MAX_OUTPUT_BYTES * 6
        task_id = await _start(
            f"echo SERVER-READY port 9; head -c {flood} /dev/zero | tr '\\0' x; echo; sleep 30",
            local, ctx)
        await asyncio.sleep(0.5)  # everything is written before the wait begins
        started = time.monotonic()
        result = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 20, "until": r"SERVER-READY port \d"}, local, ctx)
        assert time.monotonic() - started < 10
        assert result.metadata["wait"]["reason"] == "matched", result.content
        assert "SERVER-READY port 9" in result.metadata["wait"]["match"]
        assert "SERVER-READY port 9" in result.content.split("--- new output", 1)[0]
    finally:
        await _cleanup(ctx)


async def test_until_match_straddling_a_scan_chunk_is_found(local):
    ctx = ToolContext(session_id="wait-straddle")
    try:
        # 65533 filler bytes put "READY" across the reader's 64 KiB chunk edge,
        # and the 200 KB after it keep it out of any tail.
        task_id = await _start(
            "head -c 65533 /dev/zero | tr '\\0' x; printf READY; "
            "head -c 200000 /dev/zero | tr '\\0' y; sleep 30", local, ctx)
        await asyncio.sleep(0.5)
        result = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 20, "until": "xREADYy"}, local, ctx)
        assert result.metadata["wait"]["reason"] == "matched", result.content
    finally:
        await _cleanup(ctx)


async def test_until_scans_each_new_byte_across_calls(local):
    """A wait that times out leaves read_offset at the end; the next wait only
    looks at what arrives after it, and finds a match written then."""
    ctx = ToolContext(session_id="wait-resume")
    try:
        task_id = await _start("echo early; sleep 1.5; echo LATE-MARK; sleep 30", local, ctx)
        first = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 0.5, "until": "LATE-MARK|early"}, local, ctx)
        assert first.metadata["wait"]["reason"] == "matched"
        assert "early" in first.metadata["wait"]["match"]
        second = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 10, "until": "LATE-MARK|early"}, local, ctx)
        assert second.metadata["wait"]["reason"] == "matched", second.content
        assert "LATE-MARK" in second.metadata["wait"]["match"]
    finally:
        await _cleanup(ctx)


async def test_wait_ends_at_once_when_the_task_is_gone_without_a_receipt(local):
    """Kill the capture monitor itself: its group is gone but no completion
    receipt was written. The wait must end and say so, not report running."""
    ctx = ToolContext(session_id="wait-unsettled")
    try:
        task_id = await _start("echo before-kill; sleep 30", local, ctx)
        await asyncio.sleep(0.4)
        task = background._TASKS[(ctx.session_id, task_id)]
        os.killpg(int(task.pid), signal.SIGKILL)
        await task.process.wait()  # reap, so the group stops answering
        started = time.monotonic()
        result = await TaskOutputTool().execute(
            {"task_id": task_id, "wait_seconds": 30, "until": "never"}, local, ctx)
        assert time.monotonic() - started < 5
        assert result.metadata["wait"]["reason"] == "ended_unsettled", result.content
        assert "still running" not in result.content
        assert "never confirmed completion" in result.content
        assert "before-kill" in result.content
        plain = await TaskOutputTool().execute({"task_id": task_id}, local, ctx)
        assert "still running" not in plain.content and "gone without a completion record" in plain.content
    finally:
        await _cleanup(ctx)


async def test_backtracking_until_pattern_fails_fast_without_blocking_the_loop(local, monkeypatch):
    monkeypatch.setattr(background, "UNTIL_REGEX_LIMIT_SEC", 0.5)
    ctx = ToolContext(session_id="wait-redos")
    try:
        task_id = await _start("printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab\\n'; sleep 30", local, ctx)
        await asyncio.sleep(0.4)
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        beat = asyncio.create_task(heartbeat())
        started = time.monotonic()
        try:
            result = await TaskOutputTool().execute(
                {"task_id": task_id, "wait_seconds": 30, "until": r"(a+)+$"}, local, ctx)
        finally:
            beat.cancel()
        elapsed = time.monotonic() - started
        assert elapsed < 8
        assert ticks >= elapsed / 0.05 * 0.5  # the event loop kept running
        assert result.metadata["wait"]["reason"] == "until_failed", result.content
        assert "simpler pattern" in result.content
    finally:
        await _cleanup(ctx)


async def test_until_without_wait_seconds_waits_by_default(local):
    ctx = ToolContext(session_id="wait-default")
    try:
        task_id = await _start("sleep 0.5; echo UP; sleep 30", local, ctx)
        result = await TaskOutputTool().execute({"task_id": task_id, "until": "UP"}, local, ctx)
        wait = result.metadata["wait"]
        assert wait["reason"] == "matched" and wait["defaulted"]
        assert wait["requested_sec"] == background.DEFAULT_UNTIL_WAIT_SECONDS
        assert "without wait_seconds" in result.content
    finally:
        await _cleanup(ctx)


async def test_plain_read_keeps_full_tail(local):
    """Without wait_seconds the read is unchanged: the whole tail every time."""
    ctx = ToolContext(session_id="wait-compat")
    try:
        task_id = await _start("echo first; sleep 30", local, ctx)
        await asyncio.sleep(0.4)
        for _ in range(2):
            result = await TaskOutputTool().execute({"task_id": task_id}, local, ctx)
            assert "--- output tail ---" in result.content and "first" in result.content
            assert "wait" not in result.metadata
    finally:
        await _cleanup(ctx)


def test_byte_tail_starts_on_a_character_boundary():
    assert background._byte_tail("abcdef", 3) == "def"
    assert background._byte_tail("abc", 0) == ""
    assert background._byte_tail("xé", 1) == ""  # never half a character
    assert background._byte_tail("xéy", 3) == "éy"


# --- foreground sleep hint ------------------------------------------------


@pytest.mark.parametrize("command, seconds", [
    ("sleep 30", 30.0),
    ("sleep 30 && cat build.log", 30.0),
    ("sleep 2m; tail -n 20 server.log", 120.0),
    ("sleep 15; curl -s localhost:8000/health | head", 15.0),
])
def test_sleep_classifier_recognises_plain_waits(command, seconds):
    assert foreground_sleep_seconds(command) == seconds


@pytest.mark.parametrize("command", [
    "make && sleep 30",
    "sleep 30 && make && make test",
    "while ! curl -s localhost; do sleep 5; done",
    "sleep 10 & echo started",
    "sleep 30; sleep 30",
    "sleep 30 && cat $LOG",
    "python train.py",
])
def test_sleep_classifier_is_conservative(command):
    assert foreground_sleep_seconds(command) is None


class _StubEnv:
    async def execute(self, command, timeout=None, cwd=None):
        return ExecResult(stdout="done\n", stderr="", exit_code=0, duration_ms=1)


async def test_bash_adds_background_hint_for_long_sleep():
    result = await BashTool().execute(
        {"command": f"sleep {int(SLEEP_HINT_MIN_SEC) + 20} && cat out.log"},
        _StubEnv(), ToolContext(session_id="hint"))
    assert not result.is_error
    assert "[hint]" in result.content and "wait_seconds" in result.content


async def test_bash_hint_absent_when_background_is_unsupported():
    class _Bwrap(_StubEnv):
        backend = "bwrap"

    result = await BashTool().execute({"command": "sleep 60"}, _Bwrap(), ToolContext(session_id="hint"))
    assert "[hint]" not in result.content


async def test_bash_hint_reports_a_sleep_cut_short_by_its_timeout():
    class _Killed:
        async def execute(self, command, timeout=None, cwd=None):
            return ExecResult(stdout="", stderr="timed out", exit_code=124, duration_ms=20_000)

    result = await BashTool().execute(
        {"command": "sleep 300 && cat out.log", "timeout": 20}, _Killed(), ToolContext(session_id="hint"))
    assert "asked to sleep 300s" in result.content and "killed by its 20s timeout" in result.content
    assert "slept 300s" not in result.content


@pytest.mark.parametrize("command, removed", [
    ("sleep 2", frozenset()),
    ("pytest -q", frozenset()),
    ("sleep 60", frozenset({"bash_background"})),
])
async def test_bash_hint_absent_for_short_sleeps_and_other_commands(command, removed):
    result = await BashTool().execute(
        {"command": command}, _StubEnv(), ToolContext(session_id="hint", removed_tools=removed))
    assert "[hint]" not in result.content


# --- docker command timeouts ------------------------------------------------


def _fake_docker(tmp_path: Path, monkeypatch, body: str) -> None:
    cli = tmp_path / "bin" / "docker"
    cli.parent.mkdir()
    cli.write_text(f"#!{sys.executable}\nimport os, sys, time\nargs = sys.argv[1:]\n"
                   "assert args[:2] == ['exec', 'box'], args\n" + body)
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{cli.parent}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.skipif(shutil.which("timeout") is None, reason="needs coreutils timeout")
async def test_docker_in_container_timeout_keeps_partial_output(tmp_path, monkeypatch):
    from garuda.workspace.docker import DockerEnvironment

    # Run the container-side shell on the host: the real coreutils `timeout`.
    _fake_docker(tmp_path, monkeypatch, "os.execvp(args[2], args[2:])\n")
    env = DockerEnvironment("box", workspace_root=str(tmp_path))
    result = await env.execute("echo partial-progress; sleep 30", timeout=1)
    assert result.exit_code == 124
    assert "partial-progress" in result.stdout
    assert "timed out after 1s" in result.stderr
    assert result.truncated

    own = await env.execute("echo mine; exit 124", timeout=30)
    assert own.exit_code == 124 and "mine" in own.stdout
    assert "timed out" not in own.stderr and not own.truncated


async def test_docker_relative_cwd_resolves_against_the_workspace_root(tmp_path, monkeypatch):
    from garuda.workspace.docker import DockerEnvironment

    # The fake client echoes the in-container shell command instead of running it.
    _fake_docker(tmp_path, monkeypatch, "print(args[4])\n")
    env = DockerEnvironment("box", workspace_root="/workspace")
    relative = await env.execute("pwd", timeout=None, cwd="sub")
    assert relative.stdout.strip() == "cd /workspace/sub && pwd"
    absolute = await env.execute("pwd", timeout=None, cwd="/opt/x")
    assert absolute.stdout.strip() == "cd /opt/x && pwd"


async def test_docker_client_backstop_keeps_partial_output(tmp_path, monkeypatch):
    from garuda.workspace import docker

    # A client that never returns (daemon hung): only the backstop can end it.
    _fake_docker(tmp_path, monkeypatch,
                 "sys.stdout.write('partial-before-hang\\n'); sys.stdout.flush()\n"
                 "time.sleep(60)\n")
    monkeypatch.setattr(docker, "_CLIENT_BACKSTOP_SEC", 0.5)
    env = docker.DockerEnvironment("box", workspace_root=str(tmp_path))
    started = time.monotonic()
    result = await env.execute("anything", timeout=0.5)
    assert time.monotonic() - started < 10
    assert result.exit_code == 124
    assert "partial-before-hang" in result.stdout
    assert "timed out after 0.5s" in result.stderr
    assert result.truncated


async def test_docker_command_exiting_124_by_itself_is_not_a_timeout(tmp_path, monkeypatch):
    """No coreutils needed: the fake client is the command, and it exits 124
    (then 137) well inside its budget. Neither may be relabelled a timeout."""
    from garuda.workspace.docker import DockerEnvironment

    _fake_docker(tmp_path, monkeypatch, "print('own-output', flush=True)\nsys.exit(int(os.environ['CODE']))\n")
    env = DockerEnvironment("box", workspace_root=str(tmp_path))
    for code in (124, 137):
        monkeypatch.setenv("CODE", str(code))
        result = await env.execute("whatever", timeout=30)
        assert result.exit_code == code
        assert "own-output" in result.stdout
        assert "timed out" not in result.stderr and not result.truncated
    monkeypatch.setenv("CODE", "124")
    unbounded = await env.execute("whatever", timeout=None)
    assert unbounded.exit_code == 124 and not unbounded.truncated


# --- remote / attached container command timeouts (#1089) -----------------

# The stub `docker exec` runs the container-side shell on the host, leading its
# own process group the way a real exec does, so the pidfile group kill works.
_EXEC_ON_HOST = ("if args[-2:-1] != ['kill']:\n    os.setpgrp()\n"
                 "os.execvp(args[2], args[2:])\n")


def _remote_env(tmp_path, *, container_timeout: bool):
    from garuda.workspace.remote import RemoteEnvironment

    return RemoteEnvironment(["docker"], "box", workspace_root=str(tmp_path),
                             shell="bash" if container_timeout else "sh",
                             container_timeout=container_timeout, login_shell=False)


@pytest.mark.parametrize("container_timeout", [
    pytest.param(True, marks=pytest.mark.skipif(
        shutil.which("timeout") is None, reason="needs coreutils timeout")),
    False,
])
async def test_remote_timeout_reports_like_docker_and_keeps_partial_output(
        tmp_path, monkeypatch, container_timeout):
    _fake_docker(tmp_path, monkeypatch, _EXEC_ON_HOST)
    env = _remote_env(tmp_path, container_timeout=container_timeout)
    started = time.monotonic()
    result = await env.execute("echo partial-output; sleep 30", timeout=1)
    assert time.monotonic() - started < 10
    assert result.exit_code == 124
    assert result.stdout == "partial-output\n"
    assert "Command timed out after 1s and was killed." in result.stderr
    assert result.truncated


async def test_remote_client_backstop_keeps_partial_output(tmp_path, monkeypatch):
    from garuda.workspace import remote

    # A client that never returns (daemon hung): only the backstop can end it.
    _fake_docker(tmp_path, monkeypatch,
                 "sys.stdout.write('partial-before-hang\\n'); sys.stdout.flush()\n"
                 "time.sleep(60)\n")
    monkeypatch.setattr(remote, "_CLIENT_BACKSTOP_SEC", 0.5)
    env = _remote_env(tmp_path, container_timeout=True)
    started = time.monotonic()
    result = await env.execute("anything", timeout=0.5)
    assert time.monotonic() - started < 10
    assert result.exit_code == 124
    assert "partial-before-hang" in result.stdout
    assert "timed out after 0.5s" in result.stderr
    assert result.truncated


@pytest.mark.parametrize("container_timeout", [True, False])
async def test_remote_command_exiting_124_by_itself_is_not_a_timeout(
        tmp_path, monkeypatch, container_timeout):
    _fake_docker(tmp_path, monkeypatch,
                 "print('own-output', flush=True)\nsys.exit(int(os.environ['CODE']))\n")
    env = _remote_env(tmp_path, container_timeout=container_timeout)
    for code in (124, 137):
        monkeypatch.setenv("CODE", str(code))
        result = await env.execute("whatever", timeout=30)
        assert result.exit_code == code
        assert "own-output" in result.stdout
        assert "timed out" not in result.stderr and not result.truncated
    monkeypatch.setenv("CODE", "124")
    unbounded = await env.execute("whatever", timeout=None)
    assert unbounded.exit_code == 124 and not unbounded.truncated


# --- zombie capture owners (#1020) -----------------------------------------

# A parent that never waits: the capture monitor it starts stays an unreaped
# zombie after it ends, as under a container PID 1 that does not reap.
_NON_REAPING_PARENT = r"""import json, os, subprocess, sys, time
directory = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
fd = os.open('task.log', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
child = subprocess.Popen([sys.executable, '-u', '-c', sys.argv[3], sys.argv[2], 'task.log.complete',
                          str(directory)], stdout=fd, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=(directory,))
d, l = os.fstat(directory), os.fstat(fd)
print(json.dumps({'pid': child.pid, 'binding': [[d.st_dev, d.st_ino], [l.st_dev, l.st_ino]]}), flush=True)
time.sleep(120)
"""


def _proc_state(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return ""
    return raw[raw.rfind(")") + 2]


def _probe(pid: int, log: Path, binding) -> str:
    import json
    import subprocess

    out = subprocess.run(
        [sys.executable, "-c", background._CAPTURE_READ, str(pid), str(log), "4096",
         str(background.MAX_OUTPUT_BYTES), json.dumps(binding)],
        capture_output=True, check=True, timeout=30)
    return out.stdout.decode().splitlines()[0]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc")
@pytest.mark.parametrize("command, expected", [
    ("echo build-finished", "EXITED"),
    # The receipt exists and the owner is a zombie, but a group mate with
    # redirected output still runs: the receipt alone is not trusted.
    ("sleep 30 >/dev/null 2>&1 &", "RUNNING"),
])
def test_probe_ignores_an_unreaped_zombie_capture_owner(tmp_path, command, expected):
    import json
    import subprocess

    parent = subprocess.Popen(
        [sys.executable, "-c", _NON_REAPING_PARENT, str(tmp_path), command, background._CAPTURE_MONITOR],
        stdout=subprocess.PIPE)
    pid = None
    try:
        launch = json.loads(parent.stdout.readline())
        pid = launch["pid"]
        deadline = time.monotonic() + 15
        while not ((tmp_path / "task.log.complete").exists() and _proc_state(pid) == "Z"):
            assert time.monotonic() < deadline, "capture owner did not become a zombie"
            time.sleep(0.05)
        assert _probe(pid, tmp_path / "task.log", launch["binding"]) == expected
    finally:
        if pid is not None:
            with contextlib.suppress(OSError):
                os.killpg(pid, signal.SIGKILL)
        parent.kill()
        parent.wait()


@pytest.mark.parametrize("module, cls", [
    ("garuda.workspace.docker", "DockerWorkspace"),
    ("garuda.workspace.remote", "RemoteWorkspace"),
])
async def test_owned_containers_start_with_an_init(tmp_path, monkeypatch, module, cls):
    import importlib

    seen: list[tuple] = []

    class _Done(Exception):
        pass

    async def fake_exec(*argv, **kwargs):
        seen.append(argv)
        raise _Done

    mod = importlib.import_module(module)
    monkeypatch.setattr(mod.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr("garuda.workspace.executors.record_executor", lambda *a, **k: None)
    workspace = getattr(mod, cls)(tmp_path)
    with pytest.raises(_Done):
        await workspace.start()
    argv = seen[-1]
    assert "--init" in argv
    assert argv.index("--init") < argv.index("sleep")
