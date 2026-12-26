"""The minute timer behind ``garuda triggers enable``, and whether it is on."""

from __future__ import annotations

import sys
from pathlib import Path

from garuda.runtime import strict_store as ss
from garuda.runtime.user_timer import SETTINGS, UserTimer

LOG = "triggers.log"

TIMER = UserTimer(
    title="triggers",
    noun="triggers",
    enable_command="garuda triggers enable",
    marker="garuda-triggers",
    label="com.garuda.triggers",
    cron="* * * * *",
    launchd={"StartInterval": 60},
    script="triggers.sh",
    log=LOG,
    # -P: the current folder is never searched for Python modules.
    arguments="-P -m garuda.interfaces.main triggers tick",
    path_env=("GARUDA_GLOBAL_SETTINGS", "GARUDA_SESSIONS_DIR", "GARUDA_LEASES_DIR",
              "GARUDA_RECOVERY_ROOT", "GARUDA_TRIGGERS_ROOT"),
)


def default_backend() -> str:
    """A LaunchAgent on macOS, where cron has no access to the login keychain."""
    return "launchd" if sys.platform == "darwin" else "cron"


def enabled(root: Path) -> bool:
    """Whether the user turned triggers on. An unreadable setting raises: never on."""
    document = ss.read_document(Path(root) / SETTINGS, versions=(1,))
    return document is not None and document.get("enabled") is True
