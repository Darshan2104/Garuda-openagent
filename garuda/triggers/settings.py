"""The ``triggers:`` block of the user's own ``settings.yaml``.

Read from the global settings file only (``GARUDA_GLOBAL_SETTINGS`` or the agent
home), with a plain read outside the configuration capture. A project file can
never create a trigger: :func:`refuse_project_block` names one that tries.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from garuda.triggers import sources

SETTINGS_KEY = "triggers"
_FIELDS = ("on", "flow", "task", "workspace", "isolation", "overlap", "daily_limit")
ISOLATION = ("shared", "worktree")
OVERLAP = ("skip", "queue_one")
DAILY_LIMIT = (1, 1000)
DEFAULT_DAILY_LIMIT = 24
MAX_TASK = 32_000
#: Lower case only, because the name is a folder and macOS ignores case.
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


class TriggerSettingsError(ValueError):
    """The user's ``triggers:`` block is refused; nothing starts from any of it."""


class ProjectBlockRefused(ValueError):
    code = "triggers.project_file"


@dataclass(frozen=True)
class Trigger:
    name: str
    source: sources.Source
    spec: object
    #: ``on.<source>`` as written, and its digest: a changed ``on`` starts afresh.
    raw: object
    on_digest: str
    flow: str
    task: str
    workspace: str
    isolation: str | None = None
    overlap: str = "skip"
    daily_limit: int = DEFAULT_DAILY_LIMIT


def valid_name(name) -> bool:
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def _text(value, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise ValueError(f"{field} is required: text of at most {limit} characters")
    return value


def _choice(raw: dict, field: str, allowed, default):
    value = raw.get(field, default)
    if value != default and value not in allowed:
        raise ValueError(f"{field} must be one of {', '.join(allowed)}")
    return value


def _parse_one(name: str, raw) -> Trigger:
    if not isinstance(raw, dict):
        raise ValueError("must be a mapping with on, flow, task and workspace")
    # YAML 1.1 reads a plain `on` key as the boolean true.
    raw = {("on" if key is True else key): value for key, value in raw.items()}
    unknown = sorted(str(key) for key in raw if key not in _FIELDS)
    if unknown:
        hint = ("; missed goes inside on.schedule" if "missed" in unknown else "")
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; use {', '.join(_FIELDS)}{hint}")
    on = raw.get("on")
    if not isinstance(on, dict) or len(on) != 1:
        raise ValueError(f"on must name one source ({', '.join(sources.names())}), "
                         'such as on: {schedule: {at: "09:00"}}')
    ((kind, options),) = on.items()
    try:
        source = sources.get(kind)
    except ValueError as exc:
        raise ValueError(f"on: {exc}") from None
    try:
        spec = source.parse(options)
    except ValueError as exc:
        raise ValueError(f"on.{kind}: {exc}") from None
    workspace = Path(_text(raw.get("workspace"), "workspace", 4096)).expanduser()
    if not workspace.is_absolute():
        raise ValueError("workspace must be an absolute path or start with ~/")
    limit = raw.get("daily_limit", DEFAULT_DAILY_LIMIT)
    if type(limit) is not int or not DAILY_LIMIT[0] <= limit <= DAILY_LIMIT[1]:
        raise ValueError(f"daily_limit must be a whole number from {DAILY_LIMIT[0]} to "
                         f"{DAILY_LIMIT[1]}")
    digest = hashlib.sha256(json.dumps(on, sort_keys=True, default=str).encode()).hexdigest()
    return Trigger(name, source, spec, options, digest,
                   flow=_text(raw.get("flow"), "flow", 200), task=_text(raw.get("task"), "task", MAX_TASK),
                   workspace=str(workspace), isolation=_choice(raw, "isolation", ISOLATION, None),
                   overlap=_choice(raw, "overlap", OVERLAP, "skip"), daily_limit=limit)


def parse(raw) -> dict[str, Trigger]:
    """Validate the whole block: one bad trigger refuses all of them."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise TriggerSettingsError("must be a mapping of trigger names")
    found = {}
    for name, value in raw.items():
        if not valid_name(name):
            raise TriggerSettingsError(f"{name!r} is not a trigger name: use lower-case letters, "
                                       "digits, - and _, at most 64")
        try:
            found[name] = _parse_one(name, value)
        except ValueError as exc:
            raise TriggerSettingsError(f"{name}: {exc}") from None
    return found


def _refuse_repeated_keys(text: str) -> None:
    """YAML keeps the last of two equal keys silently; here that would drop a trigger."""
    def walk(node, path):
        if not isinstance(node, yaml.MappingNode):
            return
        seen = set()
        for key, value in node.value:
            name = str(key.value)
            if name in seen:
                raise TriggerSettingsError(f"{'.'.join([*path, name])} is written twice")
            seen.add(name)
            walk(value, [*path, name])

    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if isinstance(root, yaml.MappingNode):
        blocks = [value for key, value in root.value if key.value == SETTINGS_KEY]
        if len(blocks) > 1:
            raise TriggerSettingsError("the file has two triggers blocks")
        for block in blocks:
            walk(block, [])


def load() -> dict[str, Trigger]:
    """The user's triggers; ``TriggerSettingsError`` when the file or block is bad."""
    from garuda.config.agent_home import global_settings_path

    path = Path(global_settings_path())
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise TriggerSettingsError(f"cannot read {path}: {exc}") from None
    try:
        data = yaml.safe_load(text)
        _refuse_repeated_keys(text)
    except TriggerSettingsError:
        raise
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise TriggerSettingsError(f"{path} is not valid YAML: {' '.join(str(exc).split())}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise TriggerSettingsError(f"{path} must be a mapping")
    return parse(data.get(SETTINGS_KEY))


def project_block(workspace) -> Path | None:
    """The project settings file in ``workspace`` that has a ``triggers:`` block."""
    from garuda.config.agent_home import _SETTINGS_FILENAMES, AGENT_HOME_DIRS, global_settings_path

    for folder in AGENT_HOME_DIRS:
        for name in _SETTINGS_FILENAMES:
            path = Path(workspace) / folder / name
            try:
                # In the home folder the "project" file is the user's own file.
                if not path.is_file() or (global_settings_path().exists()
                                          and path.samefile(global_settings_path())):
                    continue
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, yaml.YAMLError, RecursionError):
                continue  # unreadable: it creates nothing, and its own readers report it
            if isinstance(data, dict) and SETTINGS_KEY in data:
                return path
    return None


def refuse_project_block(workspace) -> None:
    path = project_block(workspace)
    if path is not None:
        from garuda.config.agent_home import global_settings_path

        raise ProjectBlockRefused(
            f"{ProjectBlockRefused.code}: {path} has a `triggers` block. A project file cannot "
            f"create a trigger; remove it there and, if you want it, write it in your own "
            f"{global_settings_path()}")
