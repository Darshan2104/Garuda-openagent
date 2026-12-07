"""Attach to a container that is already running (workspace kind ``container``).

When the real environment is a dev container, a CI service container or a task
container someone else started, the agent's tools must act *inside* it: bash,
read_file, write_file, edit, grep and ls all go through `docker exec` against
that container (as its exec user, in a non-login shell, so files keep their
owner and mode and commands see the image's environment), rooted at a working directory inside it (default:
the image's ``WORKDIR``). Wrapping `docker exec ... bash -lc '<cmd>'` in a host
shell instead leaves file tools on the host and every command one quoting
layer deep.

Garuda never creates, stops or removes an attached container. The host
``--workspace`` path stays the session's anchor (leases, session records,
project identity); it is not a view of the container's files, so workspace
evidence for this kind is recorded ``unsupported_nonlocal``
(`garuda.workspace.evidence`).

Commands exec'd into the container are not descendants of the Garuda process,
so the attachment is recorded as an executor (#730) with ``owned: False``,
the container id and its start time. A record is proved stale when that
container is gone, replaced, stopped or restarted (each ends every exec'd
process); while it still runs, a dead owner's lease is not reclaimed and the
hint never suggests removing the container.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
from pathlib import Path, PurePosixPath

from garuda.workspace.remote import RemoteEnvironment

#: Bound on each docker control call (inspect, probe).
CONTROL_TIMEOUT_SEC = 30.0


class AttachedContainerEnvironment(RemoteEnvironment):
    """Run every tool inside an existing container; see the module docstring."""

    attached = True

    def __init__(self, docker_base: list[str], container_id: str, *, container_name: str,
                 workspace_root: str, host_workspace_root: str | Path | None, shell: str,
                 container_timeout: bool, has_python3: bool = True):
        # Exec by id, so a container replaced under the same name is never entered.
        # A non-login shell: commands see the environment `docker exec` gives.
        super().__init__(docker_base, container_id, workspace_root=workspace_root,
                         host_workspace_root=host_workspace_root, shell=shell,
                         container_timeout=container_timeout, login_shell=False)
        self._display_name = container_name
        # Read by `garuda.tools.background`: its launcher and reaper need python3.
        self.background_unsupported = None if has_python3 else (
            "Background tasks are unavailable in this container: it has no `python3`, which "
            "bash_background needs to launch and track a task. Run the command in the "
            "foreground with `bash` and a timeout instead.")

    async def _put_text(self, target: str, content: str) -> None:
        # Written by the container's exec user through a shell redirect, never
        # `docker cp` of a host file: an existing file keeps its inode, owner,
        # group and mode (an edited 0755 script stays executable), and a new
        # file gets that user's ownership and umask, as if it had created it.
        result = await self._exec_argv(["sh", "-c", 'cat > "$1"', "write", target],
                                       stdin=content.encode("utf-8"))
        if result.exit_code != 0:
            raise OSError(result.stderr.strip() or f"Cannot write {target}")

    @property
    def container_name(self) -> str:
        return self._display_name

    @property
    def container_id(self) -> str:
        return self._container_name


async def _control(argv: list[str]) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), CONTROL_TIMEOUT_SEC)
    except (TimeoutError, asyncio.TimeoutError):
        process.kill()
        await process.wait()
        return 124, "", f"`{' '.join(argv[:3])} ...` timed out after {CONTROL_TIMEOUT_SEC:.0f}s"
    return (process.returncode or 0, stdout.decode(errors="replace"),
            stderr.decode(errors="replace"))


# One POSIX-sh probe: the working directory exists, which login shell to use,
# and whether coreutils `timeout --kill-after` can bound commands container-side.
_PROBE = (
    'cd "$1" 2>/dev/null || { echo "no such directory: $1" >&2; exit 3; }; '
    'if command -v bash >/dev/null 2>&1; then echo shell=bash; else echo shell=sh; fi; '
    'if timeout --kill-after=1s 5s true >/dev/null 2>&1; then echo timeout=yes; '
    'else echo timeout=no; fi; '
    'if command -v python3 >/dev/null 2>&1; then echo python3=yes; else echo python3=no; fi'
)


class AttachedContainerWorkspace:
    """Bind a session to a running container it does not own."""

    def __init__(self, workspace_root: str | Path, container: str,
                 workdir: str | None = None, docker_host: str | None = None):
        if not container or not container.strip():
            raise ValueError("workspace kind 'container' needs a container name or id (--container)")
        if workdir is not None and not PurePosixPath(workdir).is_absolute():
            raise ValueError(f"--container-workdir must be an absolute path inside the container; "
                             f"got {workdir!r}")
        self._workspace_host = Path(workspace_root).resolve()
        self._container = container.strip()
        self._workdir = workdir
        self._docker_host = docker_host or os.environ.get("DOCKER_HOST") or None
        self._environment: AttachedContainerEnvironment | None = None
        self._executor_record = None
        self._info: dict = {}

    def _docker_base(self) -> list[str]:
        return ["docker", "-H", self._docker_host] if self._docker_host else ["docker"]

    @property
    def container_name(self) -> str:
        return self._container

    def describe(self) -> dict:
        """What a session records about the attachment (never owned)."""
        return {"container": self._container, **self._info, "owned": False}

    async def _inspect(self) -> dict:
        code, out, err = await _control(
            [*self._docker_base(), "inspect", "--type", "container", self._container])
        if code != 0:
            raise RuntimeError(err.strip() or f"docker inspect {self._container!r} failed")
        try:
            data = json.loads(out)[0]
            state = data.get("State") or {}
            return {"id": data["Id"], "name": str(data.get("Name") or "").lstrip("/"),
                    "running": bool(state.get("Running")),
                    "status": state.get("Status") or "unknown",
                    "started_at": state.get("StartedAt") or "",
                    "image_workdir": (data.get("Config") or {}).get("WorkingDir") or ""}
        except (ValueError, LookupError, TypeError, AttributeError) as exc:
            raise RuntimeError(f"unreadable docker inspect output for {self._container!r}") from exc

    async def start(self) -> None:
        if self._environment is not None:
            return
        info = await self._inspect()
        if not info["running"]:
            raise RuntimeError(f"container {self._container!r} is not running "
                               f"(state {info['status']}); start it first, Garuda only attaches")
        workdir = self._workdir or info["image_workdir"] or "/"
        from garuda.workspace.executors import docker_locator, forget_executor, record_executor

        # Recorded before the first exec, like a container Garuda starts (#730).
        self._executor_record = record_executor(
            self._workspace_host, "container", self._container, owned=False,
            container_id=info["id"], started_at=info["started_at"],
            **docker_locator(self._docker_host))
        try:
            code, out, err = await _control(
                [*self._docker_base(), "exec", info["id"], "sh", "-c", _PROBE, "probe", workdir])
            if code != 0:
                detail = err.strip() or out.strip() or f"exit {code}"
                raise RuntimeError(f"cannot use {workdir!r} in container {self._container!r} "
                                   f"(it needs a POSIX sh): {detail}")
        except BaseException:
            forget_executor(self._executor_record)
            self._executor_record = None
            raise
        facts = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        shell = "bash" if facts.get("shell") == "bash" else "sh"
        container_timeout = facts.get("timeout") == "yes"
        has_python3 = facts.get("python3") == "yes"
        self._info = {"container_id": info["id"], "workdir": workdir, "shell": shell,
                      "container_timeout": container_timeout, "python3": has_python3}
        self._environment = AttachedContainerEnvironment(
            self._docker_base(), info["id"], container_name=self._container,
            workspace_root=workdir,
            # The session's host anchor (project identity, notes), not a mirror
            # of the container's files.
            host_workspace_root=self._workspace_host,
            shell=shell, container_timeout=container_timeout, has_python3=has_python3)

    async def stop(self) -> None:
        """Detach. The container keeps running: Garuda does not own it."""
        if self._environment is None:
            return
        from garuda.workspace.executors import forget_executor

        forget_executor(self._executor_record)
        self._executor_record = None
        self._environment = None

    def get_environment(self) -> AttachedContainerEnvironment:
        if self._environment is None:
            raise RuntimeError("AttachedContainerWorkspace not started")
        return self._environment


def attached_stop_hint(record: dict) -> str:
    name = str(record.get("name"))
    host = record.get("docker_host")
    prefix = f"docker -H {shlex.quote(host)}" if host else "docker"
    return (f"it is an attached container Garuda does not own and never removes; check "
            f"`{prefix} top {shlex.quote(name)}` for commands left running, stop them, "
            "then remove the executor record")
