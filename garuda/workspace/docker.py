import asyncio
import base64
import contextlib
import math
import posixpath
import shlex
import time
import uuid
from pathlib import Path

from garuda.types import ExecResult
from garuda.workspace.paths import check_read_size
from garuda.workspace.sandbox_policy import DockerLimits
from garuda.workspace.text_reads import TextPage
from garuda.workspace.uploads import upload_text

# Seconds allowed to finish reading a pipe after the exec has ended or been
# killed. Both pipes are normally at EOF by then; the bound only stops a stray
# holder of the pipe from hanging the turn.
_PIPE_DRAIN_TIMEOUT = 5.0
# Extra seconds the local `docker exec` client waits beyond the in-container
# `timeout` (which itself allows 5s of --kill-after grace) before killing it.
_CLIENT_BACKSTOP_SEC = 15.0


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


class DockerWorkspace:
    def __init__(
        self,
        workspace_root: str | Path,
        image: str = "ubuntu:22.04",
        container_name: str | None = None,
        limits: "DockerLimits | None" = None,
    ):
        self._workspace_host = Path(workspace_root).resolve()
        self._image = image
        self._container_name = container_name or f"garuda-{uuid.uuid4().hex[:8]}"
        self._limits = limits or DockerLimits()
        self._container_id: str | None = None
        self._environment: DockerEnvironment | None = None
        self._executor_record = None

    @property
    def container_name(self) -> str:
        return self._container_name

    async def start(self) -> None:
        if self._container_id:
            return
        self._workspace_host.mkdir(parents=True, exist_ok=True)
        # The container belongs to the Docker daemon, outside this process's
        # tree and lineage, so it is recorded before it starts (#730).
        from garuda.workspace.executors import docker_locator, record_executor

        self._executor_record = record_executor(
            self._workspace_host, "docker", self._container_name, **docker_locator(None))
        process = await asyncio.create_subprocess_exec(
            "docker",
            "run",
            "-d",
            # An init as PID 1 reaps orphaned background capture owners (#1020).
            "--init",
            "--name",
            self._container_name,
            "-v",
            f"{self._workspace_host}:/workspace",
            "-w",
            "/workspace",
            *self._limits.to_run_args(),
            self._image,
            "sleep",
            "infinity",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            raise RuntimeError(stderr.decode(errors="replace").strip())
        self._container_id = stdout.decode().strip()
        self._environment = DockerEnvironment(
            self._container_name,
            workspace_root="/workspace",
            host_workspace_root=self._workspace_host,
        )

    async def stop(self) -> None:
        if not self._container_id:
            return
        process = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            self._container_name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await process.communicate()
        if process.returncode == 0:
            from garuda.workspace.executors import forget_executor

            forget_executor(self._executor_record)
            self._executor_record = None
        self._container_id = None
        self._environment = None

    def get_environment(self) -> "DockerEnvironment":
        if self._environment is None:
            raise RuntimeError("DockerWorkspace not started")
        return self._environment


class DockerEnvironment:
    def __init__(
        self,
        container_name: str,
        workspace_root: str = "/workspace",
        host_workspace_root: str | Path | None = None,
    ):
        self._container_name = container_name
        self._workspace_root = workspace_root
        self._host_workspace_root = (
            str(Path(host_workspace_root).resolve()) if host_workspace_root is not None else None
        )

    @property
    def workspace_root(self) -> str:
        return self._workspace_root

    @property
    def host_workspace_root(self) -> str | None:
        return self._host_workspace_root

    def open_code_cell(self):
        from garuda.workspace.docker_cells import docker_code_cell

        return docker_code_cell(["docker"], self._container_name)

    async def execute(
        self,
        command: str,
        timeout: float | None = 120.0,
        cwd: str | None = None,
    ) -> ExecResult:
        # A relative cwd resolves against the workspace root, not wherever
        # `docker exec` starts (the image WORKDIR for an attached container).
        workdir = self._workspace_root
        if cwd:
            workdir = cwd if cwd.startswith("/") else posixpath.join(self._workspace_root, cwd)
        # Bound the command *inside the container* with coreutils `timeout`, so it is
        # killed container-side even if the local `docker exec` client is torn down
        # (docker does not kill the exec'd process when the client detaches). The
        # client-side wait_for is a slightly-longer backstop.
        inner = f"cd {shlex.quote(workdir)} && {command}"
        if timeout is not None:
            # Ceil, and never 0: `int(0.5)` is 0 and coreutils reads `timeout 0s` as
            # *no limit*, so a sub-second budget silently became unbounded.
            budget = max(1, math.ceil(timeout))
            shell = f"timeout --kill-after=5s {budget}s bash -lc {shlex.quote(inner)}"
            client_timeout: float | None = timeout + _CLIENT_BACKSTOP_SEC
        else:
            shell = inner
            client_timeout = None
        start = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            "docker",
            "exec",
            self._container_name,
            "bash",
            "-lc",
            shell,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # Drain each pipe in its own task rather than via communicate(): a
        # wait_for around communicate() cancels it on the backstop timeout and
        # loses everything the command had already printed. A command that used
        # its whole budget is exactly the one whose partial output matters.
        stdout_sink, stderr_sink = bytearray(), bytearray()
        stdout_task = asyncio.create_task(_read_into(process.stdout, stdout_sink))
        stderr_task = asyncio.create_task(_read_into(process.stderr, stderr_sink))
        client_killed = False
        try:
            await asyncio.wait_for(process.wait(), timeout=client_timeout)
        except (TimeoutError, asyncio.TimeoutError):
            client_killed = True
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
            timeout is not None
            and exit_code in (124, 137)
            and duration_ms / 1000 >= max(1, math.ceil(timeout)) - 0.5
        )
        stderr = stderr_bytes.decode(errors="replace")
        if timed_out:
            notice = f"Command timed out after {timeout}s and was killed."
            stderr = f"{stderr}\n{notice}" if stderr else notice
        return ExecResult(
            stdout=stdout_bytes.decode(errors="replace"),
            stderr=stderr,
            exit_code=124 if timed_out else exit_code,
            duration_ms=duration_ms,
            truncated=timed_out,
        )

    async def _exec_argv(self, argv: list[str], timeout: float = 60.0) -> ExecResult:
        """Run argv in the container with no shell at all.

        For content-bearing commands: no `bash -lc`, so no profile banners and no
        quoting round-trip.
        """
        start = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            "docker",
            "exec",
            self._container_name,
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except (TimeoutError, asyncio.TimeoutError):
            process.kill()
            with contextlib.suppress(ProcessLookupError):
                await process.wait()
            return ExecResult(
                stdout="",
                stderr=f"Command timed out after {timeout}s and was killed.",
                exit_code=124,
                duration_ms=int((time.monotonic() - start) * 1000),
                truncated=True,
            )
        return ExecResult(
            stdout=stdout_bytes.decode(errors="replace"),
            stderr=stderr_bytes.decode(errors="replace"),
            exit_code=process.returncode or 0,
            duration_ms=int((time.monotonic() - start) * 1000),
        )

    async def read_file(self, path: str) -> str:
        target = path if path.startswith("/") else f"{self._workspace_root}/{path}"
        # Deliberately not via execute(): that runs `bash -lc`, and a login shell
        # sources profile files, whose banners ("Welcome to…", nvm/pyenv chatter) are
        # prepended to stdout and silently corrupt the file contents. Exec `cat`
        # directly so the bytes returned are the file's.
        result = await self._exec_argv(["cat", target])
        if result.exit_code != 0:
            raise FileNotFoundError(result.stderr.strip() or f"Cannot read {path}")
        return result.stdout

    async def read_text_page(self, path: str, *, offset: int = 1,
                             limit: int = 2000, tail: bool = False,
                             digest: bool = False) -> TextPage:
        raise NotImplementedError('Bounded text reads are not supported by this backend')

    async def read_bytes(self, path: str, *, max_bytes: int | None = None) -> bytes:
        target = path if path.startswith("/") else f"{self._workspace_root}/{path}"
        # No login shell: profile banners must not corrupt the encoded content.
        if max_bytes is None:
            result = await self._exec_argv(["sh", "-c", f"base64 < {shlex.quote(target)}"])
        else:
            if type(max_bytes) is not int or max_bytes < 0:
                raise ValueError("max_bytes must be a nonnegative integer")
            # POSIX sh, like the unbounded read: images without bash must work.
            # The explicit test stands in for pipefail, since base64 of an
            # empty pipe would otherwise succeed for a missing file.
            quoted = shlex.quote(target)
            result = await self._exec_argv([
                "sh", "-c",
                f"[ -f {quoted} ] && [ -r {quoted} ] || exit 1; head -c {max_bytes + 1} < {quoted} | base64",
            ])
        if result.exit_code != 0:
            raise FileNotFoundError(result.stderr.strip() or f"Cannot read {path}")
        return check_read_size(base64.b64decode(result.stdout), max_bytes)

    async def write_file(self, path: str, content: str) -> None:
        target = path if path.startswith("/") else f"{self._workspace_root}/{path}"
        # `docker cp` does not create missing parents; a local write does.
        parent = target.rsplit("/", 1)[0] or "/"
        made = await self._exec_argv(["mkdir", "-p", "--", parent])
        if made.exit_code != 0:
            raise OSError(made.stderr.strip() or f"Cannot create the parent directory of {path}")
        await upload_text(["docker"], self._container_name, target, content)
