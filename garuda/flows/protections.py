"""``flows.protections``: the core flow protections' shared user-level switch (#1205).

Off by default. Read only from the user-level settings file, like
``flows.branching``; a project ``garuda.yaml`` cannot change it. The value a flow
started with is recorded in its session meta (``flow_protections``) and a resume
uses the recorded value, so a setting change never alters a running flow.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping

from garuda.flows import branching

logger = logging.getLogger(__name__)

SETTING = "protections"
META_KEY = "flow_protections"


def parse_settings(value: object) -> bool:
    """``flows.protections`` from the ``flows`` value of the global settings.

    Absent means off. A non-mapping ``flows`` or a non-boolean ``protections``
    raises ``ValueError`` (``garuda doctor`` reports it as ``settings.invalid``);
    other features' keys are left to the features that read them.
    """
    if value is None:
        return False
    if not isinstance(value, Mapping):
        raise ValueError("flows must be a mapping")
    flag = value.get(SETTING, False)
    if not isinstance(flag, bool):
        raise ValueError("protections must be true or false")
    return flag


def enabled() -> bool:
    """Whether ``flows.protections`` is on. Absent, unreadable or invalid is off."""
    try:
        return parse_settings(branching._read_raw())
    except Exception as exc:  # noqa: BLE001 - an invalid setting is off, never a crash
        logger.warning("flows: ignored an invalid flows.protections setting: %s", str(exc)[:200])
        return False


def for_flow(meta) -> bool:
    """The value a flow started with: its recorded bool, else False (an older flow)."""
    value = meta.get(META_KEY) if isinstance(meta, dict) else None
    return value if type(value) is bool else False
