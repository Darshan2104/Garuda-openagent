"""Read-only ACP runs use Docker (plan task C.8a, #158).

An external ACP run with effective ``readonly`` permissions runs only in
Docker confinement, and only when a preflight proves it:

- the source is mounted read-only (a write into it fails, and into its
  ``.git`` too);
- scratch space is writable and bounded (``/scratch``, ``/tmp``);
- the container user is not root, has no capabilities and cannot gain any;
  it is you (your uid and gid, see :func:`container_user`), so it reads the
  workspace as you do;
- the workspace is readable (a uid that cannot list it would leave the
  harness blind);
- no Docker socket, host home or other workspace is mounted, and nothing
  from a host credential store (extra mounts under a hidden directory of your
  home, or the socket, are refused);
- the image holds a usable runtime you authorized in it — Garuda passes no
  host credential into the container.

Otherwise the run refuses with ``workspace.readonly_unenforced``. There is no
silent host substitution: a worktree or the no-edits guardrail is never offered
in its place. The harness's image (and any read-only tool mounts) come only from
your user ``garuda.yaml``:

.. code-block:: yaml

    harnesses:
      claude: {confinement: {image: my-claude-acp:latest}}

The one exception is a weaker tier you choose yourself (#1137): with
``harnesses.<id>.readonly_without_docker: copy`` in your user file and no image
configured for that harness, a read-only *flow step or parallel member* runs on
the host against a throwaway copy of the workspace snapshot, in the harness's
read-only mode with every edit and execute ask denied, and the real workspace
is compared afterwards (:func:`readonly_tier`). That is **separation, not
confinement**: the agent can still read host files you can read and write
outside the workspace. It is recorded as ``separated``, never as
``confinement`` or Docker. With an image configured the setting has no effect.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from garuda.runtime.roles import RolePlan

CONTAINER_WORKSPACE = "/workspace"
CODE = "workspace.readonly_unenforced"
_PROBE = (
    'test "$(id -u)" != 0'
    " && ls /workspace >/dev/null"
    " && ! touch /workspace/.garuda-probe 2>/dev/null"
    " && { test ! -d /workspace/.git || ! touch /workspace/.git/.garuda-probe 2>/dev/null; }"
    " && touch /scratch/.garuda-probe && test ! -e /var/run/docker.sock"
)


class ConfinementRefused(Exception):
    def __init__(self, message: str):
        self.message = " ".join(message.splitlines())
        super().__init__(f"{CODE}: {self.message}")
        self.code = CODE


@dataclass(frozen=True)
class Confinement:
    image: str
    command: tuple[str, ...] = ()
    mounts: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_config(cls, harness: dict | None) -> "Confinement | None":
        spec = (harness or {}).get("confinement")
        if not spec:
            return None
        return cls(image=spec["image"], command=tuple(spec.get("command", ())),
                   mounts=tuple(spec.get("mounts", ())))


#: The harnesses the separated tier supports, and the harness mode each runs in:
#: Claude Code's ask-first ``default`` and Codex's own ``read-only`` sandbox. OpenCode
#: has no mode Garuda can classify as read-only (both of its modes are ``auto``),
#: so denied asks would enforce nothing there; it is refused (#1137).
SEPARATED_MODES = {"claude": "default", "codex": "read-only"}
#: The only accepted value of ``harnesses.<id>.readonly_without_docker``.
SEPARATED_METHOD = "copy"
#: The harness tools a separated session asks its adapter to remove, where the
#: adapter takes such a request. claude-agent-acp (0.110.1 checked) passes
#: ``_meta.claudeCode.options`` on ``session/new`` and ``session/load`` to the Claude
#: Agent SDK, whose ``disallowedTools`` removes these file-write and shell tools.
#: Codex's adapter has no such option (its ``read-only`` mode is its OS sandbox),
#: so it sends nothing (#1137).
SEPARATED_DISALLOWED_TOOLS = {
    "claude": ("Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit"),
}


def separated_session_meta(runtime_id: str) -> dict | None:
    """The ACP ``_meta`` a separated session on ``runtime_id`` sends, or ``None``."""
    tools = SEPARATED_DISALLOWED_TOOLS.get(runtime_id)
    if not tools:
        return None
    return {"claudeCode": {"options": {"disallowedTools": list(tools)}}}


def readonly_tier(harness: dict | None, runtime_id: str) -> str | None:
    """How a read-only step on ``runtime_id`` would run: ``"docker"`` when an
    image is configured (the opt-in is then ignored), ``"separated"`` when the
    user opted in with ``readonly_without_docker: copy`` on a supported harness,
    otherwise ``None`` (refused, ``workspace.readonly_unenforced``)."""
    harness = harness or {}
    if Confinement.from_config(harness) is not None:
        return "docker"
    if harness.get("readonly_without_docker") == SEPARATED_METHOD and runtime_id in SEPARATED_MODES:
        return "separated"
    return None


def separated_unsupported(harness: dict | None, runtime_id: str) -> str | None:
    """Why an opted-in harness still cannot use the separated tier, or ``None``."""
    harness = harness or {}
    if (Confinement.from_config(harness) is None
            and harness.get("readonly_without_docker") == SEPARATED_METHOD
            and runtime_id not in SEPARATED_MODES):
        return (f"readonly_without_docker is not supported on {runtime_id}: it has no "
                "permission mode Garuda can classify as read-only, so denied asks would "
                "enforce nothing; configure a confinement image")
    return None


def required_confinement(runtime_id: str, role: RolePlan | None) -> Confinement:
    """Get the trusted image for a readonly launch without running a probe."""
    if role is not None:
        if role.kind != "acp" or role.runtime_id != runtime_id:
            raise ConfinementRefused("the selected harness differs from the readonly role")
        harness = role.harness
    else:
        from garuda.config.garuda_yaml import load_file, user_path

        harness = (load_file(user_path()) or {}).get("harnesses", {}).get(runtime_id)
    return require_image(Confinement.from_config(harness))


def _check_mounts(mounts, workspace: Path) -> None:
    home = Path.home().resolve()
    for source in mounts:
        path = Path(source).resolve()
        rel = path.relative_to(home).parts if path.is_relative_to(home) else ()
        if rel and rel[0].startswith("."):
            raise ConfinementRefused(f"{source} is a hidden directory of your home "
                                     "(a possible credential store)")
        if path == home:
            raise ConfinementRefused("your home directory cannot be mounted")
        if "docker.sock" in path.name:
            raise ConfinementRefused("the Docker socket cannot be mounted")
        if path == workspace or workspace in path.parents or path in workspace.parents:
            raise ConfinementRefused(f"{source} overlaps the workspace")


def container_user() -> tuple[int, int]:
    """Who a confined container runs as: you, so it reads a ``0700`` workspace
    exactly as you do (uid 65534 cannot enter it); 65534 only when Garuda runs
    as root, never root. Every mount stays read-only, so this grants no write."""
    uid, gid = os.getuid(), os.getgid()
    return (uid, gid) if uid and gid else (65534, 65534)


def docker_argv(workspace, confinement: Confinement, command: list[str], *,
                user: tuple[int, int] | None = None) -> list[str]:
    """``user`` is the container's uid and gid (default :func:`container_user`),
    never root; it owns ``/scratch``."""
    user = container_user() if user is None else user
    if 0 in user:
        raise ValueError("the confined user cannot be root")
    uid, gid = user
    docker = shutil.which("docker") or "docker"
    ws = str(Path(workspace).resolve())
    argv = [
        docker, "run", "-i", "--rm", "--read-only",
        "--user", f"{uid}:{gid}", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--tmpfs", "/tmp:rw,size=256m,mode=1777",
        "--tmpfs", f"/scratch:rw,size=512m,uid={uid},gid={gid},mode=700",
        "-e", "HOME=/scratch", "-e", "TMPDIR=/scratch",
        "-v", f"{ws}:{CONTAINER_WORKSPACE}:ro", "-w", CONTAINER_WORKSPACE,
    ]
    for source in confinement.mounts:
        real = str(Path(source).resolve())
        argv += ["-v", f"{real}:{real}:ro"]
    return argv + [confinement.image, *command]


def require_image(confinement: Confinement | None) -> Confinement:
    """Require a configured image without starting a Docker probe."""
    if confinement is None:
        raise ConfinementRefused("this harness has no confinement image configured "
                                 "(harnesses.<id>.confinement.image in your garuda.yaml)")
    return confinement


def preflight(workspace, confinement: Confinement | None, *, timeout: float = 120) -> None:
    """Prove the confinement holds, or refuse. Never substitutes the host."""
    confinement = require_image(confinement)
    if shutil.which("docker") is None:
        raise ConfinementRefused("Docker is not available")
    root = Path(workspace).resolve()
    _check_mounts(confinement.mounts, root)
    argv = docker_argv(root, confinement, ["sh", "-c", _PROBE])
    argv.insert(2, "--pull")
    argv.insert(3, "never")
    argv.insert(4, "--network")
    argv.insert(5, "none")
    # Named, so a timed-out probe can be removed (see remove_container).
    name = f"garuda-probe-{uuid.uuid4().hex}"
    argv[2:2] = ["--name", name]
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout,
                                stdin=subprocess.DEVNULL, env=_docker_env())
    except subprocess.TimeoutExpired as exc:
        remove_container(argv[0], name)
        raise ConfinementRefused(f"the confinement probe did not run: {exc}") from exc
    except OSError as exc:
        raise ConfinementRefused(f"the confinement probe did not run: {exc}") from exc
    if result.returncode != 0:
        raise ConfinementRefused(
            "the confinement probe failed (the image is missing, runs as root, or the "
            "source was writable or unreadable): " + result.stderr.decode(errors="replace").strip()[-300:])
    for leftover in (root / ".garuda-probe", root / ".git" / ".garuda-probe"):
        if leftover.exists():
            raise ConfinementRefused(f"the probe wrote {leftover}; the source is not read-only")


def remove_container(docker: str, name: str) -> None:
    """Remove the named container of a ``docker run`` that timed out. Best effort.

    ``subprocess.run`` kills only the ``docker run`` client on a timeout; its
    container goes on running (``--rm`` removes it only once it exits).
    """
    try:
        subprocess.run([docker, "rm", "--force", name], capture_output=True, timeout=60,
                       stdin=subprocess.DEVNULL, env=_docker_env())
    except (OSError, subprocess.TimeoutExpired):
        pass


def _docker_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "LANG")
    return {k: os.environ[k] for k in keep if k in os.environ}
