"""The shared ``flows.protections`` switch (#1203).

Several engine protections ship behind ONE user-level setting, ``flows.protections:
true`` in the global ``settings.yaml`` (:func:`garuda.config.agent_home.global_settings_path`).

- Off by default. Absent, invalid or unreadable is off (fail closed, with one warning).
- User level only: a project ``garuda.yaml`` cannot change it.
- Recorded per flow: a new flow stores the value it started with in its meta
  (:data:`META_KEY`), only when on, so an off flow's meta is unchanged.
- A resume uses the recorded value and never reads the live settings file, so flipping
  the switch between a stop and a resume changes nothing for that flow.
- An explicit key in a flow always wins over a default the switch adds (later tasks).

``garuda run`` parents and queued background runs never take the switch.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

SETTING = "protections"
META_KEY = "flow_protections"
RECORD_VERSION = 1


def _parse(raw) -> bool:
    from garuda.config.agent_home import FLOWS_SETTING_KEYS

    if raw is None:
        return False
    if not isinstance(raw, dict):
        raise ValueError("flows must be a mapping, for example {protections: true}")
    unknown = sorted(str(k) for k in raw if k not in FLOWS_SETTING_KEYS)
    if unknown:
        known = ", ".join(sorted(FLOWS_SETTING_KEYS))
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; known keys are {known}")
    value = raw.get(SETTING, False)
    if not isinstance(value, bool):
        raise ValueError("protections must be true or false")
    return value is True


def enabled() -> bool:
    """Whether ``flows.protections`` is on. Unreadable or invalid is off."""
    from garuda.flows import branching

    try:
        return _parse(branching._read_raw())
    except Exception as exc:  # noqa: BLE001 - an invalid setting is off, never a crash
        logger.warning("flows: ignored an invalid flows.protections setting: %s", str(exc)[:200])
        return False


def record(on: bool) -> dict:
    """The meta value that records what a flow started with."""
    return {"version": RECORD_VERSION, "on": bool(on)}


def recorded(meta) -> bool:
    """True only when ``meta`` holds exactly ``{"version": 1, "on": True}``."""
    if not isinstance(meta, dict):
        return False
    value = meta.get(META_KEY)
    return (type(value) is dict and set(value) == {"version", "on"}
            and type(value["version"]) is int and value["version"] == RECORD_VERSION
            and value["on"] is True)


def applies(*, launch_kind: str, background: bool) -> bool:
    """Whether a NEW flow of this kind takes the switch: a plain flow, not a queued run."""
    return launch_kind == "flow" and not background
