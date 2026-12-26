"""User-cron and opt-in macOS LaunchAgent scheduling for quota recovery checks.

The schedule lives outside any workspace.  The crontab block, the LaunchAgent,
the owner-only wrapper and the persisted enablement are the shared
:class:`garuda.runtime.user_timer.UserTimer`; this module adds what is quota
recovery's own: its names, minute 27 of every hour, and the Codex executable
recorded at ``enable``.
"""

from __future__ import annotations

import os  # noqa: F401 - the tests replace the host boundary through this module's imports
import shutil
import subprocess  # noqa: F401 - as above
import sys  # noqa: F401 - as above
from pathlib import Path

from garuda.runtime.user_timer import UserTimer


def _resolved_executable(name: str, *, required: bool) -> str | None:
    if name == "codex":
        from garuda.runtime.managed_harnesses import codex_cli_executable

        # A pinned Codex CLI (`harnesses.managed_versions`, #1056) is recorded by
        # its versioned path, so a global npm upgrade cannot change its version.
        try:
            managed = codex_cli_executable()
        except (OSError, ValueError):
            if required:
                raise
            managed = None  # disable keeps the prior recorded path, as today
        if managed is not None:
            return str(Path(managed).resolve())
    found = shutil.which(name)
    if found is None:
        if required:
            raise FileNotFoundError(f"cannot install quota recovery: {name!r} is not on PATH")
        return None
    return str(Path(found).resolve())


def _codex_required() -> bool:
    """Whether ``enable`` needs the Codex executable (#834).

    Codex quota is proved by its own CLI, so it stays required unless your user
    ``garuda.yaml`` defines roles and none of them, fallbacks included, uses
    Codex (for example Claude-only roles, whose recovery reads the reset Claude
    reported). Codex is still recorded when it is on PATH. A Codex role that
    appears later without a recorded executable blocks its continuation; it is
    never resumed unproved.
    """
    from garuda.config import garuda_yaml as gy

    try:
        doc = gy.load_file(gy.user_path())
    except gy.GarudaConfigError:
        return True
    roles = (doc or {}).get("roles") or {}
    if not roles:
        return True
    return any(candidate.get("harness") == "codex"
               for role in roles.values()
               for candidate in (role, *role.get("fallback", [])))


def _codex_executable() -> str | None:
    return _resolved_executable("codex", required=_codex_required())


class _RecoveryTimer(UserTimer):
    def facts(self) -> dict:
        return {"codex_executable": _codex_executable()}

    def facts_when_disabled(self, existing: dict) -> dict:
        codex = _resolved_executable("codex", required=False)
        if codex is None:
            prior = existing.get("codex_executable")
            codex = prior if isinstance(prior, str) and Path(prior).is_absolute() else None
        return {"codex_executable": codex}

    def no_facts(self) -> dict:
        return {"codex_executable": None}

    def path_prefix(self, facts: dict) -> str | None:
        codex = facts["codex_executable"]
        return str(Path(codex).parent) if codex else None


TIMER = _RecoveryTimer(
    title="quota recovery",
    noun="recovery",
    enable_command="garuda recovery enable",
    marker="garuda-quota-recovery",
    label="com.garuda.quota-recovery",
    cron="27 * * * *",
    launchd={"StartCalendarInterval": {"Minute": 27}},
    script="quota-recovery.sh",
    log="quota-recovery.log",
    arguments="-m garuda.interfaces.main recovery tick",
    path_env=("GARUDA_GLOBAL_SETTINGS", "GARUDA_SESSIONS_DIR", "GARUDA_LEASES_DIR",
              "GARUDA_RECOVERY_ROOT"),
)


def install(root: Path, *, backend: str = "cron") -> dict:
    """Install hourly quota recovery; cron remains the default backend."""
    return TIMER.install(root, backend=backend)


def disable(root: Path) -> dict:
    """Disable recovery before removing only Garuda's selected schedule."""
    return TIMER.disable(root)


def schedule_status(root: Path) -> dict:
    """Report persisted enablement and installation without executing a tick."""
    return TIMER.status(root)
