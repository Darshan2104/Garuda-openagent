"""Local exec returns when the shell exits, not when its pipes reach EOF (#1021).

A background child that inherited stdout/stderr (`server &` without a redirect)
keeps the pipes open after the shell exits. The call must still return the
shell's exit code and output, and must not kill the background process.
"""

import asyncio
import os
import signal
import time

import pytest

import garuda.workspace.local as local
from garuda.workspace.local import LocalEnvironment


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _kill(pid: int) -> None:
    # The call ran in its own session, so the group holds only this command's children.
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except ProcessLookupError:
        pass
    # Let the loop see the pipes close before the test's loop is torn down.
    for _ in range(200):
        if not _alive(pid):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)


@pytest.mark.parametrize(
    "background",
    [
        "sleep 30 &",  # holds both pipes
        "sleep 30 >/dev/null &",  # holds only stderr
        "(sleep 0.3; echo late; sleep 30) &",  # writes after the shell exits
    ],
)
async def test_unredirected_background_child_does_not_hang_the_call(tmp_path, background):
    pidfile = tmp_path / "bg.pid"
    env = LocalEnvironment(workspace_root=tmp_path)
    start = time.monotonic()
    result = await env.execute(f"echo hi; {background} echo $! > {pidfile}", timeout=20)
    elapsed = time.monotonic() - start
    pid = int(pidfile.read_text())
    try:
        assert result.exit_code == 0, result
        assert result.stdout.splitlines()[0] == "hi"
        assert not result.truncated
        assert "timed out" not in result.stderr
        assert elapsed < 7, f"call blocked {elapsed:.1f}s on a pipe held by a background child"
        assert _alive(pid), "the background process was killed with the call"
    finally:
        await _kill(pid)


async def test_drain_timeout_keeps_output_already_read(tmp_path, monkeypatch):
    """Bytes read before the drain bound expires are returned, not discarded."""
    monkeypatch.setattr(local, "_PIPE_DRAIN_TIMEOUT", 0.5)
    pidfile = tmp_path / "bg.pid"
    env = LocalEnvironment(workspace_root=tmp_path)
    result = await env.execute(
        f"echo server-started; echo warn >&2; sleep 30 & echo $! > {pidfile}", timeout=20
    )
    pid = int(pidfile.read_text())
    try:
        assert result.exit_code == 0
        assert "server-started" in result.stdout
        assert "warn" in result.stderr
        assert _alive(pid)
    finally:
        await _kill(pid)


async def test_shell_exit_code_is_reported_while_a_child_holds_the_pipe(tmp_path):
    pidfile = tmp_path / "bg.pid"
    env = LocalEnvironment(workspace_root=tmp_path)
    result = await env.execute(f"sleep 30 & echo $! > {pidfile}; exit 3", timeout=20)
    pid = int(pidfile.read_text())
    try:
        assert result.exit_code == 3
        assert not result.truncated
    finally:
        await _kill(pid)


async def test_no_task_leaks_after_returning_with_a_held_pipe(tmp_path, monkeypatch):
    monkeypatch.setattr(local, "_PIPE_DRAIN_TIMEOUT", 0.2)
    pidfile = tmp_path / "bg.pid"
    before = asyncio.all_tasks()
    await LocalEnvironment(tmp_path).execute(f"sleep 30 & echo $! > {pidfile}", timeout=20)
    pid = int(pidfile.read_text())
    try:
        await asyncio.sleep(0)
        assert not (asyncio.all_tasks() - before)
    finally:
        await _kill(pid)
