"""Remote Docker workspace using a configurable Docker daemon host."""

import asyncio
import base64
import contextlib
import math
import os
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


class RemoteWorkspace:
    """Spawn and manage a container on a remote Docker daemon (``DOCKER_HOST``)."""

    def __init__(
        self,
        workspace_root: str | Path,
        image: str = "ubuntu:22.04",
        container_name: str | None = None,
        docker_host: str | None = None,
        limits: "DockerLimits | None" = None,
    ):
        self._workspace_host = Path(workspace_root).resolve()
        self._image = image
        self._container_name = container_name or f"garuda-remote-{uuid.uuid4().hex[:8]}"
        self._docker_host = docker_host or os.environ.get("DOCKER_HOST")
        self._limits = limits or DockerLimits()
        self._container_id: str | None = None
        self._environment: RemoteEnvironment | None = None
        self._executor_record = None

    def _docker_base(self) -> list[str]:
        cmd = ["docker"]
        if self._docker_host:
            cmd.extend(["-H", self._docker_host])
        return cmd

    @property
    def container_name(self) -> str:
        return self._container_name

    @property
    def docker_host(self) -> str | None:
        return self._docker_host

    async def start(self) -> None:
        if self._container_id:
            return
        self._workspace_host.mkdir(parents=True, exist_ok=True)
        # The container belongs to a Docker daemon, outside this process's
        # tree and lineage, so it is recorded before it starts (#730).
        from garuda.workspace.executors import docker_locator, record_executor

        self._executor_record = record_executor(
            self._workspace_host, "remote", self._container_name,
            **docker_locator(self._docker_host))
        process = await asyncio.create_subprocess_exec(
            *self._docker_base(),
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
        self._environment = RemoteEnvironment(
            self._docker_base(),
            self._container_name,
            workspace_root="/workspace",
            host_workspace_root=self._workspace_host,
        )

    async def stop(self) -> None:
        if not self._container_id:
            return
        process = await asyncio.create_subprocess_exec(
            *self._docker_base(),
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

    def get_environment(self) -> "RemoteEnvironment":
        if self._environment is None:
            raise RuntimeError("RemoteWorkspace not started")
        return self._environment


class RemoteEnvironment:
    def __init__(self, docker_base: list[str], container_name: str, workspace_root: str = "/workspace",
                 host_workspace_root: str | Path | None = None, *, shell: str = "bash",
                 container_timeout: bool = True, login_shell: bool = True):
        self._docker_base = docker_base
        # The shell commands run under, and whether the image has a coreutils
        # `timeout` to bound them container-side. Containers Garuda starts
        # always have both; an attached image may lack either. An attached
        # container gets a non-login shell: a login shell sources /etc/profile,
        # which on Debian-based images resets PATH and drops the image's
        # `ENV PATH` entries (`go`, `cargo`), unlike plain `docker exec`.
        self._shell = shell
        self._shell_flag = "-lc" if login_shell else "-c"
        self._container_timeout = container_timeout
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

        return docker_code_cell(self._docker_base, self._container_name)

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
        # Bound the command container-side (see docker.py) so a killed client can't
        # leave the remote command running.
        inner = f"cd {shlex.quote(workdir)} && {command}"
        pidfile = None
        if timeout is not None and self._container_timeout:
            # Ceil, never 0: coreutils reads `timeout 0s` as *no limit*, so
            # `int(0.5)` silently made a sub-second budget unbounded.
            budget = max(1, math.ceil(timeout))
            shell = (f"timeout --kill-after=5s {budget}s {self._shell} {self._shell_flag} "
                     f"{shlex.quote(inner)}")
            client_timeout: float | None = timeout + 15
        elif timeout is not None:
            # No coreutils `timeout` (busybox's signals only its direct child,
            # so a command's own children outlive it). Each `docker exec`
            # process leads its own process group: the shell records its pid,
            # and a timeout kills that whole group from a second exec.
            pidfile = f"/tmp/.garuda-exec-{uuid.uuid4().hex}.pid"
            quoted = shlex.quote(pidfile)
            cleanup = shlex.quote(f"rm -f {quoted}")
            shell = f"{{ echo $$ > {quoted}; }} 2>/dev/null; trap {cleanup} EXIT; {inner}"
            client_timeout = timeout
        else:
            shell = inner
            client_timeout = None
        start = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            *self._docker_base,
            "exec",
            self._container_name,
            self._shell,
            self._shell_flag,
            shell,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(),
                timeout=client_timeout,
            )
        except (TimeoutError, asyncio.TimeoutError):
            message = f"Command timed out after {timeout}s and was killed."
            if pidfile is not None and not await self._kill_exec_group(pidfile):
                message = (f"Command timed out after {timeout}s. Garuda stopped waiting but could "
                           "not confirm the command was killed inside the container; it may "
                           "still be running (check `ps` there).")
            # The group kill can end the client first.
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(ProcessLookupError):
                await process.wait()
            return ExecResult(
                stdout="",
                stderr=message,
                exit_code=124,
                duration_ms=int((time.monotonic() - start) * 1000),
                truncated=True,
            )
        duration_ms = int((time.monotonic() - start) * 1000)
        return ExecResult(
            stdout=stdout_bytes.decode(errors="replace"),
            stderr=stderr_bytes.decode(errors="replace"),
            exit_code=process.returncode or 0,
            duration_ms=duration_ms,
        )

    async def _kill_exec_group(self, pidfile: str) -> bool:
        """Kill the process group a timed-out command recorded in ``pidfile``."""
        script = ('p=$(cat "$1" 2>/dev/null) && [ -n "$p" ] || exit 3; '
                  'kill -9 -"$p"; code=$?; rm -f "$1"; exit $code')
        result = await self._exec_argv(["sh", "-c", script, "kill", pidfile], timeout=10.0)
        return result.exit_code == 0

    async def _exec_argv(self, argv: list[str], timeout: float = 60.0,
                         stdin: bytes | None = None) -> ExecResult:
        """Run argv in the container with no shell — see docker.py._exec_argv.

        ``stdin``, when given, is streamed to the command (``docker exec -i``).
        """
        start = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            *self._docker_base,
            "exec",
            *(["-i"] if stdin is not None else []),
            self._container_name,
            *argv,
            **({"stdin": asyncio.subprocess.PIPE} if stdin is not None else {}),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(stdin) if stdin is not None else process.communicate(),
                timeout=timeout,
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
        # No `bash -lc`: a login shell's profile banners would be prepended to the
        # file's contents. See docker.py.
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
        await self._put_text(target, content)

    async def _put_text(self, target: str, content: str) -> None:
        await upload_text(self._docker_base, self._container_name, target, content)
