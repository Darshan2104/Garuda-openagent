"""Wait for a `docker exec` shell command and report a timeout the same way everywhere.

Shared by ``DockerEnvironment``, ``RemoteEnvironment`` and (through it)
``AttachedContainerEnvironment`` so their timeout results cannot drift apart:
exit 124, ``truncated=True``, a "timed out" notice in stderr, and whatever the
command printed before it was killed.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Awaitable, Callable

from garuda.types import ExecResult

# Seconds allowed to finish reading a pipe after the exec has ended or been
# killed. Both pipes are normally at EOF by then; the bound only stops a stray
# holder of the pipe from hanging the turn.
_PIPE_DRAIN_TIMEOUT = 5.0


async def _read_into(stream: asyncio.StreamReader, sink: bytearray) -> None:
    while chunk := await stream.read(65536):
        sink.extend(chunk)


async def _drain(task: "asyncio.Task[None]", sink: bytearray) -> bytes:
    """Finish a pipe reader and return what it collected, even if it must be cut off."""
    try:
        await asyncio.wait_for(task, timeout=_PIPE_DRAIN_TIMEOUT)
    except (TimeoutError, asyncio.TimeoutError):
        pass
    except Exception:
        pass
    return bytes(sink)


def timeout_notice(timeout: float | None) -> str:
    return f"Command timed out after {timeout}s and was killed."


async def wait_for_exec(
    process: asyncio.subprocess.Process,
    *,
    timeout: float | None,
    client_timeout: float | None,
    start: float,
    container_timeout: bool,
    on_client_timeout: Callable[[], Awaitable[str]] | None = None,
) -> ExecResult:
    """Collect a started exec's output and exit status.

    ``container_timeout`` says the command is wrapped in an in-container
    coreutils ``timeout``, whose 124/137 exit then counts as a timeout when the
    command also used its whole budget. ``on_client_timeout`` runs when Garuda
    gives up on the local client, before the client is killed, and returns the
    notice to report.
    """
    # Drain each pipe in its own task rather than via communicate(): a
    # wait_for around communicate() cancels it on the timeout and loses
    # everything the command had already printed. A command that used its
    # whole budget is exactly the one whose partial output matters.
    stdout_sink, stderr_sink = bytearray(), bytearray()
    stdout_task = asyncio.create_task(_read_into(process.stdout, stdout_sink))
    stderr_task = asyncio.create_task(_read_into(process.stderr, stderr_sink))
    client_killed = False
    notice = timeout_notice(timeout)
    try:
        await asyncio.wait_for(process.wait(), timeout=client_timeout)
    except (TimeoutError, asyncio.TimeoutError):
        client_killed = True
        if on_client_timeout is not None:
            notice = await on_client_timeout()
        # A container-side kill can end the client first.
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(ProcessLookupError):
            await process.wait()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        for reader in (stdout_task, stderr_task):
            reader.cancel()
        raise
    stdout_bytes = await _drain(stdout_task, stdout_sink)
    stderr_bytes = await _drain(stderr_task, stderr_sink)
    duration_ms = int((time.monotonic() - start) * 1000)
    exit_code = 124 if client_killed else (process.returncode or 0)
    # The in-container `timeout` exits 124 (or 137 once --kill-after fires).
    # A command can exit 124 on its own, so only call it a timeout when the
    # command also ran for its whole budget.
    timed_out = client_killed or (
        container_timeout
        and timeout is not None
        and exit_code in (124, 137)
        and duration_ms / 1000 >= max(1, math.ceil(timeout)) - 0.5
    )
    stderr = stderr_bytes.decode(errors="replace")
    if timed_out:
        stderr = f"{stderr}\n{notice}" if stderr else notice
    return ExecResult(
        stdout=stdout_bytes.decode(errors="replace"),
        stderr=stderr,
        exit_code=124 if timed_out else exit_code,
        duration_ms=duration_ms,
        truncated=timed_out,
    )
