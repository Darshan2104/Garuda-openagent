"""Blocking waits on background tasks, the foreground-sleep hint, and Docker
command timeouts that keep their partial output."""

import asyncio
import os
import shutil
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
