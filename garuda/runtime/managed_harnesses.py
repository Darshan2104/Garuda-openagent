"""Garuda-managed harness versions (``harnesses.managed_versions``, #1056).

Off by default. When the global ``settings.yaml`` sets
``harnesses: {managed_versions: true}``:

- ``garuda runtime install ID VERSION`` installs an npm package side by side
  in ``<settings dir>/harnesses/<ID>/<VERSION>/`` (an npm ``--prefix``
  directory) and pins it as ``<ID>/current``. Garuda only runs ``npm
  install``; the harness keeps using the user's own CLI login.
- A launch of a pinned harness runs ``<VERSION>/node_modules/.bin/<bin>``
  instead of the first copy on PATH.
- A new flow snapshots every pin when it starts (its *admission*, recorded in
  the flow session's ``harness_admission``) and takes a hold on those copies.
  Every launch in that flow, including a resume after a pause, runs the
  admitted copy; a harness that had no pin at admission keeps today's PATH
  lookup. A moved pin only changes new flows. An admitted copy that is gone
  refuses the launch; another copy is never substituted.
- :func:`prune` removes versions that are neither pinned nor held. A hold ends
  when its flow completes or its session is deleted.

With the setting off nothing here reads the store or changes a lookup.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

SETTINGS_KEY = "harnesses"
_KEYS = frozenset({"managed_versions"})
#: The Codex CLI itself (not an ACP adapter): quota recovery runs ``codex --version``.
CODEX_CLI = "codex-cli"
#: Known npm packages: tool id -> (package, executable name or None for the manifest's).
PACKAGES: dict[str, tuple[str, str | None]] = {
    "claude": ("@agentclientprotocol/claude-agent-acp", None),
    "codex": ("@agentclientprotocol/codex-acp", None),
    CODEX_CLI: ("@openai/codex", "codex"),
}
_TOOL = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?")
_BIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
_PACKAGE = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
_HOLDS = "holds"

#: The admission of the flow whose step is launching (set by :func:`launching`).
_SCOPE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "garuda_managed_harness_scope", default=None)


class ManagedHarnessError(ValueError):
    """A managed-version request that cannot be carried out; the message says why."""


# -- setting -----------------------------------------------------------------------------


def parse_settings(value: object) -> bool:
    """``harnesses.managed_versions`` from the ``harnesses`` value of the global settings.

    Absent means off. A non-mapping, an unknown key or a non-boolean raises ``ValueError``.
    """
    if value is None:
        return False
    if not isinstance(value, Mapping):
        raise ValueError("harnesses must be a mapping")
    unknown = sorted(str(k) for k in value if k not in _KEYS)
    if unknown:
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; only managed_versions is supported")
    flag = value.get("managed_versions", False)
    if not isinstance(flag, bool):
        raise ValueError("managed_versions must be true or false")
    return flag


def enabled(settings: Mapping[str, Any] | None = None) -> bool:
    """Whether managed versions are on; an unreadable or invalid setting means off
    (``garuda doctor`` reports it as ``settings.invalid``)."""
    try:
        if settings is None:
            from garuda.config.agent_home import read_global_settings

            settings = read_global_settings()
        return parse_settings(settings.get(SETTINGS_KEY))
    except Exception:
        return False


# -- store -------------------------------------------------------------------------------


def root() -> Path:
    from garuda.config.agent_home import global_settings_path

    return global_settings_path().expanduser().parent / "harnesses"


def _tool(tool: str) -> str:
    if not isinstance(tool, str) or not _TOOL.fullmatch(tool) or tool == _HOLDS:
        raise ManagedHarnessError(f"invalid harness id {tool!r}")
    return tool


def _version(version: str) -> str:
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ManagedHarnessError(
            f"invalid version {version!r}: give an exact version such as 1.2.3")
    return version


def _bin(name: str) -> str:
    if not isinstance(name, str) or not _BIN.fullmatch(name):
        raise ManagedHarnessError(f"invalid executable name {name!r}")
    return name


def executable(tool: str, version: str, bin_name: str) -> Path:
    return root() / _tool(tool) / _version(version) / "node_modules" / ".bin" / _bin(bin_name)


def _is_executable_file(path: str | os.PathLike) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def pinned(tool: str) -> dict | None:
    """``{"version", "bin", "package"}`` of the tool's pin, ``None`` without one.

    A damaged pin raises :class:`ManagedHarnessError`: it must refuse, not
    fall back to the PATH copy.
    """
    path = root() / _tool(tool) / "current"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ManagedHarnessError(f"cannot read the {tool} pin {path}: {exc}") from exc
    try:
        pin = json.loads(raw)
        if (not isinstance(pin, dict) or set(pin) != {"version", "bin", "package"}
                or not isinstance(pin["package"], str)):
            raise ValueError("unexpected keys")
        _version(pin["version"])
        _bin(pin["bin"])
    except ValueError as exc:
        raise ManagedHarnessError(f"the {tool} pin {path} is damaged; run "
                                  f"`garuda runtime install {tool} VERSION` again") from exc
    return pin


def _write_json(path: Path, document: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "x", encoding="utf-8") as handle:
        json.dump(document, handle)
    os.replace(tmp, path)


def install(tool: str, version: str, *, package: str | None = None,
            bin_name: str | None = None, run=subprocess.run) -> Path:
    """Install ``package@version`` side by side, pin it, prune, and return its executable.

    ``bin_name`` is the executable the package provides (the manifest's command
    for a harness id). An installed version is reused. A failed install leaves
    no version directory behind.
    """
    if not enabled():
        raise ManagedHarnessError("harnesses.managed_versions is off; turn it on in your "
                                  "global settings.yaml first")
    _tool(tool)
    _version(version)
    known_package, known_bin = PACKAGES.get(tool, (None, None))
    package = package or known_package
    bin_name = known_bin or bin_name
    if not package:
        raise ManagedHarnessError(f"no known npm package for {tool}; pass --package")
    if not _PACKAGE.fullmatch(package):
        raise ManagedHarnessError(f"invalid npm package name {package!r}")
    if not bin_name:
        raise ManagedHarnessError(f"{tool} has no executable name to launch")
    _bin(bin_name)
    target = root() / tool / version
    launched = target / "node_modules" / ".bin" / bin_name
    if not (target.is_dir() and not target.is_symlink() and _is_executable_file(launched)):
        npm = shutil.which("npm")
        if npm is None:
            raise ManagedHarnessError("npm is not on PATH; install Node.js first")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = target.parent / f".install-{version}-{uuid.uuid4().hex}"
        staging.mkdir(mode=0o700)
        try:
            result = run([npm, "install", "--prefix", str(staging), f"{package}@{version}"],
                         stdin=subprocess.DEVNULL, check=False)
            staged = staging / "node_modules" / ".bin" / bin_name
            if result.returncode != 0:
                raise ManagedHarnessError(f"npm install {package}@{version} failed "
                                          f"(exit {result.returncode})")
            if not _is_executable_file(staged):
                raise ManagedHarnessError(f"{package}@{version} provides no executable {bin_name}")
            if target.exists() or target.is_symlink():
                raise ManagedHarnessError(f"{target} exists but is not a complete install; "
                                          "remove it and install again")
            os.rename(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
    _write_json(root() / tool / "current",
                {"version": version, "bin": bin_name, "package": package})
    prune()
    return launched


# -- resolution --------------------------------------------------------------------------


def launch_executable(manifest, fallback) -> tuple[str | None, str | None, bool]:
    """``(executable, refusal, managed)`` for a launch of ``manifest`` with the flag on.

    ``fallback(command)`` is today's lookup. Inside a flow admitted with
    managed versions, the admitted copy (or, without one, the PATH copy) is
    used; otherwise the pin. A gone admitted copy or a damaged pin returns no
    executable and the refusal to show.
    """
    command = tuple(manifest.command or ())
    rid = manifest.runtime_id
    if not command or os.path.isabs(command[0]) or not _TOOL.fullmatch(rid):
        return fallback(manifest.command), None, False
    scope = _SCOPE.get()
    if scope is not None:
        entry = scope["harnesses"].get(rid)
        if not isinstance(entry, dict) or entry.get("managed") is not True:
            return fallback(manifest.command), None, False
        if entry.get("error"):
            return None, f"{rid}: this flow was admitted with a damaged pin: {entry['error']}", True
        path = entry.get("executable")
        if _admitted_path(rid, entry.get("version"), path) and _is_executable_file(path):
            return path, None, True
        return None, (f"the {rid} {entry.get('version')} this flow was admitted with "
                      f"({path}) is no longer installed; reinstall it with `garuda runtime "
                      f"install {rid} {entry.get('version')}` to continue this flow"), True
    try:
        pin = pinned(rid)
    except ManagedHarnessError as exc:
        return None, str(exc), True
    if pin is None:
        return fallback(manifest.command), None, False
    path = executable(rid, pin["version"], pin["bin"])
    if _is_executable_file(path):
        return str(path), None, True
    return None, (f"the pinned {rid} {pin['version']} is not installed at {path}; run "
                  f"`garuda runtime install {rid} {pin['version']}`"), True


def _admitted_path(rid: str, version: object, path: object) -> bool:
    """Whether ``path`` is exactly the store's copy of ``rid`` at ``version``: an
    admission in session meta never points a launch outside the store."""
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    try:
        expected = executable(rid, version, os.path.basename(path))  # type: ignore[arg-type]
    except ManagedHarnessError:
        return False
    return os.path.normpath(path) == os.path.normpath(str(expected))


def observe(runtime_id: str, executable_path: str, version: str | None) -> None:
    """Note the PATH copy a flow step resolved (shown by ``flow show``); no-op outside a flow."""
    scope = _SCOPE.get()
    if scope is not None and runtime_id not in scope["harnesses"]:
        scope["observed"].setdefault(runtime_id, {
            "executable": executable_path, "version": version or "unknown", "managed": False})


def codex_cli_executable() -> str | None:
    """The pinned Codex CLI for quota recovery, ``None`` when off or unpinned.

    A pinned copy that is gone raises ``FileNotFoundError``.
    """
    if not enabled():
        return None
    pin = pinned(CODEX_CLI)
    if pin is None:
        return None
    path = executable(CODEX_CLI, pin["version"], pin["bin"])
    if not _is_executable_file(path):
        raise FileNotFoundError(f"the pinned {CODEX_CLI} {pin['version']} is not installed "
                                f"at {path}")
    return str(path)


# -- flows: admission, scope, holds ------------------------------------------------------


def _tools() -> list[str]:
    base = root()
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir()
                  if p.is_dir() and not p.is_symlink() and _TOOL.fullmatch(p.name)
                  and p.name != _HOLDS)


def admit(store, flow_session: str) -> dict:
    """Snapshot every pin for a new flow, hold those copies, and return the
    ``harness_admission`` document to publish."""
    harnesses: dict[str, dict] = {}
    for tool in _tools():
        try:
            pin = pinned(tool)
        except ManagedHarnessError as exc:
            # Recorded so the launch refuses instead of silently using PATH.
            harnesses[tool] = {"executable": None, "version": None, "managed": True,
                               "error": str(exc)}
            continue
        if pin is not None:
            harnesses[tool] = {"executable": str(executable(tool, pin["version"], pin["bin"])),
                               "version": pin["version"], "managed": True}
    paths = [e["executable"] for e in harnesses.values() if e["executable"]]
    _write_json(root() / _HOLDS / f"{_session_name(flow_session)}.json",
                {"version": 1, "flow_session": flow_session,
                 "sessions_root": str(Path(store.root).resolve()), "paths": paths})
    return {"version": 1, "harnesses": harnesses}


def _session_name(flow_session: str) -> str:
    if not isinstance(flow_session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", flow_session):
        raise ManagedHarnessError(f"invalid flow session id {flow_session!r}")
    return flow_session


@contextlib.contextmanager
def launching(store, flow_session: str | None, *, record: bool = True) -> Iterator[None]:
    """Launch inside the flow's admission: its admitted copies, never a newer pin.

    A no-op with the flag off, outside a flow, or for a flow admitted without
    managed versions (it resolves like a new launch). With ``record``, the PATH
    copies a step resolved are added to the admission for ``flow show`` (best
    effort; the owned worker passes ``False``: its parent owns the flow metadata).
    """
    if not flow_session or store is None or not enabled():
        yield
        return
    meta = store.load_meta(flow_session)
    admission = meta.get("harness_admission") if isinstance(meta, dict) else None
    if not isinstance(admission, dict) or not isinstance(admission.get("harnesses"), dict):
        yield
        return
    scope = {"harnesses": dict(admission["harnesses"]), "observed": {}}
    token = _SCOPE.set(scope)
    try:
        yield
    finally:
        _SCOPE.reset(token)
        if record and scope["observed"]:
            with contextlib.suppress(Exception):
                current = store.load_meta(flow_session).get("harness_admission") or admission
                merged = {**scope["observed"], **dict(current.get("harnesses") or {})}
                store.update_meta(flow_session, {"harness_admission": {**current,
                                                                       "harnesses": merged}})


def release(flow_session: str) -> list[Path]:
    """End a completed flow's hold and prune; never raises (a flow is already done)."""
    if not enabled():
        return []
    try:
        hold = root() / _HOLDS / f"{_session_name(flow_session)}.json"
        hold.unlink(missing_ok=True)
        return prune()
    except Exception:
        import logging

        logging.getLogger(__name__).warning("could not prune managed harness versions",
                                            exc_info=True)
        return []


def _hold_live(hold: dict) -> bool:
    from garuda.core.sessions import SessionStore

    try:
        meta = SessionStore(hold["sessions_root"]).load_meta(hold["flow_session"])
    except FileNotFoundError:
        return False
    except Exception:
        return True  # unreadable is not proof that the flow ended
    return not (isinstance(meta, dict) and meta.get("flow_state") == "completed")


def _held_paths() -> list[str] | None:
    """Paths held by live flows; ``None`` when any hold is unreadable (prune nothing)."""
    holds = root() / _HOLDS
    paths: list[str] = []
    if not holds.is_dir():
        return paths
    for path in holds.glob("*.json"):
        try:
            hold = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(hold, dict) or not isinstance(hold.get("paths"), list)
                    or not isinstance(hold.get("flow_session"), str)
                    or not isinstance(hold.get("sessions_root"), str)):
                return None
        except (OSError, ValueError):
            return None
        if _hold_live(hold):
            paths += [p for p in hold["paths"] if isinstance(p, str)]
        else:
            path.unlink(missing_ok=True)
    return paths


def _recovery_codex() -> list[str] | None:
    """The Codex CLI quota recovery records; kept while recovery may run it.

    ``None`` when its settings cannot be read (prune nothing)."""
    try:
        from garuda.flows.quota_recovery import RecoveryStore

        found = RecoveryStore().settings().get("codex_executable")
    except Exception:
        return None
    return [found] if isinstance(found, str) else []


def _inside(path: str, directory: Path) -> bool:
    candidates = {os.path.abspath(path), os.path.realpath(path)}
    bases = {os.path.abspath(directory), os.path.realpath(directory)}
    return any(c == b or c.startswith(b + os.sep) for c in candidates for b in bases)


def prune() -> list[Path]:
    """Remove version directories that are neither pinned nor held; returns them."""
    held = _held_paths()
    recovery = _recovery_codex()
    if held is None or recovery is None:
        return []
    held += recovery
    removed: list[Path] = []
    for tool in _tools():
        try:
            pin = pinned(tool)
        except ManagedHarnessError:
            continue  # a damaged pin: keep every version of this tool
        tool_dir = root() / tool
        for entry in tool_dir.iterdir():
            if (not _VERSION.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir()
                    or (pin is not None and entry.name == pin["version"])
                    or any(_inside(p, entry) for p in held)):
                continue
            shutil.rmtree(entry)
            removed.append(entry)
    return removed


# -- reporting ---------------------------------------------------------------------------


def show_lines(meta: dict) -> list[str]:
    """``flow show`` lines for the flow's admitted harnesses; none without an admission."""
    admission = meta.get("harness_admission") if isinstance(meta, dict) else None
    harnesses = admission.get("harnesses") if isinstance(admission, dict) else None
    if not isinstance(harnesses, dict):
        return []
    lines = []
    for rid, entry in sorted(harnesses.items()):
        if not isinstance(entry, dict):
            continue
        if entry.get("error"):
            lines.append(f"  harness {rid}: {entry['error']}")
            continue
        managed = " (managed)" if entry.get("managed") else ""
        lines.append(f"  harness {rid}: {entry.get('version')} at {entry.get('executable')}{managed}")
    return lines


def path_diagnostic(manifest, record, probe_version):
    """Doctor's note on the PATH copy of a harness when managed versions are on.

    A pin whose PATH copy reports another version warns
    (``harness.path_differs_from_pin``); no pin is an info line
    (``harness.unpinned``). ``None`` when there is nothing to say.
    ``probe_version(manifest, argv)`` returns the version ``argv`` reports
    (the caller passes the adapter catalog's probe, so this generic runtime
    module stays free of ACP imports).
    """
    from garuda.diagnostics import diagnostic

    rid = manifest.runtime_id
    command = tuple(manifest.command or ())
    if not command or os.path.isabs(command[0]) or not _TOOL.fullmatch(rid):
        return None
    try:
        pin = pinned(rid)
    except ManagedHarnessError:
        return None  # the harness line already refuses with the reason
    if pin is None:
        return diagnostic("harness.unpinned", f"{rid}: no managed version; launches the PATH copy",
                          runtime=rid)
    on_path = shutil.which(command[0])
    if on_path is None:
        return None
    args = tuple(manifest.version_args or ())
    version = (probe_version(manifest, (on_path, *args[1:]))
               if args and args[0] == command[0] else "unknown")
    if version == pin["version"]:
        return None
    return diagnostic("harness.path_differs_from_pin",
                      f"{rid}: the copy on PATH ({on_path}, {version}) differs from the pinned "
                      f"{pin['version']}; flows launch the pinned copy",
                      level="warning", runtime=rid, version=pin["version"])
