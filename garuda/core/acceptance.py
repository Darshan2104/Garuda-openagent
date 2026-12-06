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
    return f"garuda-check-{uuid.uuid4().hex}"


def docker_check_argv(run, image: str, workspace, *, workdir: str, env=None,
                      name: str) -> list[str]:
    """The ``docker run`` argv of a docker check: the C.8a read-only confinement
    (:func:`garuda.workspace.confined_acp.docker_argv`), named so a timed-out
    container can be removed, never pulling, with no network."""
    from garuda.workspace.confined_acp import Confinement, docker_argv

    command = ["sh", "-c", run] if isinstance(run, str) else list(run)
    argv = docker_argv(workspace, Confinement(image=image), command, user=check_user())
    argv[argv.index("-w") + 1] = workdir
    at = len(argv) - len(command) - 1  # the image; the check env comes last, so it wins
    argv[at:at] = [part for key, value in dict(env or {}).items()
                   for part in ("-e", f"{key}={value}")]
    argv[2:2] = ["--name", name, "--pull", "never", "--network", "none"]
    return argv


def classify_docker(receipt: dict, image: str) -> dict:
    """Name a launched docker check whose image vanished before it started."""
    if (receipt.get("status") == "failed" and receipt.get("exit_code") == 125
            and "no such image" in (receipt.get("output_tail") or "").lower()):
        receipt.update(code=DOCKER_IMAGE_MISSING,
                       reason=f"the image {image} is not present locally")
    return receipt


def _run_docker(check: dict, receipt: dict, root: Path, cwd: Path, changed, timeout) -> dict:
    from garuda.workspace.confined_acp import _docker_env, remove_container

    image = receipt["image"]
    refused = docker_preflight(image)
    if refused is not None:
        return {**receipt, "status": "refused", "code": refused[0], "reason": refused[1]}
    name = container_name()
    argv = docker_check_argv(check["run"], image, root, workdir=container_cwd(root, cwd),
                             env=check.get("env"), name=name)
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
              timeout: float = 900.0) -> dict:
    """Run one acceptance check and return its receipt."""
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
        return _run_docker(check, receipt, root, cwd, changed, timeout)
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
    receipts = [run_check(check, authority, workspace, changed, timeout=timeout)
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
