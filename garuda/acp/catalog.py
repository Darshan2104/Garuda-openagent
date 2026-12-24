"""Harness manifest catalog, discovery, and health (P1.1, issue #31).

Built-in stubs plus generic configured manifests resolve to `DiscoveredRuntime`
records: executable presence, probed version, login state, capabilities, and
warnings. Discovery only ever runs the version/auth probes a trusted global
manifest declares — it never synthesizes login, install, or token-reading
commands, and unknown versions or missing tools surface as guidance instead
of guesses.

Disablement is trusted-global only: `load_trusted_disabled` reads the
`disabled_runtimes` list from the user-level global settings (the same trust
anchor as project-code authorization). Project configuration is
recommendation-only — `project_disabled` entries are reported as warnings on
the discovered record and never applied.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from garuda.acp.adapter import AcpRuntime
from garuda.acp.authority import AuthorityPolicy
from garuda.runtime.protocol import AuthStatus, HealthStatus, RuntimeKind
from garuda.runtime.registry import RuntimeRegistry

logger = logging.getLogger(__name__)

BUILTIN_DIR = os.path.join(os.path.dirname(__file__), "builtin")
BUILTIN_MANIFEST_FILES = (
    "claude.json", "codex.json", "cursor.json", "opencode.json", "pi.json", "goose.json",
    "omp.json",
)

#: Tested vendor command pairs. Other trusted ACP manifests use the generic
#: path, which supplies protocol and launch protections but no vendor promise.
BUILTIN_COMMANDS = {
    "claude": ("claude-agent-acp",),
    "codex": ("codex-acp",),
    "cursor": ("agent", "acp"),
    "opencode": ("opencode", "acp"),
    "pi": ("pi-acp",),
    "goose": ("goose", "acp"),
    "omp": ("omp", "acp"),
}
GENERIC_WARNING = (
    "generic adapter: standard capability set only; "
    "vendor-specific behavior is not guaranteed"
)

#: Harnesses with no configured manifest yet. Each resolves to an unavailable
#: entry explaining exactly how to enable it; tested launch commands arrive
#: with the P1 adapter issues rather than as guesses here.
BUILTIN_STUBS: tuple[dict[str, str], ...] = (
    {
        "runtime_id": "claude",
        "description": "Claude Code (subscription-backed, user-authenticated).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
    {
        "runtime_id": "codex",
        "description": "Codex (subscription-backed, user-authenticated).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
    {
        "runtime_id": "cursor",
        "description": "Cursor Agent (subscription-backed, user-authenticated).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
    {
        "runtime_id": "opencode",
        "description": "OpenCode (subscription-backed, user-authenticated).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
    {
        "runtime_id": "pi",
        "description": "Pi agent (subscription-backed, user-authenticated).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
    {
        "runtime_id": "goose",
        "description": "Goose (subscription-backed, user-authenticated).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
    {
        "runtime_id": "omp",
        "description": "oh-my-pi (user-authenticated; separate from pi).",
        "setup": "Add a global harness manifest with its ACP launch command.",
    },
)

PROBE_TIMEOUT = 10.0


class RuntimeSettingsError(ValueError):
    """The trusted runtime settings are unreadable or malformed. Fail-closed."""


@dataclass(frozen=True)
class DiscoveredRuntime:
    runtime_id: str
    kind: str
    available: bool
    executable: str | None = None
    version: str = "unknown"
    auth: AuthStatus = AuthStatus.UNKNOWN
    health: HealthStatus = HealthStatus.UNAVAILABLE
    capabilities: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
    login_flow: str = "user-cli"
    login_instructions: str = ""

    def describe(self) -> list[str]:
        lines = [
            f"{self.runtime_id} ({self.kind}): "
            + ("available" if self.available else "unavailable")
        ]
        lines.append(f"  version: {self.version}")
        lines.append(f"  auth: {self.auth.value}")
        if self.executable:
            lines.append(f"  executable: {self.executable}")
        if self.capabilities:
            lines.append(f"  capabilities: {', '.join(self.capabilities)}")
        for warning in self.warnings:
            lines.append(f"  warning: {warning}")
        return lines

    def describe_auth(self) -> list[str]:
        """Login, availability, and quota UX. Missing credentials produce
        guidance plus the vendor flow — never a scan, copy, or sign-in."""
        if self.auth is AuthStatus.AUTHENTICATED:
            lines = [f"{self.runtime_id}: logged in"]
        elif self.auth is AuthStatus.UNAUTHENTICATED:
            lines = [f"{self.runtime_id}: logged out"]
        else:
            lines = [f"{self.runtime_id}: login state unknown (checked only at run time)"]
        if self.auth is not AuthStatus.AUTHENTICATED and self.login_instructions:
            lines.append(f"  to log in: {self.login_instructions}")
        lines.append("  quota: shown only when the harness reports it")
        lines.append("  subscription use is governed by the vendor's policy")
        return lines


def _minimal_env() -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        # The account name, not a credential: Claude Code on macOS keys its
        # Keychain login by it and reports logged out without it.
        "USER": os.environ.get("USER", ""),
        "LANG": "C.UTF-8",
    }
    return {k: v for k, v in env.items() if v}


class FailedProbeOutput(str):
    """What a probe printed when it exited non-zero.

    Only a documented logged-out answer is read from it (``codex login
    status`` prints ``Not logged in`` and exits 1); a version or a logged-in
    answer from a failing command is never trusted.
    """


class ProbeTimedOut:
    """A probe that did not finish within its timeout (#932).

    Distinct from ``None`` (could not run) so discovery can say *why* a
    version is unknown. Never matched against a pattern.
    """

    __slots__ = ()


PROBE_TIMED_OUT = ProbeTimedOut()

#: What a probe runner returns: output, a timeout marker, or ``None`` if it could not run.
ProbeResult = str | ProbeTimedOut | None


def _run_probe(argv: tuple[str, ...], *, timeout: float) -> ProbeResult:
    try:
        result = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_minimal_env(),
            # A probe must never read the user's terminal: an interactive
            # prompt would otherwise block discovery until the timeout.
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return PROBE_TIMED_OUT
    except OSError:
        return None
    if result.returncode != 0:
        return FailedProbeOutput(result.stdout + result.stderr)
    return result.stdout + result.stderr


def _resolve_executable(command: tuple[str, ...] | None) -> str | None:
    if not command:
        return None
    binary = command[0]
    if os.path.isabs(binary):
        return binary if _is_executable_file(binary) else None
    return shutil.which(binary)


def _launch_executable(manifest) -> tuple[str | None, str | None, bool]:
    """``(executable, refusal, managed)``: the copy a launch of ``manifest`` runs.

    With ``harnesses.managed_versions`` off (the default) this is exactly
    :func:`_resolve_executable`. With it on, a pinned or flow-admitted managed
    copy wins (:mod:`garuda.runtime.managed_harnesses`).
    """
    from garuda.runtime import managed_harnesses

    if not managed_harnesses.enabled():
        return _resolve_executable(manifest.command), None, False
    return managed_harnesses.launch_executable(manifest, _resolve_executable)


def probe_version(manifest, argv: tuple[str, ...], *, run: Callable[..., ProbeResult] | None = None,
                  timeout: float | None = None) -> str:
    """The version ``argv`` reports, read with the manifest's pattern; ``"unknown"`` if none."""
    output = (run or _run_probe)(tuple(argv), timeout=manifest.version_timeout_sec or timeout
                                 or PROBE_TIMEOUT)
    if output is None or isinstance(output, (ProbeTimedOut, FailedProbeOutput)):
        return "unknown"
    if not manifest.version_pattern:
        return manifest.version
    match = re.search(manifest.version_pattern, output)
    return (match.group(1) if match and match.groups() else match.group(0)) if match else "unknown"


def _is_executable_file(path: str) -> bool:
    """A regular file with the execute bit; `os.access` alone accepts directories."""
    return os.path.isfile(path) and os.access(path, os.X_OK)


def discover(
    manifests,
    *,
    disabled: frozenset[str] | set[str] = frozenset(),
    project_disabled: frozenset[str] | set[str] = frozenset(),
    probe_timeout: float = PROBE_TIMEOUT,
    run_probe: Callable[..., ProbeResult] | None = None,
    cache_ttl: float | None = None,
) -> list[DiscoveredRuntime]:
    """Inspect configured harnesses without logging in, installing, or reading tokens.

    `disabled` is the trusted global set: those ids resolve to unavailable
    records and nothing else in the product may select them.
    `project_disabled` is recommendation-only: matching ids stay fully
    available and selectable, carrying a warning that the project suggestion
    was ignored — only global settings disable runtimes.

    With ``cache_ttl`` (seconds), a result recorded within that time for the
    same runtime, executable file and probe argv is reused instead of running
    the probes again (see :func:`_cached_inspect`).
    """
    run = run_probe or _run_probe
    by_id = {m.runtime_id: m for m in manifests}
    project_warned = set(project_disabled) - set(disabled)
    found: list[DiscoveredRuntime] = []
    for manifest in manifests:
        if manifest.runtime_id in disabled:
            found.append(
                DiscoveredRuntime(
                    runtime_id=manifest.runtime_id,
                    kind=manifest.kind.value,
                    available=False,
                    auth=AuthStatus.UNKNOWN,
                    warnings=("disabled by user configuration",),
                    login_flow=manifest.login.flow,
                    login_instructions=manifest.login.instructions,
                )
            )
            continue
        record = (
            _cached_inspect(manifest, run, probe_timeout, cache_ttl)
            if cache_ttl
            else _inspect(manifest, run, probe_timeout)
        )
        if manifest.runtime_id in project_warned:
            # `replace` keeps every other field (login flow, instructions, …)
            # so the advisory warning cannot silently drop login guidance.
            record = replace(
                record,
                warnings=(
                    *record.warnings,
                    "project suggests disabling this runtime — ignored: "
                    "only global settings disable runtimes",
                ),
            )
        found.append(record)
    for stub in BUILTIN_STUBS:
        if stub["runtime_id"] not in by_id:
            warnings = [stub["description"] + " " + stub["setup"]]
            if stub["runtime_id"] in disabled:
                warnings.append("disabled by user configuration")
            if stub["runtime_id"] in project_warned:
                warnings.append(
                    "project suggests disabling this runtime — ignored: "
                    "only global settings disable runtimes"
                )
            found.append(
                DiscoveredRuntime(
                    runtime_id=stub["runtime_id"],
                    kind=RuntimeKind.ACP.value,
                    available=False,
                    auth=AuthStatus.UNKNOWN,
                    warnings=tuple(warnings),
                )
            )
    return sorted(found, key=lambda d: d.runtime_id)


def load_trusted_disabled(settings: Mapping[str, Any] | None = None) -> frozenset[str]:
    """The runtime ids the user disabled in trusted global settings.

    With `settings=None` the global settings file is read. A missing file
    means nothing is disabled, but an unreadable or malformed file is an
    actionable error: substituting an empty mapping could start a runtime the
    user deliberately disabled.
    A present-but-malformed `disabled_runtimes` value raises
    `RuntimeSettingsError` (a `ValueError`):
    silently enabling a runtime the user meant to disable is the wrong
    direction to fail.
    """
    if settings is None:
        settings = load_trusted_runtime_settings()
    if not isinstance(settings, Mapping):
        raise RuntimeSettingsError("global settings must be a mapping")
    raw = settings.get("disabled_runtimes", [])
    if raw is None or raw == []:
        return frozenset()
    if not isinstance(raw, list) or any(not isinstance(v, str) or not v for v in raw):
        raise RuntimeSettingsError("disabled_runtimes must be a list of runtime id strings")
    return frozenset(raw)


def load_trusted_runtime_settings() -> Mapping[str, Any]:
    """Read the runtime trust anchor without converting parse failure to allow.

    Other settings consumers may safely fall back to their built-in defaults.
    Runtime disablement is different: an unreadable trust anchor is ambiguous
    about whether launching an executable is authorized, so callers must stop
    before discovery or selection.
    """
    from garuda.config.agent_home import global_settings_path

    path = global_settings_path()
    from garuda.config_sources import read_source_text, source_is_file

    if not source_is_file(Path(path)):
        return {}
    try:
        import yaml

        data = yaml.safe_load(read_source_text(Path(path)))
        if data is None:
            data = {}
    except (OSError, yaml.YAMLError) as exc:
        raise RuntimeSettingsError(f"cannot read trusted runtime settings {path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise RuntimeSettingsError(f"trusted runtime settings {path} must be a mapping")
    return data


def _probe_cache_path() -> Path:
    from garuda.config.agent_home import global_settings_path

    return global_settings_path().expanduser().parent / "cache" / "runtime-probes.json"


def _probe_cache_key(manifest) -> str | None:
    """Identity of one probe result: runtime, executable file and probe argv.

    ``None`` (do not cache) when there is no executable to identify.
    """
    import hashlib

    executable = _launch_executable(manifest)[0]
    if executable is None:
        return None
    try:
        info = os.stat(executable)
    except OSError:
        return None
    auth = manifest.auth_probe
    material = [
        manifest.runtime_id,
        os.path.realpath(executable),
        info.st_size,
        info.st_mtime_ns,
        info.st_ino,
        list(manifest.command or ()),
        list(manifest.version_args or ()),
        manifest.version_pattern,
        manifest.version_timeout_sec,
        list(auth.argv) if auth else None,
        auth.authenticated_pattern if auth else None,
        auth.unauthenticated_pattern if auth else None,
    ]
    return hashlib.sha256(json.dumps(material, default=str).encode()).hexdigest()


def _read_probe_cache(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_probe_cache(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, path)
    except OSError:
        logger.debug("Could not write the runtime probe cache %s", path, exc_info=True)


def _cache_fresh(entry: Any, now: float, ttl: float) -> bool:
    """Whether a probe-cache entry was recorded within ``ttl``; a damaged one is stale."""
    at = entry.get("at") if isinstance(entry, dict) else None
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return False
    return 0 <= now - at < ttl


def _cached_inspect(
    manifest, run: Callable[..., ProbeResult], timeout: float, ttl: float
) -> DiscoveredRuntime:
    """``_inspect`` with a short-lived cache of its *conclusions*.

    Only the derived fields of the record (availability, extracted version,
    auth/health status, capabilities, warnings) are stored — never raw probe
    output — owner-only, beside the global settings. Changing the executable
    file, its path, the probe argv or the version-probe timeout changes the key.
    A timed-out version probe is cached like any other conclusion.
    """
    import time

    key = _probe_cache_key(manifest)
    if key is None:
        return _inspect(manifest, run, timeout)
    path = _probe_cache_path()
    cache = _read_probe_cache(path)
    now = time.time()
    entry = cache.get(key)
    if _cache_fresh(entry, now, ttl):
        try:
            fields = dict(entry["record"])
            fields["auth"] = AuthStatus(fields["auth"])
            fields["health"] = HealthStatus(fields["health"])
            fields["capabilities"] = tuple(fields["capabilities"])
            fields["warnings"] = tuple(fields["warnings"])
            return DiscoveredRuntime(**fields)
        except (KeyError, TypeError, ValueError):
            pass
    record = _inspect(manifest, run, timeout)
    stored = {
        "runtime_id": record.runtime_id,
        "kind": record.kind,
        "available": record.available,
        "executable": record.executable,
        "version": record.version,
        "auth": record.auth.value,
        "health": record.health.value,
        "capabilities": list(record.capabilities),
        "warnings": list(record.warnings),
        "login_flow": record.login_flow,
        "login_instructions": record.login_instructions,
    }
    fresh = {k: v for k, v in cache.items() if _cache_fresh(v, now, ttl)}
    fresh[key] = {"at": now, "record": stored}
    _write_probe_cache(path, fresh)
    return record


def _inspect(manifest, run: Callable[..., ProbeResult], timeout: float) -> DiscoveredRuntime:
    warnings: list[str] = list(manifest.warnings)
    if (
        manifest.kind is not RuntimeKind.NATIVE
        and tuple(manifest.command or ()) != BUILTIN_COMMANDS.get(manifest.runtime_id, ())
    ):
        warnings.append(GENERIC_WARNING)
    if manifest.kind is RuntimeKind.NATIVE:
        return DiscoveredRuntime(
            runtime_id=manifest.runtime_id,
            kind=manifest.kind.value,
            available=True,
            executable=None,
            version=manifest.version,
            auth=AuthStatus.AUTHENTICATED,
            health=HealthStatus.OK,
            capabilities=tuple(sorted(manifest.capabilities.names)),
            warnings=tuple(warnings),
            login_flow=manifest.login.flow,
            login_instructions=manifest.login.instructions,
        )
    executable, managed_refusal, managed = _launch_executable(manifest)
    if executable is None:
        binary = manifest.command[0] if manifest.command else "unknown"
        setup = manifest.setup or f"Install the {manifest.runtime_id} CLI and ensure it is on PATH."
        warnings.append(managed_refusal or f"executable not found: {binary}. {setup}")
        return DiscoveredRuntime(
            runtime_id=manifest.runtime_id,
            kind=manifest.kind.value,
            available=False,
            auth=AuthStatus.UNKNOWN,
            capabilities=tuple(sorted(manifest.capabilities.names)),
            warnings=tuple(warnings),
            login_flow=manifest.login.flow,
            login_instructions=manifest.login.instructions,
        )
    version = manifest.version
    if manifest.version_args:
        version_timeout = manifest.version_timeout_sec or timeout
        version_argv = tuple(manifest.version_args)
        if managed and version_argv[0] == manifest.command[0]:
            # A managed copy reports its own version, not the PATH copy's.
            version_argv = (executable, *version_argv[1:])
        output = run(version_argv, timeout=version_timeout)
        if isinstance(output, ProbeTimedOut):
            warnings.append(
                f"version probe timed out after {version_timeout:g}s "
                f"({' '.join(manifest.version_args)}); version unknown"
            )
            output = None
        if isinstance(output, FailedProbeOutput):
            output = None
        if output is not None and manifest.version_pattern:
            match = re.search(manifest.version_pattern, output)
            version = match.group(1) if match and match.groups() else (
                match.group(0) if match else "unknown"
            )
        elif output is not None:
            version = manifest.version
        else:
            version = "unknown"
    auth = AuthStatus.UNKNOWN
    before = None
    if manifest.auth_probe is not None and run is _run_probe:
        from garuda.acp import login_refresh

        # A status command that could lose a login near expiry waits for its refresh (#1257).
        before = login_refresh.before_status(manifest.auth_probe.argv, timeout=timeout)
    if before is not None and before.logged_in:
        auth = AuthStatus.AUTHENTICATED
    elif before is not None and before.logged_in is None:
        warnings.append(f"login not checked: {before.reason}")
    elif manifest.auth_probe is not None:
        output = run(tuple(manifest.auth_probe.argv), timeout=timeout)
        if isinstance(output, ProbeTimedOut):
            output = None
        if isinstance(output, FailedProbeOutput):
            # A non-zero exit is read only for the documented logged-out answer.
            if manifest.auth_probe.unauthenticated_pattern and re.search(
                manifest.auth_probe.unauthenticated_pattern, output
            ):
                auth = AuthStatus.UNAUTHENTICATED
        elif output is not None:
            if manifest.auth_probe.authenticated_pattern and re.search(
                manifest.auth_probe.authenticated_pattern, output
            ):
                auth = AuthStatus.AUTHENTICATED
            elif manifest.auth_probe.unauthenticated_pattern and re.search(
                manifest.auth_probe.unauthenticated_pattern, output
            ):
                auth = AuthStatus.UNAUTHENTICATED
    if not managed:
        from garuda.runtime import managed_harnesses

        # A flow step's PATH copy, for `flow show`; a no-op outside a flow.
        managed_harnesses.observe(manifest.runtime_id, executable, version)
    return DiscoveredRuntime(
        runtime_id=manifest.runtime_id,
        kind=manifest.kind.value,
        available=True,
        executable=executable,
        version=version,
        auth=auth,
        health=HealthStatus.OK,
        capabilities=tuple(sorted(manifest.capabilities.names)),
        warnings=tuple(warnings),
        login_flow=manifest.login.flow,
        login_instructions=manifest.login.instructions,
    )


def health_of(discovered: DiscoveredRuntime, quota: dict[str, Any] | None = None) -> dict[str, Any]:
    """JSON-safe health record for CLI/SDK/dashboard consumers.

    Quota appears only when the harness supplied it (`None` renders unknown,
    never estimated); login opens only the manifest's user-driven flow.
    """
    return {
        "runtime_id": discovered.runtime_id,
        "kind": discovered.kind,
        "available": discovered.available,
        "executable": discovered.executable,
        "version": discovered.version,
        "auth": discovered.auth.value,
        "health": discovered.health.value,
        "capabilities": list(discovered.capabilities),
        "warnings": list(discovered.warnings),
        "login": {
            "flow": discovered.login_flow,
            "instructions": discovered.login_instructions,
        },
        "quota": dict(quota) if quota is not None else None,
    }


def builtin_manifest_dicts() -> list[dict[str, Any]]:
    """Raw JSON dicts of the shipped vendor manifests, for `parse_global_manifests`."""
    dicts = []
    for filename in BUILTIN_MANIFEST_FILES:
        from pathlib import Path

        from garuda.config_sources import read_source_text

        data = json.loads(read_source_text(Path(BUILTIN_DIR) / filename))
        if not isinstance(data, dict):
            raise ValueError(f"builtin manifest {filename} must be an object")
        dicts.append(data)
    return dicts


def adapter_for_manifest(
    manifest,
    *,
    argv_override: list[str] | None = None,
    executable: str | None = None,
    policy: dict[str, AuthorityPolicy] | None = None,
    cwd: str | None = None,
    store=None,
    approval_handler=None,
    confined_approval_handler=None,
    persist_dir: str | None = None,
    metrics=None,
    agent_definition: dict | None = None,
    extra_env: dict[str, str] | None = None,
    permission: str = "smart",
    discovered_version: str | None = None,
    session_meta: dict | None = None,
) -> AcpRuntime:
    """Build the generic adapter using the exact executable discovery accepted.

    `executable` must be the absolute path a discovery record resolved (see
    `adapter_for_discovered`); it replaces the manifest's bare command, and no
    second PATH lookup happens here, so a PATH change after discovery cannot
    substitute a different binary. Without it the factory refuses rather than
    re-resolving. ``argv_override`` is used by trusted confinement owners and
    deterministic protocol fixtures; ``extra_env`` carries the Docker CLI's
    configured context without forwarding it into the agent container.
    ``permission`` bounds a prompt no run path secured (``smart`` by default).
    `cwd` is the absolute session root sent in `session/new`;
    launch paths pass the workspace so the harness never defaults to Garuda's
    own directory. `store` binds the child and active segment to the session
    at start; `approval_handler` answers `session/request_permission` (launch
    paths pass a broker-backed one so asks are parked and audited).
    """
    argv = list(argv_override) if argv_override is not None else require_acp_argv(
        manifest, executable=executable
    )
    handshake_timeout, handshake_hint = handshake_settings(manifest.runtime_id)
    return AcpRuntime(
        argv,
        runtime_id=manifest.runtime_id,
        extra_env=extra_env,
        policy=policy,
        cwd=cwd,
        setup_hint=manifest.setup,
        store=store,
        approval_handler=approval_handler,
        confined_approval_handler=confined_approval_handler,
        persist_dir=persist_dir,
        metrics=metrics,
        agent_definition=agent_definition,
        handshake_timeout=handshake_timeout,
        handshake_hint=handshake_hint,
        permission=permission,
        declared_modes=dict(getattr(manifest, "modes", ()) or ()) or None,
        discovered_version=discovered_version,
        **({"session_meta": session_meta} if session_meta is not None else {}),
    )


def handshake_settings(runtime_id: str) -> tuple[float | None, str]:
    """The ACP startup deadline for ``runtime_id`` and how to raise it (#687).

    ``harnesses.<id>.handshake_timeout_sec`` from the user's ``garuda.yaml``
    only (a project cannot set it); ``None`` keeps the client default
    (``HANDSHAKE_TIMEOUT``). The file is validated when it is loaded, so a
    value here is in bounds. A file that cannot be read keeps the default:
    the deadline bounds a wait, it authorizes nothing, and every role or
    configuration path reports the file's own error.
    """
    from garuda.config import garuda_yaml

    path = garuda_yaml.user_path()
    hint = f"raise harnesses.{runtime_id}.handshake_timeout_sec in {path}"
    try:
        document = garuda_yaml.load_file(path)
    except Exception:
        logger.warning("Could not read %s for the ACP startup deadline; using the default",
                       path, exc_info=True)
        return None, hint
    harness = ((document or {}).get("harnesses") or {}).get(runtime_id) or {}
    value = harness.get("handshake_timeout_sec")
    return (float(value) if value is not None else None), hint


class AcpUnavailableError(Exception):
    """The ACP path cannot launch. Carries setup guidance so no fallback is silent."""

    def __init__(self, runtime_id: str, setup: str):
        super().__init__(
            f"ACP adapter {runtime_id!r} is unavailable and no non-ACP fallback "
            f"was requested: {setup}"
        )
        self.runtime_id = runtime_id
        self.setup = setup


def require_acp_argv(manifest, *, executable: str | None) -> list[str]:
    """Bind an accepted absolute executable to the manifest's launch argv.

    This is the shared production start gate: the command used for launch is
    the exact path discovery resolved, never a second bare PATH lookup.
    """
    if not manifest.command:
        raise AcpUnavailableError(manifest.runtime_id, manifest.setup or "no launch command configured")
    if not isinstance(executable, str) or not executable:
        raise AcpUnavailableError(manifest.runtime_id, manifest.setup or "executable not found")
    if not os.path.isabs(executable) or not _is_executable_file(executable):
        raise AcpUnavailableError(
            manifest.runtime_id,
            manifest.setup or "discovery did not resolve an executable file",
        )
    return [executable, *manifest.command[1:]]


def adapter_for_discovered(
    manifest,
    discovered: DiscoveredRuntime,
    *,
    policy: dict[str, AuthorityPolicy] | None = None,
    cwd: str | None = None,
    store=None,
    approval_handler=None,
    persist_dir: str | None = None,
    metrics=None,
    agent_definition: dict | None = None,
    extra_env: dict[str, str] | None = None,
    session_meta: dict | None = None,
) -> AcpRuntime:
    """Launch exactly what a discovery record accepted — the production factory.

    The record must describe this manifest and be available; its resolved
    executable is bound into the argv, so what `discover()` reported is what
    starts. ``session_meta`` is ACP ``_meta`` for ``session/new`` and
    ``session/load`` (only the separated read-only tier sends one, #1137).
    """
    if discovered.runtime_id != manifest.runtime_id:
        raise AcpUnavailableError(
            manifest.runtime_id,
            f"discovery record is for {discovered.runtime_id!r}, not this runtime",
        )
    if not discovered.available or not discovered.executable:
        detail = "; ".join(discovered.warnings) or manifest.setup or "executable not found"
        raise AcpUnavailableError(manifest.runtime_id, detail)
    return adapter_for_manifest(
        manifest,
        executable=discovered.executable,
        discovered_version=discovered.version,
        policy=policy,
        cwd=cwd,
        store=store,
        approval_handler=approval_handler,
        persist_dir=persist_dir,
        metrics=metrics,
        agent_definition=agent_definition,
        extra_env=extra_env,
        **({"session_meta": session_meta} if session_meta is not None else {}),
    )


def shared_registry(
    *,
    extra_manifests: list[dict[str, Any]] | None = None,
    project_refs: list[dict[str, Any]] | None = None,
    disabled: frozenset[str] | set[str] | None = None,
    include_builtins: bool = True,
) -> RuntimeRegistry:
    """Registry for explicit manifest/ref lists, via the one shared builder.

    A thin adapter over `garuda.agents.setup.build_runtime_catalog`, so
    shipped manifests, global overrides, advisory project refs, and
    disablement behave exactly as on the launch path. `disabled=None` reads
    the trusted global set.
    """
    from garuda.agents.setup import build_runtime_catalog

    if disabled is None:
        disabled = load_trusted_disabled()
    return build_runtime_catalog(
        global_settings={"runtimes": list(extra_manifests or [])},
        project_settings={"runtime_refs": list(project_refs or [])},
        disabled=disabled,
        include_builtins=include_builtins,
        source="shared registry project refs",
    ).registry


def discover_for_launch(registry: RuntimeRegistry, ref: str):
    """Resolve `ref` and discover exactly that manifest for a launch.

    Returns `(manifest, record)`. Resolution applies the disabled/alias gates;
    discovery runs only this runtime's declared probes, because a launch is
    about to execute it. An unavailable record refuses here with setup
    guidance, so callers can check before anything moves and later launch the
    very path this record accepted (`adapter_for_discovered`) — never a second
    PATH lookup.
    """
    resolved = registry.get(ref)
    manifest = next(m for m in registry.manifests if m.runtime_id == resolved.runtime_id)
    (record,) = [
        entry
        for entry in discover([manifest], disabled=registry.disabled_ids)
        if entry.runtime_id == manifest.runtime_id
    ]
    if not record.available or not record.executable:
        detail = "; ".join(record.warnings) or manifest.setup or "executable not found"
        raise AcpUnavailableError(manifest.runtime_id, detail)
    # Re-check the accepted path is still an executable file before anyone
    # relies on it; `require_acp_argv` is the shared start gate.
    require_acp_argv(manifest, executable=record.executable)
    return manifest, record


def adapter_for_registry(
    registry: RuntimeRegistry,
    ref: str,
    *,
    argv_override: list[str] | None = None,
    policy: dict[str, AuthorityPolicy] | None = None,
    cwd: str | None = None,
    store=None,
    approval_handler=None,
    persist_dir: str | None = None,
    metrics=None,
) -> AcpRuntime:
    """Resolve through the registry, discover that one manifest, then bind
    the executable discovery accepted (`discover_for_launch` +
    `adapter_for_discovered`).
    """
    if argv_override is not None:
        resolved = registry.get(ref)
        return adapter_for_manifest(
            resolved,
            argv_override=argv_override,
            policy=policy,
            cwd=cwd,
            store=store,
            approval_handler=approval_handler,
            persist_dir=persist_dir,
        )
    manifest, record = discover_for_launch(registry, ref)
    return adapter_for_discovered(
        manifest,
        record,
        policy=policy,
        cwd=cwd,
        store=store,
        approval_handler=approval_handler,
        persist_dir=persist_dir,
        metrics=metrics,
    )
