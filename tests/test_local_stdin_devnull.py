"""One-shot local commands read /dev/null, not Garuda's stdin (#1219).

pytest's capture already points fd 0 at /dev/null, so each test first puts an
open pipe that never closes on fd 0: a command that inherited it would hang.
"""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from garuda.workspace import local
from garuda.workspace.local import LocalEnvironment
from garuda.workspace.sandbox import SandboxEnvironment
from tests.planted_bugs import Fault, assert_catches

TIMEOUT = 3.0


@pytest.fixture
def open_pipe_stdin():
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)


async def _run_stdin_reader(env) -> None:
    start = time.monotonic()
    result = await env.execute("grep -c x", timeout=TIMEOUT)
    elapsed = time.monotonic() - start
    assert result.exit_code != 124 and "timed out" not in result.stderr, (
        f"stdin-reading command hung until its timeout: {result!r}"
    )
    assert elapsed < TIMEOUT / 2, f"stdin-reading command took {elapsed:.1f}s"


def test_local_execute_gives_a_stdin_reader_end_of_input(tmp_path, open_pipe_stdin):
    result = asyncio.run(LocalEnvironment(tmp_path).execute("grep -c x", timeout=TIMEOUT))
    assert result.exit_code == 1, result
    assert result.stdout.strip() == "0"


def test_sandbox_execute_gives_a_stdin_reader_end_of_input(tmp_path, open_pipe_stdin):
    # The sandbox (bwrap, seatbelt or none) launches through LocalEnvironment.
    asyncio.run(_run_stdin_reader(SandboxEnvironment(tmp_path)))


def test_planted_inherited_stdin_is_caught(tmp_path, open_pipe_stdin):
    original = asyncio.create_subprocess_shell

    def inherit_stdin(mp):
        async def launch(*args, **kwargs):
            kwargs.pop("stdin", None)
            return await original(*args, **kwargs)
        mp.setattr(local.asyncio, "create_subprocess_shell", launch)

    async def scenario(root):
        await _run_stdin_reader(LocalEnvironment(root))

    assert_catches(scenario, Fault("inherited-stdin", inherit_stdin, r"hung until its timeout"),
                   tmp_path)
