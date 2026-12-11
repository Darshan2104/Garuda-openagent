"""Workspace kind ``container``: attach to a running container Garuda does not own.

Docker is faked at ``asyncio.create_subprocess_exec``; the live proof against a
real container is in the PR description (`docker run ... python:3.12-slim`).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from garuda.interfaces import main
from garuda.workspace import evidence, executors
from garuda.workspace.attached import AttachedContainerEnvironment, AttachedContainerWorkspace
from garuda.workspace.executors import executor_records, executor_refusal, record_executor
from garuda.workspace.factory import (
    WORKSPACE_KINDS,
    WorkspaceStartError,
    container_options_refusal,
    create_environment,
    create_workspace,
)

CID = "c0ffee" * 10


@pytest.fixture(autouse=True)
def _isolated_leases(tmp_path, monkeypatch):
    monkeypatch.setenv("GARUDA_LEASES_DIR", str(tmp_path / "leases"))
    monkeypatch.delenv("DOCKER_HOST", raising=False)


class _Process:
    """A finished (or, with ``hang``, never-finishing) `docker exec` client.

    Its pipes hold ``out``/``err``; a hung one keeps them open until killed.
    """

    def __init__(self, code: int, out: str = "", err: str = "", *, hang: bool = False):
        self.returncode = code
        self._out, self._err = out.encode(), err.encode()
        self._hang = hang
        self.stdin: bytes | None = None
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.stdout.feed_data(self._out)
        self.stderr.feed_data(self._err)
        self._done = asyncio.Event()
        if not hang:
            self.kill()

    async def communicate(self, input=None):
        self.stdin = input
        if self._hang:
            await asyncio.sleep(3600)
        return self._out, self._err

    def kill(self):
        if not self._done.is_set():
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self._done.set()

    async def wait(self):
        await self._done.wait()
        return self.returncode


class FakeDocker:
    """Answers inspect/exec/cp the way a running container would, and logs argv."""

    def __init__(self, *, running=True, workdir="/app",
                 probe="shell=bash\ntimeout=yes\npython3=yes\n",
                 probe_code=0, inspect_code=0):
        self.calls: list[list[str]] = []
        self.processes: list[_Process] = []
        self.running, self.workdir = running, workdir
        self.probe, self.probe_code, self.inspect_code = probe, probe_code, inspect_code
        self.hang_commands = False  # a shell command never finishes
        self.kill_code = 0  # what the timeout's process-group kill answers

    async def __call__(self, *argv, **_kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        process = self._answer(argv)
        self.processes.append(process)
        return process

    def _answer(self, argv):
        verb = argv[3] if argv[1] == "-H" else argv[1]
        if verb == "inspect":
            if self.inspect_code:
                return _Process(self.inspect_code, err="Error: No such object: dev")
            return _Process(0, json.dumps([{
                "Id": CID, "Name": "/dev",
                "State": {"Running": self.running,
                          "Status": "running" if self.running else "exited",
                          "StartedAt": "2026-12-01T00:00:00Z"},
                "Config": {"WorkingDir": self.workdir},
            }]))
        if verb == "exec" and "probe" in argv:
            return _Process(self.probe_code, self.probe,
                            "no such directory" if self.probe_code else "")
        if verb == "exec" and argv[-2:-1] == ["kill"]:
            return _Process(self.kill_code)
        if verb == "exec" and self.hang_commands and argv[4:5] in (["-c"], ["-lc"]):
            return _Process(0, "partial-output\n", hang=True)
        return _Process(0, "ok\n")


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return fake


def _destructive(calls):
    return [c for c in calls if {"rm", "stop", "kill", "run", "create", "start"} & set(c[1:3])]


# -- options ----------------------------------------------------------------------


def test_container_is_a_classified_nonlocal_kind():
    assert "container" in WORKSPACE_KINDS
    assert evidence.host_backed("container") is False
    with pytest.raises(RuntimeError, match="create_workspace"):
        create_environment("container", ".")


@pytest.mark.parametrize("kind,container,workdir,code", [
    ("container", None, None, "workspace.container_required"),
    ("container", "  ", None, "workspace.container_required"),
    ("docker", "dev", None, "workspace.container_kind"),
    ("local", None, "/app", "workspace.container_kind"),
    ("container", "dev", "app", "workspace.container_workdir"),
])
def test_attach_options_refuse_before_anything_starts(kind, container, workdir, code):
    refusal = container_options_refusal(kind, container, workdir)
    assert refusal is not None and refusal.startswith(code)


def test_attach_options_accept_a_container_and_absolute_workdir():
    assert container_options_refusal("container", "dev", None) is None
    assert container_options_refusal("container", "dev", "/srv/app") is None
    assert container_options_refusal("docker", None, None) is None


async def test_create_workspace_refuses_mismatched_options(tmp_path, docker):
    with pytest.raises(ValueError, match="container_required"):
        await create_workspace("container", tmp_path)
    with pytest.raises(ValueError, match="container_kind"):
        await create_workspace("docker", tmp_path, container="dev")
    assert docker.calls == []


@pytest.mark.parametrize("argv,code", [
    (["--workspace-kind", "container"], "workspace.container_required"),
    (["--container", "dev"], "workspace.container_kind"),
    (["--workspace-kind", "container", "--container", "dev", "--container-workdir", "app"],
     "workspace.container_workdir"),
])
async def test_run_refuses_bad_attach_options_before_a_session(tmp_path, capsys, argv, code):
    args = main.build_parser().parse_args(
        ["run", "--workspace", str(tmp_path), "-t", "x", *argv])
    assert await main.run_task_guarded(args) == 2
    assert capsys.readouterr().err.startswith(f"Error: {code}")


async def test_run_refuses_host_acceptance_checks_with_an_attached_container(
        tmp_path, capsys, docker):
    args = main.build_parser().parse_args(
        ["run", "--workspace", str(tmp_path), "-t", "x", "--workspace-kind", "container",
         "--container", "dev", "--check", "pytest -q"])
    assert await main.run_task_guarded(args) == 2
    assert capsys.readouterr().err.startswith("Error: verification.workspace_unsupported")
    assert docker.calls == []


def test_run_parser_accepts_the_attach_options(tmp_path):
    args = main.build_parser().parse_args(
        ["run", "-t", "x", "--workspace-kind", "container", "--container", "dev",
         "--container-workdir", "/srv/app"])
    assert (args.workspace_kind, args.container, args.container_workdir) == (
        "container", "dev", "/srv/app")


# -- attach lifecycle ---------------------------------------------------------------


async def test_attach_uses_the_image_workdir_and_never_owns_the_container(tmp_path, docker):
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    assert isinstance(env, AttachedContainerEnvironment)
    assert env.workspace_root == "/app"
    assert env.container_id == CID and env.container_name == "dev"
    # The host path is the session anchor only.
    assert env.host_workspace_root == str(tmp_path.resolve())
    [(path, record)] = executor_records(tmp_path)
    assert record["kind"] == "container" and record["owned"] is False
    assert record["container_id"] == CID and record["started_at"] == "2026-12-01T00:00:00Z"
    assert workspace.describe() == {"container": "dev", "container_id": CID, "workdir": "/app",
                                    "shell": "bash", "container_timeout": True, "python3": True,
                                    "owned": False}

    await workspace.stop()
    assert executor_records(tmp_path) == []
    assert _destructive(docker.calls) == []
    with pytest.raises(RuntimeError, match="not started"):
        workspace.get_environment()


async def test_explicit_workdir_wins_and_empty_image_workdir_falls_back_to_root(tmp_path, docker):
    workspace = await create_workspace("container", tmp_path, container="dev",
                                       container_workdir="/srv/app")
    assert workspace.get_environment().workspace_root == "/srv/app"
    assert docker.calls[-1][-1] == "/srv/app"  # the probe checked it exists
    await workspace.stop()
    docker.workdir = ""
    workspace = await create_workspace("container", tmp_path, container="dev")
    assert workspace.get_environment().workspace_root == "/"
    await workspace.stop()


async def test_a_stopped_container_is_refused_and_leaves_no_record(tmp_path, docker):
    docker.running = False
    with pytest.raises(WorkspaceStartError, match="container 'dev' is not running .*exited"):
        await create_workspace("container", tmp_path, container="dev")
    assert executor_records(tmp_path) == []
    assert _destructive(docker.calls) == []


async def test_a_missing_container_is_a_typed_start_failure(tmp_path, docker):
    docker.inspect_code = 1
    with pytest.raises(WorkspaceStartError, match="container workspace could not start "
                                                  "container 'dev'.*No such object"):
        await create_workspace("container", tmp_path, container="dev")


async def test_a_missing_workdir_is_refused_and_the_record_removed(tmp_path, docker):
    docker.probe_code, docker.probe = 3, ""
    with pytest.raises(WorkspaceStartError, match="cannot use '/nope'.*no such directory"):
        await create_workspace("container", tmp_path, container="dev", container_workdir="/nope")
    assert executor_records(tmp_path) == []


async def test_commands_run_inside_the_container_by_id_in_a_non_login_shell(tmp_path, docker):
    # A login shell sources /etc/profile, which on Debian images resets PATH and
    # drops the image's `ENV PATH` (go, cargo); `docker exec` itself keeps it.
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    result = await env.execute("ls", timeout=10)
    assert result.exit_code == 0
    argv = docker.calls[-1]
    assert argv[:5] == ["docker", "exec", CID, "bash", "-c"]
    assert argv[5].startswith("timeout --kill-after=5s 10s bash -c ")
    assert "cd /app && ls" in argv[5] and "-lc" not in argv[5]


async def test_an_image_without_bash_or_coreutils_timeout_uses_sh(tmp_path, docker):
    docker.probe = "shell=sh\ntimeout=no\n"
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.execute("ls", timeout=None)
    assert docker.calls[-1][:6] == ["docker", "exec", CID, "sh", "-c", "cd /app && ls"]
    assert workspace.describe()["container_timeout"] is False


async def test_a_relative_cwd_resolves_against_the_attach_workdir(tmp_path, docker):
    # `docker exec` starts in the image WORKDIR (/app here), not the attach workdir,
    # so a relative cwd must be joined to the workspace root before `cd`.
    docker.probe = "shell=sh\ntimeout=no\n"
    workspace = await create_workspace("container", tmp_path, container="dev",
                                       container_workdir="/srv/app")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.execute("pwd", timeout=None, cwd="sub")
    assert docker.calls[-1][5] == "cd /srv/app/sub && pwd"
    await env.execute("pwd", timeout=None, cwd="/opt/x")
    assert docker.calls[-1][5] == "cd /opt/x && pwd"
    await env.execute("pwd", timeout=None)
    assert docker.calls[-1][5] == "cd /srv/app && pwd"


async def test_a_relative_cwd_resolves_against_the_image_workdir(tmp_path, docker):
    # No --container-workdir: the root is the image WORKDIR (/app in the fake).
    docker.probe = "shell=sh\ntimeout=no\n"
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.execute("pwd", timeout=None, cwd="sub")
    assert docker.calls[-1][5] == "cd /app/sub && pwd"


async def test_a_relative_cwd_under_the_image_workdir_root(tmp_path, docker):
    docker.probe, docker.workdir = "shell=sh\ntimeout=no\n", ""
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.execute("pwd", timeout=None, cwd="sub")
    assert docker.calls[-1][5] == "cd /sub && pwd"


async def test_a_relative_cwd_is_quoted_and_dotdot_is_not_normalized(tmp_path, docker):
    # Joined to the root, then shell-quoted as one word; `..` is left to `cd`,
    # as the file tools of this environment leave it (no extra confinement).
    docker.probe = "shell=sh\ntimeout=no\n"
    workspace = await create_workspace("container", tmp_path, container="dev",
                                       container_workdir="/srv/app")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.execute("pwd", timeout=None, cwd="my dir/it's")
    assert docker.calls[-1][5] == "cd '/srv/app/my dir/it'\"'\"'s' && pwd"
    await env.execute("pwd", timeout=None, cwd="../other")
    assert docker.calls[-1][5] == "cd /srv/app/../other && pwd"


@pytest.mark.parametrize("kill_code,message", [
    (0, "timed out after 0.2s and was killed."),
    (3, "could not confirm the command was killed"),
])
async def test_without_coreutils_timeout_a_timeout_kills_the_exec_process_group(
        tmp_path, docker, kill_code, message):
    # busybox `timeout` lacks --kill-after and signals only its direct child, so
    # the command records its own pid (it leads the exec's process group) and a
    # timeout kills that group; the result says killed only when that worked.
    docker.probe = "shell=sh\ntimeout=no\npython3=yes\n"
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    docker.hang_commands, docker.kill_code = True, kill_code
    result = await env.execute("sleep 100 & sleep 101", timeout=0.2)
    command, kill = docker.calls
    pidfile = kill[-1]
    assert pidfile.startswith("/tmp/.garuda-exec-") and pidfile.endswith(".pid")
    assert command[3:5] == ["sh", "-c"]
    assert command[5].startswith(f"{{ echo $$ > {pidfile}; }} 2>/dev/null; trap ")
    assert command[5].endswith("cd /app && sleep 100 & sleep 101")
    assert kill[:5] == ["docker", "exec", CID, "sh", "-c"] and 'kill -9 -"$p"' in kill[5]
    assert result.exit_code == 124 and message in result.stderr
    # What the command printed before the timeout is kept (#1089).
    assert result.truncated and result.stdout == "partial-output\n"


async def test_writes_create_parents_and_land_in_the_container(tmp_path, docker):
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.write_file("src/pkg/new.py", "x = 1\n")
    assert docker.calls[0] == ["docker", "exec", CID, "mkdir", "-p", "--", "/app/src/pkg"]
    assert not (tmp_path / "src").exists()


async def test_writes_go_through_the_exec_user_not_docker_cp(tmp_path, docker):
    # `docker cp` of a fresh host file replaced an edited file's owner and mode
    # (a 0755 script lost its exec bit); a redirect by the exec user keeps the
    # inode's owner, group and mode, and a new file gets that user's defaults.
    workspace = await create_workspace("container", tmp_path, container="dev")
    env = workspace.get_environment()
    docker.calls.clear()
    await env.write_file("run.sh", "#!/bin/sh\necho é\n")
    assert not any(call[1] == "cp" for call in docker.calls)
    assert docker.calls[-1] == ["docker", "exec", "-i", CID, "sh", "-c", 'cat > "$1"', "write",
                                "/app/run.sh"]
    assert docker.processes[-1].stdin == "#!/bin/sh\necho é\n".encode()


async def test_docker_host_is_used_for_every_call(tmp_path, docker):
    workspace = await create_workspace("container", tmp_path, container="dev",
                                       docker_host="ssh://builder")
    await workspace.get_environment().execute("true", timeout=5)
    assert all(call[:3] == ["docker", "-H", "ssh://builder"] for call in docker.calls)
    [(_path, record)] = executor_records(tmp_path)
    assert record["docker_host"] == "ssh://builder"


def test_attached_workspace_rejects_a_relative_workdir(tmp_path):
    with pytest.raises(ValueError, match="absolute"):
        AttachedContainerWorkspace(tmp_path, "dev", workdir="app")


# -- runner wiring ------------------------------------------------------------------


async def test_resolve_environment_attaches_from_config_and_cleanup_only_detaches(
        tmp_path, docker):
    from garuda.interfaces.runner import cleanup_workspace, resolve_environment
    from garuda.types import AgentConfig

    config = AgentConfig(container="dev", container_workdir="/srv/app")
    env, handle = await resolve_environment("container", str(tmp_path), "ignored", config=config)
    assert env.workspace_root == "/srv/app"
    await cleanup_workspace(handle)
    assert executor_records(tmp_path) == []
    assert _destructive(docker.calls) == []


# -- executor records (#730) --------------------------------------------------------


@pytest.mark.parametrize("answer,gone,why", [
    ((1, "Error: No such object: dev"), True, "no such container"),
    ((0, f"{'f' * 60} true 2026-12-01T00:00:00Z"), True, "replaced"),
    ((0, f"{CID} false 2026-12-01T00:00:00Z"), True, "stopped"),
    ((0, f"{CID} true 2026-12-02T00:00:00Z"), True, "restarted"),
    ((0, f"{CID} true 2026-12-01T00:00:00Z"), False, "still runs"),
    ((1, "permission denied on the socket"), False, "could not confirm"),
    ((None, "No such file or directory: 'docker'"), False, "could not confirm"),
])
def test_an_attached_record_is_proved_stale_only_by_the_container_state(
        tmp_path, monkeypatch, answer, gone, why):
    monkeypatch.setattr(executors, "_probe", lambda argv: answer)
    record = {"kind": "container", "name": "dev", "owned": False, "container_id": CID,
              "started_at": "2026-12-01T00:00:00Z"}
    result = executors.executor_gone(record)
    assert result[0] is gone and why in result[1]


def test_a_live_attachment_refuses_reclaim_without_suggesting_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(executors, "_probe",
                        lambda argv: (0, f"{CID} true 2026-12-01T00:00:00Z"))
    path = record_executor(tmp_path, "container", "dev", owned=False, container_id=CID,
                           started_at="2026-12-01T00:00:00Z", docker_host=None)
    refusal = executor_refusal(tmp_path)
    assert "rm -f" not in refusal and "never removes" in refusal
    assert "docker top dev" in refusal and str(path) in refusal
    monkeypatch.setattr(executors, "_probe", lambda argv: (1, "Error: No such object: dev"))
    assert executor_refusal(tmp_path) is None
    assert executor_records(tmp_path) == []


# -- background tasks ---------------------------------------------------------------


async def test_background_tasks_refuse_clearly_without_python3(tmp_path, docker):
    from garuda.tools.background import BashBackgroundTool
    from garuda.tools.protocol import ToolContext

    docker.probe = "shell=sh\ntimeout=no\npython3=no\n"
    workspace = await create_workspace("container", tmp_path, container="dev")
    assert workspace.describe()["python3"] is False
    env = workspace.get_environment()
    docker.calls.clear()
    result = await BashBackgroundTool().execute(
        {"command": "sleep 5"}, env, ToolContext(session_id="s"))
    assert result.is_error
    assert "Background tasks are unavailable in this container" in result.content
    assert "python3" in result.content
    assert docker.calls == []  # refused before anything ran


async def test_background_tasks_are_offered_when_python3_is_there(tmp_path, docker):
    workspace = await create_workspace("container", tmp_path, container="dev")
    assert workspace.get_environment().background_unsupported is None


# -- live: a real container ---------------------------------------------------------


def _live_image(image: str) -> None:
    import shutil
    import subprocess

    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available")
    try:
        found = subprocess.run(["docker", "image", "inspect", image],
                               capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        found = False
    if not found:
        pytest.skip(f"docker daemon or local image {image} not available (never pulled here)")


def _docker(*argv: str) -> str:
    import subprocess

    return subprocess.run(["docker", *argv], capture_output=True, text=True,
                          timeout=60, check=True).stdout.strip()


@pytest.fixture
def live_container(request):
    import uuid

    image, *run_args = request.param
    _live_image(image)
    name = f"garuda-test-attach-{uuid.uuid4().hex[:8]}"
    _docker("run", "-d", "--name", name, *run_args, image, "sleep", "infinity")
    try:
        yield name
    finally:
        import subprocess

        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


@pytest.mark.parametrize("live_container", [[
    "python:3.12-slim", "-e",
    "PATH=/opt/tool/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
]], indirect=True)
async def test_live_edit_keeps_owner_mode_and_commands_keep_the_image_path(
        tmp_path, live_container):
    _docker("exec", live_container, "sh", "-c",
            "useradd -m dev && mkdir -p /opt/tool/bin "
            "&& printf '#!/bin/sh\\necho tool\\n' > /opt/tool/bin/mytool "
            "&& chmod 755 /opt/tool/bin/mytool "
            "&& printf '#!/bin/sh\\necho hi\\n' > /home/dev/run.sh "
            "&& chmod 750 /home/dev/run.sh && chown dev:dev /home/dev/run.sh")
    workspace = AttachedContainerWorkspace(tmp_path, live_container, workdir="/home/dev")
    await workspace.start()
    try:
        env = workspace.get_environment()
        result = await env.execute("mytool", timeout=30)
        assert (result.exit_code, result.stdout) == (0, "tool\n")
        await env.write_file("run.sh", "#!/bin/sh\necho edited\n")
        assert _docker("exec", live_container, "stat", "-c", "%U:%G %a",
                       "/home/dev/run.sh") == "dev:dev 750"
        assert _docker("exec", "-u", "dev", live_container, "/home/dev/run.sh") == "edited"
    finally:
        await workspace.stop()


@pytest.mark.parametrize("live_container", [["python:3.12-slim", "-u", "1234:1234"]],
                         indirect=True)
async def test_live_new_file_belongs_to_the_exec_user(tmp_path, live_container):
    workspace = AttachedContainerWorkspace(tmp_path, live_container, workdir="/tmp")
    await workspace.start()
    try:
        await workspace.get_environment().write_file("sub/new.txt", "x\n")
        assert _docker("exec", live_container, "stat", "-c", "%u:%g %a",
                       "/tmp/sub/new.txt") == "1234:1234 644"
    finally:
        await workspace.stop()


@pytest.mark.parametrize("live_container", [["alpine"]], indirect=True)
async def test_live_busybox_timeout_kills_the_whole_command(tmp_path, live_container):
    workspace = AttachedContainerWorkspace(tmp_path, live_container, workdir="/")
    await workspace.start()
    try:
        assert workspace.describe()["container_timeout"] is False
        env = workspace.get_environment()
        result = await env.execute("sleep 300 & sleep 301; echo done", timeout=1)
        assert result.exit_code == 124 and "was killed" in result.stderr
        await asyncio.sleep(0.5)
        # Killed processes linger only as zombies of the init-less PID 1.
        live = _docker("exec", live_container, "sh", "-c",
                       "for s in /proc/[0-9]*/stat; do cat $s; echo; done 2>/dev/null")
        assert not [line for line in live.splitlines()
                    if "(sleep)" in line and " Z " not in line and line.split()[0] != "1"]
        assert _docker("exec", live_container, "sh", "-c",
                       "ls -a /tmp | grep -c garuda-exec || true") == "0"
    finally:
        await workspace.stop()
