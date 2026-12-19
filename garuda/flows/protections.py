"""The shared ``flows.protections`` switch (#1203).

Several engine protections ship behind ONE user-level setting, ``flows.protections:
true`` in the global ``settings.yaml`` (:func:`garuda.config.agent_home.global_settings_path`).

- Off by default. Absent, invalid or unreadable is off (fail closed, with one warning).
- User level only: a project ``garuda.yaml`` cannot change it.
- Recorded per flow: a new flow stores the value it started with in its meta
  (:data:`META_KEY`), only when on, so an off flow's meta is unchanged.
- A resume uses the recorded value and never reads the live settings file, so flipping
  the switch between a stop and a resume changes nothing for that flow.
- An explicit key in a flow always wins over a default the switch adds: the 30/120-minute
  silence watchdog (:func:`default_limits`, enforced on ACP steps only) and ``infra_wait``
  (:func:`infra_wait_on`, defaulted only where a process waits: not a dashboard-owned flow).
- The repeated-failure watch on ACP role steps (:func:`repeat_watch_on`): a
  ``repeat_watch`` key on the step, else on the flow, turns it off (``false``) or on
  (``true``, also without the switch).
- One automatic retry of a failed read-only plain step (:func:`default_retries`); a step
  that may edit is never retried automatically, and a mode that refuses retries gets none.
- What the switch added is recorded under :data:`APPLIED_KEY` (:func:`applied`) and shown
  by ``garuda flow show`` (:func:`show_line`).

``garuda run`` parents and queued background runs never take the switch.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

SETTING = "protections"
META_KEY = "flow_protections"
RECORD_VERSION = 1
#: The silence watchdog the switch adds to a step with no silence limit of its own (minutes).
SILENCE_MIN = 30
TOOL_SILENCE_MIN = 120
#: Automatic retries of a failed read-only plain step the switch adds.
READ_ONLY_RETRIES = 1
APPLIED_KEY = "flow_protections_applied"
_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
_MAX_IDS = 50


def parse_settings(raw) -> bool:
    """Validate the ``flows`` entry's ``protections`` key; raises ValueError when invalid."""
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
        return parse_settings(branching._read_raw())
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


def default_limits(flow: dict, step: dict, on: bool) -> dict:
    """The silence limits the switch adds; ``{}`` when off or the flow or step sets any.

    An explicit ``silence_min`` or ``tool_silence_min`` (flow or step level) wins
    entirely, and ``deadline_min`` is never defaulted. Reads the definitions only.
    """
    if not on:
        return {}
    for source in (flow, step):
        limits = source.get("limits") or {}
        if isinstance(limits, dict) and ("silence_min" in limits or "tool_silence_min" in limits):
            return {}
    return {"silence_min": SILENCE_MIN, "tool_silence_min": TOOL_SILENCE_MIN}


def infra_wait_on(flow: dict, on: bool) -> bool:
    """Whether the infra wait applies: an explicit ``infra_wait`` key decides, else ``on``."""
    if "infra_wait" in flow:
        return flow["infra_wait"] is True
    return bool(on)


def repeat_watch_on(flow: dict, step: dict, on: bool) -> bool:
    """Whether an ACP role step's turns carry the repeated-failure watch (#1206): the
    step's ``repeat_watch`` key, else the flow's, else ``on``. Reads the definitions only."""
    for source in (step, flow):
        if "repeat_watch" in source:
            return source["repeat_watch"] is True
    return bool(on)


def default_retries(step: dict, *, on: bool, read_only: bool, refused: bool) -> int:
    """The automatic retries of a plain step: an explicit ``retries`` always wins, else
    :data:`READ_ONLY_RETRIES` for a read-only step under the switch (never in a mode that
    refuses retries, never for a step that routes on its result), else 0."""
    if "retries" in step:
        return step["retries"]
    if on and read_only and not refused and "on_result" not in step:
        return READ_ONLY_RETRIES
    return 0


def applied(flow: dict, steps: list, *, read_only_ids, refused: bool, acp_ids,
            infra_wait: bool = True, watch_ids=()) -> dict:
    """What the switch (on) added to this flow; only non-empty entries. Reads only.

    ``acp_ids`` are the role steps whose plan is ACP (the only steps the silence watchdog
    covers); ``infra_wait`` says whether the infra-wait default applies to this launch;
    ``watch_ids`` are the ACP role steps whose turns the repeated-failure watch can cover
    (a step or flow ``repeat_watch`` key, not the switch, decides for its own steps)."""
    out: dict = {}
    silent = [s["id"] for s in steps if s["id"] in acp_ids and default_limits(flow, s, True)]
    if silent:
        out["silence"] = {"silence_min": SILENCE_MIN, "tool_silence_min": TOOL_SILENCE_MIN,
                          "steps": silent}
    if infra_wait and "infra_wait" not in flow:
        out["infra_wait"] = True
    retry = [s["id"] for s in steps
             if s["id"] in read_only_ids and "retries" not in s
             and default_retries(s, on=True, read_only=True, refused=refused) == READ_ONLY_RETRIES]
    if retry:
        out["read_only_retry"] = retry
    watched = [s["id"] for s in steps
               if s["id"] in watch_ids and "repeat_watch" not in s and "repeat_watch" not in flow]
    if watched:
        out["repeat_watch"] = watched
    return out


def _ids(value) -> list | None:
    if (type(value) is not list or not value or len(value) > _MAX_IDS
            or not all(type(v) is str and _ID.match(v) for v in value)):
        return None
    return value


def show_line(meta) -> str | None:
    """The ``garuda flow show`` line, or None when off or the record is malformed."""
    if not recorded(meta):
        return None
    rec = meta.get(APPLIED_KEY)
    if type(rec) is not dict or not set(rec) <= {"silence", "infra_wait", "read_only_retry",
                                                 "repeat_watch"}:
        return None
    parts = []
    if "silence" in rec:
        sil = rec["silence"]
        if (type(sil) is not dict or set(sil) != {"silence_min", "tool_silence_min", "steps"}
                or sil["silence_min"] != SILENCE_MIN or type(sil["silence_min"]) is not int
                or sil["tool_silence_min"] != TOOL_SILENCE_MIN
                or type(sil["tool_silence_min"]) is not int or _ids(sil["steps"]) is None):
            return None
        parts.append(f"silence watchdog {SILENCE_MIN}/{TOOL_SILENCE_MIN} min on ACP steps "
                     + ", ".join(sil["steps"]))
    if "infra_wait" in rec:
        if rec["infra_wait"] is not True:
            return None
        parts.append("infra_wait")
    if "read_only_retry" in rec:
        ids = _ids(rec["read_only_retry"])
        if ids is None:
            return None
        parts.append("one retry of a failed read-only step on " + ", ".join(ids))
    if "repeat_watch" in rec:
        ids = _ids(rec["repeat_watch"])
        if ids is None:
            return None
        parts.append("repeated-failure watch on ACP steps " + ", ".join(ids))
    line = "  protections: on when started (flows.protections)"
    return line + (": " + "; ".join(parts) if parts else "")
