"""Attributed verification receipts (plan task C.5, #158).

*Verification* says whether a check the user stands behind passed. Each check
carries the authority it came from:

- ``user-config`` (your ``garuda.yaml``), ``trusted-project`` (a project file
  whose exact bytes you trusted) and ``user-request`` (``--check``) are
  **acceptance checks**: they may make verification ``passed`` or ``failed``;
- ``agent-suggested`` — the commands the native completion gate ran on the
  agent's word, or an ACP agent's own checks — only ever set the
  **self-check**, never verification. The native gate keeps its own record
  and its authoritative-grader provenance (B.2).

With no acceptance check, verification is ``unavailable`` with
``verification.no_trusted_check``.

Each acceptance check runs after the session, in its workspace, and leaves a
receipt: the authority, the exact command, the code fingerprint it ran
against (a digest of the tree's HEAD, status and dirty files), exit code and
a bounded, redacted output tail. A check that changes the tree voids its own
evidence. If the session changed the **test infrastructure that check
depends on** — ``conftest.py`` for pytest, ``package.json`` for ``npm test``
— that check cannot pass verification (``verification.test_infra_changed``);
an edit to some other tool's infrastructure leaves it alone.

A ``mode: docker`` check runs the same command in a container instead of on
the host, with the confinement read-only ACP runs use (C.8a,
:mod:`garuda.workspace.confined_acp`): the workspace mounted read-only at
``/workspace`` (the check's ``cwd`` inside it), no network, your own uid and
gid (never root) with no capabilities, writable scratch only in ``/tmp`` and
``/scratch``, and
only the check's own ``env`` (no host environment, so no host credential). The
image is the check's ``image``, else :data:`DEFAULT_CHECK_IMAGE`; Garuda never
pulls it. The same timeout, output capture and before/after fingerprint rule
apply. When Docker or the image is missing the check is ``refused`` with
``verification.docker_unavailable`` or ``verification.docker_image_missing``
and never launched. A check that is not run never counts towards ``passed``.

A docker check's container is labelled with its session and with the Garuda
process that launched it (pid, start identity, host). ``--rm`` removes it once
its command exits; if that process dies first (a crash, SIGKILL),
:func:`remove_orphaned_check_containers` (run by ``garuda runtime recover``)
removes it once the process is proved gone, never while it runs.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import time
import uuid
from pathlib import Path

ACCEPTANCE = ("user-config", "trusted-project", "user-request")
OUTPUT_TAIL = 2000

#: The image of a ``mode: docker`` check that names none; also the default of
#: ``garuda sessions merge --image``. It must already be present locally.
DEFAULT_CHECK_IMAGE = "python:3.12-slim"
DOCKER_UNAVAILABLE = "verification.docker_unavailable"
DOCKER_IMAGE_MISSING = "verification.docker_image_missing"
#: Every docker check container carries ``garuda.check=<session id>`` (a flow's
#: checks: the flow session) and the ``.pid``, ``.identity`` and ``.host`` of the
#: Garuda process that launched it and awaits its result.
CHECK_LABEL = "garuda.check"
CHECK_CONTAINER_PREFIX = "garuda-check-"

#: First command word -> the test-infrastructure files its result depends on.
INFRA = {
    "pytest": ("conftest.py", "*/conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg",
               "tox.ini"),
    "tox": ("tox.ini", "pyproject.toml", "setup.cfg"),
    "npm": ("package.json", "package-lock.json", "jest.config.*", "vitest.config.*",
            ".babelrc*", "tsconfig*.json"),
    "yarn": ("package.json", "yarn.lock", "jest.config.*", "vitest.config.*"),
    "pnpm": ("package.json", "pnpm-lock.yaml", "jest.config.*", "vitest.config.*"),
    "jest": ("package.json", "jest.config.*", ".babelrc*"),
    "vitest": ("package.json", "vitest.config.*", "vite.config.*"),
    "cargo": ("Cargo.toml", "Cargo.lock", "build.rs", ".cargo/*"),
    "go": ("go.mod", "go.sum"),
    "make": ("Makefile", "makefile", "GNUmakefile", "*.mk"),
    "bundle": ("Gemfile", "Gemfile.lock", "Rakefile", ".rspec"),
}


def _words(run) -> list[str]:
    if isinstance(run, (list, tuple)):
        return list(run)
    try:
        return shlex.split(run)
    except ValueError:
        return run.split()


def infra_patterns(run) -> tuple[str, ...]:
    """The infrastructure a check's result depends on, from its command."""
    words = [w for w in _words(run) if "=" not in w or w.startswith("-")]
    while len(words) >= 2:
        executable = Path(words[0]).name
        if executable in ("uv", "poetry", "pipenv", "hatch") and words[1] == "run":
            words = words[2:]
        elif words[1] == "-m" and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", executable):
            words = words[2:]
        else:
            break
    return INFRA.get(Path(words[0]).name, ()) if words else ()


def infra_changed(run, changed: list[str]) -> list[str]:
    patterns = infra_patterns(run)
    return sorted(p for p in changed for pat in patterns if fnmatch.fnmatch(p, pat))


def fingerprint(workspace) -> str | None:
    try:
        from garuda.workspace.diff import capture_baseline

        state = capture_baseline(workspace).to_dict()
    except Exception:
        return None
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:16]


def _tail(text: str) -> str:
    from garuda.context.redact import redact_text

    clean, _ = redact_text(text[-OUTPUT_TAIL * 2:])
    return clean[-OUTPUT_TAIL:]


def evaluate_receipt(receipt: dict, *, before, after, exit_code, output: str,
                     changed: list[str], duration_s: float, run=None) -> dict:
    """Pure verdict policy shared by synchronous and supervised execution."""
    receipt = dict(receipt)
    receipt.update(exit_code=exit_code, fingerprint=before, output_tail=_tail(output),
                   duration_s=round(duration_s, 3))
    touched = infra_changed(receipt["run"] if run is None else run, changed)
    if before is None or before != after:
        receipt.update(status="void", reason="the check changed the tree it was checking")
    elif exit_code is None:
        receipt.update(status="failed", reason=output)
    elif touched:
        receipt.update(status="unverified", infra_changed=touched,
                       code="verification.test_infra_changed",
                       reason="the session changed test infrastructure this check depends on")
    else:
        receipt["status"] = "passed" if exit_code == 0 else "failed"
    return receipt


def docker_preflight(image: str, *, timeout: float = 60.0) -> tuple[str, str] | None:
    """Why a docker check cannot launch, as ``(code, reason)``; None when it can.

    Asks the Docker daemon for the image without pulling it, so a missing
    executable, an unreachable daemon and an absent image are told apart.
    """
    from garuda.workspace.confined_acp import _docker_env

    docker = shutil.which("docker")
    if docker is None:
        return DOCKER_UNAVAILABLE, "Docker is not available (no docker executable on PATH)"
    try:
        result = subprocess.run([docker, "image", "inspect", "--format", "{{.Id}}", image],
                                capture_output=True, timeout=timeout,
                                stdin=subprocess.DEVNULL, env=_docker_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return DOCKER_UNAVAILABLE, f"Docker did not answer: {exc}"
    if result.returncode == 0:
        return None
    error = " ".join(result.stderr.decode(errors="replace").split())
    if "no such image" in error.lower():
        return DOCKER_IMAGE_MISSING, (f"the image {image} is not present locally; Garuda "
                                      f"never pulls a check image (run `docker pull {image}`)")
    return DOCKER_UNAVAILABLE, f"Docker is not usable: {error[-300:]}"


def container_cwd(root, cwd) -> str | None:
    """The container directory for host ``cwd`` inside ``root``; None if it leaves it."""
    from garuda.workspace.confined_acp import CONTAINER_WORKSPACE

    rel = os.path.relpath(os.path.realpath(cwd), os.path.realpath(root))
    if rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel):
        return None
    return posixpath.normpath(posixpath.join(CONTAINER_WORKSPACE, Path(rel).as_posix()))


def check_user() -> tuple[int, int]:
    """Who a docker check runs as: you, so it reads the workspace exactly as a
    host check would (uid 65534 cannot enter a ``0700`` workspace); never root."""
    uid, gid = os.getuid(), os.getgid()
    return (uid, gid) if uid and gid else (65534, 65534)


def container_name() -> str:
    return f"{CHECK_CONTAINER_PREFIX}{uuid.uuid4().hex}"


def _host_tag() -> str:
    """This process's host (boot, pid namespace, machine) as a label value; "" off Linux.

    A pid says whether a process lives only on the host and pid namespace that
    recorded it, so a container labelled elsewhere (a shared Docker daemon) is
    never judged by a local pid.
    """
    from garuda.runtime.ownership import host_identity

    host = host_identity()
    if host is None:
        return ""
    return hashlib.sha256(json.dumps(host, sort_keys=True).encode()).hexdigest()[:32]


def check_labels(session_id: str | None) -> list[str]:
    """The ``--label`` argv of a docker check container: its session and the
    Garuda process that launches it and waits for it (this one)."""
    from garuda.runtime.recovery import _process_identity

    pid = os.getpid()
    try:
        identity = _process_identity(pid) or "unknown"
    except Exception:  # noqa: BLE001 - an unknown identity is never proved dead while live
        identity = "unknown"
    labels = {CHECK_LABEL: session_id or "", f"{CHECK_LABEL}.pid": str(pid),
              f"{CHECK_LABEL}.identity": identity, f"{CHECK_LABEL}.host": _host_tag()}
    return [part for key, value in labels.items() for part in ("--label", f"{key}={value}")]


def remove_orphaned_check_containers(session_id: str | None = None, *,
                                     liveness=None) -> list[str]:
    """Remove docker check containers whose Garuda process is gone; returns notes.

    Killing Garuda mid-check (a crash, SIGKILL) leaves the check's container
    running until its command exits (``--rm`` only removes it then). Only a
    container named ``garuda-check-*``, labelled by a process of this host
    (boot, pid namespace, machine) whose pid and start identity prove it dead,
    is removed. A container of a live process, or one that cannot be proved
    gone, or of another host, is kept. ``session_id`` limits the sweep to that
    session's checks (a flow's checks carry the flow session). Without Docker
    there is nothing to remove; a Docker that does not answer is a note.
    """
    from garuda.workspace.confined_acp import _docker_env

    if liveness is None:
        from garuda.runtime.ownership import owner_liveness as liveness
    docker = shutil.which("docker")
    if docker is None:
        return []

    def call(*args):
        return subprocess.run([docker, *args], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL, env=_docker_env())

    selector = f"{CHECK_LABEL}={session_id}" if session_id else CHECK_LABEL
    try:
        listed = call("container", "ls", "--all", "--quiet", "--no-trunc",
                      "--filter", f"label={selector}")
        if listed.returncode != 0:
            raise OSError(" ".join(listed.stderr.split())[-200:] or "docker container ls failed")
        ids = listed.stdout.split()
        if not ids:
            return []
        inspected = call("container", "inspect", *ids)
        if inspected.returncode != 0:
            raise OSError(" ".join(inspected.stderr.split())[-200:] or "docker inspect failed")
        rows = json.loads(inspected.stdout)
        if not isinstance(rows, list):
            raise ValueError("docker inspect did not return a list")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return [f"leftover docker check containers were not inspected: {exc}"]
    host, notes = _host_tag(), []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "").lstrip("/")
        labels = (row.get("Config") or {}).get("Labels") or {}
        if (not name.startswith(CHECK_CONTAINER_PREFIX) or not isinstance(labels, dict)
                or not host or labels.get(f"{CHECK_LABEL}.host") != host):
            continue  # not a check container, or launched where this host's pids say nothing
        pid = labels.get(f"{CHECK_LABEL}.pid", "")
        owner = {"pid": int(pid) if pid.isdigit() else 0,
                 "identity": labels.get(f"{CHECK_LABEL}.identity")}
        session = labels.get(CHECK_LABEL) or "unknown"
        if owner["pid"] <= 1 or liveness(owner) is not False:
            notes.append(f"kept check container {name} of session {session}: its Garuda "
                         f"process (pid {pid}) is running or cannot be proved gone")
            continue
        try:
            removed = call("rm", "--force", str(row.get("Id") or name)).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            removed = False
        notes.append(f"removed leftover check container {name} of session {session}: its "
                     f"Garuda process (pid {pid}) is gone" if removed else
                     f"could not remove leftover check container {name} of session {session}; "
                     f"run `docker rm -f {name}`")
    return notes


def docker_check_images(checks) -> list[str]:
    """The images of the docker checks among ``(check, authority)`` pairs that
    would run (an acceptance authority), each once."""
    images = [check.get("image") or DEFAULT_CHECK_IMAGE for check, authority in checks
              if authority in ACCEPTANCE and check.get("mode", "host") == "docker"]
    return list(dict.fromkeys(images))


def docker_checks_refusal(images) -> tuple[str, str] | None:
    """Why docker checks with these images cannot run, as ``(code, reason)``; None
    when they can. Asked before a run or flow starts, so a missing Docker or image
    refuses before any agent spends quota; each check asks again when it runs."""
    for image in dict.fromkeys(images):
        refused = docker_preflight(image)
        if refused is not None:
            return refused[0], (f"a `mode: docker` check cannot run: {refused[1]}; "
                                "nothing was started")
    return None


def docker_check_argv(run, image: str, workspace, *, workdir: str, env=None,
                      name: str, session_id: str | None = None) -> list[str]:
    """The ``docker run`` argv of a docker check: the C.8a read-only confinement
    (:func:`garuda.workspace.confined_acp.docker_argv`), named so a timed-out
    container can be removed, labelled (:func:`check_labels`) so one a crashed
    Garuda left can be, never pulling, with no network."""
    from garuda.workspace.confined_acp import Confinement, docker_argv

    command = ["sh", "-c", run] if isinstance(run, str) else list(run)
    argv = docker_argv(workspace, Confinement(image=image), command, user=check_user())
    argv[argv.index("-w") + 1] = workdir
    at = len(argv) - len(command) - 1  # the image; the check env comes last, so it wins
    argv[at:at] = [part for key, value in dict(env or {}).items()
                   for part in ("-e", f"{key}={value}")]
    argv[2:2] = ["--name", name, *check_labels(session_id), "--pull", "never",
                 "--network", "none"]
    return argv


def classify_docker(receipt: dict, image: str) -> dict:
    """Name a launched docker check whose image vanished before it started."""
    if (receipt.get("status") == "failed" and receipt.get("exit_code") == 125
            and "no such image" in (receipt.get("output_tail") or "").lower()):
        receipt.update(code=DOCKER_IMAGE_MISSING,
                       reason=f"the image {image} is not present locally")
    return receipt


def _run_docker(check: dict, receipt: dict, root: Path, cwd: Path, changed, timeout,
                session_id: str | None = None) -> dict:
    from garuda.workspace.confined_acp import _docker_env, remove_container

    image = receipt["image"]
    refused = docker_preflight(image)
    if refused is not None:
        return {**receipt, "status": "refused", "code": refused[0], "reason": refused[1]}
    name = container_name()
    argv = docker_check_argv(check["run"], image, root, workdir=container_cwd(root, cwd),
                             env=check.get("env"), name=name, session_id=session_id)
    before = fingerprint(root)
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout,
                                stdin=subprocess.DEVNULL, env=_docker_env())
        exit_code, output = result.returncode, (result.stdout + result.stderr).decode(
            errors="replace")
    except subprocess.TimeoutExpired:
        # Killing the client leaves its container running: remove it by name.
        remove_container(argv[0], name)
        exit_code, output = None, "timed out"
    except OSError as exc:
        exit_code, output = None, f"could not run: {exc}"
    after = fingerprint(root)
    return classify_docker(evaluate_receipt(
        receipt, before=before, after=after, exit_code=exit_code, output=output,
        changed=changed, duration_s=time.time() - receipt["started_at"]), image)


def run_check(check: dict, authority: str, workspace, changed: list[str], *,
              timeout: float = 900.0, session_id: str | None = None) -> dict:
    """Run one acceptance check and return its receipt (``session_id`` labels a
    docker check's container)."""
    root = Path(workspace).resolve()
    run = check["run"]
    receipt = {"run": run, "authority": authority, "cwd": check.get("cwd", "."),
               "mode": check.get("mode", "host"), "started_at": time.time()}
    if receipt["mode"] == "docker":
        receipt["image"] = check.get("image") or DEFAULT_CHECK_IMAGE
    if authority not in ACCEPTANCE:
        return {**receipt, "status": "refused", "reason": f"{authority} is not an acceptance authority"}
    if receipt["mode"] not in ("host", "docker"):
        return {**receipt, "status": "refused", "reason": f"unknown check mode {receipt['mode']!r}"}
    cwd = (root / receipt["cwd"]).resolve()
    if cwd != root and root not in cwd.parents:
        return {**receipt, "status": "refused", "reason": "cwd leaves the workspace"}
    if receipt["mode"] == "docker":
        return _run_docker(check, receipt, root, cwd, changed, timeout, session_id)
    before = fingerprint(root)
    env = {**os.environ, **(check.get("env") or {})}
    try:
        result = subprocess.run(run, shell=isinstance(run, str), cwd=cwd, env=env,
                                capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        exit_code, output = result.returncode, (result.stdout + result.stderr).decode(
            errors="replace")
    except subprocess.TimeoutExpired:
        exit_code, output = None, "timed out"
    except OSError as exc:
        exit_code, output = None, f"could not run: {exc}"
    after = fingerprint(root)
    return evaluate_receipt(receipt, before=before, after=after, exit_code=exit_code,
                            output=output, changed=changed,
                            duration_s=time.time() - receipt["started_at"])


def verification_from(receipts: list[dict]) -> dict:
    """The session's verification from its acceptance receipts."""
    counted = [r for r in receipts if r.get("authority") in ACCEPTANCE
               and r.get("status") in ("passed", "failed")]
    authorities = sorted({r["authority"] for r in counted})
    if any(r["status"] == "failed" for r in counted):
        return {"status": "failed", "authority": ",".join(authorities)}
    if counted and all(r["status"] == "passed" for r in counted) and len(counted) == len(
            [r for r in receipts if r.get("authority") in ACCEPTANCE]):
        return {"status": "passed", "authority": ",".join(authorities)}
    if any(r.get("status") in ("void", "unverified") for r in receipts):
        return {"status": "invalidated", "code": "verification.test_infra_changed"
                if any(r.get("status") == "unverified" for r in receipts)
                else "verification.check_changed_tree"}
    return {"status": "unavailable", "code": "verification.no_trusted_check"}


def accept(store, session_id: str, workspace, checks: list[tuple[dict, str]], *,
           timeout: float = 900.0) -> dict:
    """Run every acceptance check for a finished session and record the result.

    ``checks`` pairs each check with its authority. The session's outcome and
    self-check are left exactly as they were; only verification changes.
    ``timeout`` bounds each check command (``check_limits.timeout_sec``).
    """
    meta = store.load_meta(session_id)
    changed = [str(p) for p in (meta.get("delta_changed") or [])]
    receipts = [run_check(check, authority, workspace, changed, timeout=timeout,
                          session_id=session_id)
                for check, authority in checks]
    verification = verification_from(receipts)

    def update(current):
        state = dict(current.get("state") or {})
        kept = (state.get("verification") or {})
        if not checks and kept.get("status") in ("passed", "failed"):
            return {"acceptance_receipts": []}  # an authoritative grader's verdict stands
        if state:
            state["verification"] = verification
        return {"acceptance_receipts": receipts, **({"state": state} if state else {})}

    store.mutate_meta(session_id, update)
    return verification


def checks_with_authority(resolved) -> list[tuple[dict, str]]:
    """The effective checks paired with the authority of the file they came from."""
    if resolved is None:
        return []
    out = []
    for i, check in enumerate(resolved.config.get("checks", [])):
        source = resolved.provenance.get(f"checks[{i}]", "")
        out.append((check, source if source in ACCEPTANCE else "agent-suggested"))
    return out
