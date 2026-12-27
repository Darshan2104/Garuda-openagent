"""One additive ``garuda.yaml``: roles, harnesses, flows, checks (plan task C.1, #158).

Two files, both optional, neither required for anything that works today:

- the **user** file next to ``global_settings_path()`` (normally
  ``~/.agent/garuda.yaml``) — authority ``user-config``;
- the **project** file ``garuda.yaml`` at the repository root — authority
  ``trusted-project`` (C.2 binds it to a hash-bound trust record before any
  of its commands, models or prompts are used).

Authority comes only from which file a value was read from. An ``authority``
key anywhere is rejected.

**Parsing** is safe YAML (no object tags), refuses duplicate keys, unknown
keys and out-of-range limits with the value's full path (``roles.coder.effort``),
and enforces the v1 bounds: 32 steps per flow, 16 parallel reviewers, 10 coder
retries, 100 consults per root task. A flow step cannot be a flow.
A step's ``on_result`` routes (#1054) name earlier or later step ids and
``max_hops`` is 1-10; the branch graph is validated here, and running it needs
the global ``flows.branching`` setting (:mod:`garuda.flows.branching`).
``write_policy: no-edits`` is its own field, never a permission mode, and a
parallel group cannot be ``no-edits``. A step is a ``role``, a ``parallel``
group, a ``delegate`` step (lead and worker roles, an optional citer role,
1-16 tasks per round, 1-5 rounds, at most 30 worker sessions in all), a
``signoff`` step or a ``check`` step (#1138: a command Garuda runs, no agent;
running it needs the global ``flows.check_steps`` and ``flows.branching``
settings).

**Layering** (:func:`resolve`) — package default < user < trusted project <
CLI request:

- the selected role is the CLI's, else (unless a legacy ``--runtime`` /
  ``--model`` flag was given, or ``default_role=False`` for a
  ``--resume … --as`` continuation) the nearest ``defaults.role``;
- a named role or flow replaces the whole definition below it;
- permission ceilings and consult limits intersect (the stricter wins); a
  project consult limit at or above the user's (or the built-in default) is
  ignored;
- ``check_limits`` (per check command and per check phase): the user file may
  set any value up to the maximum; a project may only lower the value it
  would get without it (``config.project_widening``);
- checks accumulate, deduplicated on run text, cwd, environment and mode;
- ``approvals.park_timeout_sec`` (how long a background step's parked approval
  waits for an answer) only lowers: a project value at or above the user's
  (or the 300 s default) is ignored;
- ``approvals.signoff_steps`` (#1053) is off unless set; a project may turn it
  off, never on (``config.project_widening``), and a flow with a ``signoff``
  step is refused while it is off (``config.signoff_disabled``);
- ``approvals.parallel_edits`` (#1136) follows the same pattern for a
  ``delegate`` step with ``mode: edit`` (``config.parallel_edits_disabled``);
- ``approvals.owned_delegate`` (#1172) is off unless set and a project may turn
  it off, never on; while it is off a checked or dashboard-started flow with a
  ``delegate`` step is refused before anything starts
  (``flow.delegate_verification_unavailable``);
- ``approvals.owned_shapes`` (#1207) is off unless set and a project may turn it
  off, never on; while it is off a checked or dashboard-started flow with step
  ``retries`` (``flow.retries_unsupported``), a parallel group
  (``flow.parallel_verification_unavailable``) or ``on_result`` routes
  (``flow.branching_unsupported``) is refused;
- ``approvals.confined_copies`` (#1183) is off unless set and a project may turn
  it off, never on; while it is on each session of an owned ``delegate`` step
  with ``mode: edit`` can write only its own copy, and a host that cannot confine
  one refuses the flow before anything starts
  (``flow.copy_confinement_unavailable``);
- ``harnesses``, ``sessions.keep_days``, ``fallback`` chains, ``consult``
  grants and a role's ``approvals.allow`` patterns (#861) are **user-only**: a
  project may keep a subset or remove them, never add
  (``config.project_widening``); so is ``harnesses.<name>.readonly_without_docker``
  (the opt-in separated read-only tier, #1137);
- a legacy settings key in a ``garuda.yaml``, a user ``max_parallel`` that
  disagrees with the legacy ``capacity`` setting (a project value may lower
  it), or a CLI runtime or model
  that contradicts the selected role is ``config.conflict``.

Every resolved leaf carries its provenance. Applying a role to a run arrives
with exact role resolution (C.3), after project trust (C.2).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from garuda.config_sources import read_source_text
from garuda.consult.limits import DEFAULTS as CONSULT_DEFAULTS
from garuda.flows.branching import MAX_HOPS
from garuda.model.config import ConfigError

VERSION = 1
MAX_STEPS = 32
MAX_PARALLEL_REVIEWERS = 16
MAX_RETRIES = 10
#: The longest ``flows.<name>.steps[].prompt`` (#980), in characters.
STEP_PROMPT_MAX = 4_000
MAX_CONSULTS = 100
#: Bounds of `harnesses.<id>.handshake_timeout_sec`, the ACP startup deadline.
MIN_HANDSHAKE_SEC = 5
MAX_HANDSHAKE_SEC = 600
PERMISSIONS = ("readonly", "smart", "auto", "yolo")  # most to least restrictive
EFFORTS = ("minimal", "low", "medium", "high")
WRITE_POLICIES = ("edits", "no-edits")
#: A step's liveness limits in minutes (#828): ``deadline_min`` up to 7 days,
#: ``silence_min`` and ``tool_silence_min`` up to one day.
STEP_LIMITS = {"deadline_min": (1, 7 * 24 * 60), "silence_min": (1, 24 * 60),
               "tool_silence_min": (1, 24 * 60)}
#: Check time limits in seconds: ``check_limits.<key>`` is (default, maximum). The
#: defaults are the bounds every check request had before they were configurable.
CHECK_LIMITS = {"timeout_sec": (900, 4 * 3600), "phase_timeout_sec": (3600, 12 * 3600)}
#: A long step's turn loop (``long_run``): whole hours and turns, with their bounds.
#: Absent keys take :data:`garuda.flows.long_step.DEFAULTS`.
LONG_RUN = {"max_hours": (1, 24), "session_turns": (1, 200), "session_hours": (1, 24),
            "max_turns": (1, 1000), "no_progress_turns": (1, 50)}
ISOLATION = ("shared", "worktree", "auto")
#: Bounds and default of `approvals.park_timeout_sec` (#834): 30 s to 24 h, 300 s.
MIN_PARK_TIMEOUT_SEC = 30
MAX_PARK_TIMEOUT_SEC = 24 * 3600
DEFAULT_PARK_TIMEOUT_SEC = 300
#: A configured flow runs in the user's checkout or in its own worktree (no ``auto``).
FLOW_ISOLATION = ("shared", "worktree")
ARTIFACTS = ("plan", "patch", "review", "findings", "notes", "summary")
#: A step's kind: exactly one of these keys.
STEP_KINDS = ("role", "parallel", "delegate", "signoff", "check", "orchestrate")
#: A ``check`` step's ``timeout_min`` (#1138): bounds and the default when unset.
CHECK_STEP_TIMEOUT_MIN = (1, 120)
CHECK_STEP_DEFAULT_TIMEOUT_MIN = 15
#: A ``signoff`` step (#1053): the artifact it shows, its wait in minutes (at most a
#: week) and the rejection rounds it sends back to the producing step.
SIGNOFF_ARTIFACTS = ("plan", "notes", "summary")
SIGNOFF_TIMEOUT_MIN = (1, 7 * 24 * 60)
SIGNOFF_MAX_ROUNDS = (0, 10)
SIGNOFF_DEFAULT_ROUNDS = 1
#: A ``delegate`` step: tasks per worker round, worker rounds, their product, defaults.
DELEGATE_MAX_WORKERS = (1, 16)
DELEGATE_MAX_ROUNDS = (1, 5)
DELEGATE_MAX_SESSIONS = 30
DELEGATE_DEFAULTS = {"max_workers": 4, "max_rounds": 2}
#: A delegate step's outputs: ``summary`` always, ``notes`` optional (the default has both).
DELEGATE_OUTPUTS = ("notes", "summary")
#: A delegate step with ``mode: edit`` (#1136): workers edit their own copies and
#: Garuda combines them. One worker round, 1 to 8 workers (3 by default), outputs
#: ``patch`` always and ``notes`` optionally (the default has both).
DELEGATE_MODES = ("edit",)
EDIT_MAX_WORKERS = (1, 8)
EDIT_DEFAULT_WORKERS = 3
EDIT_OUTPUTS = ("notes", "patch")
#: An ``orchestrate`` step (#1234): lead turns (rounds), tasks per round (at most this
#: many run at once), their defaults, the agents a step may name, and the step's
#: outputs. Every lead turn (``max_rounds + 1``, the last a final summary) may take
#: one retry session, so ``2 * (max_rounds + 1) + max_parallel * max_rounds`` is at
#: most :data:`DELEGATE_MAX_SESSIONS`.
ORCHESTRATE_MAX_ROUNDS = (1, 5)
ORCHESTRATE_MAX_PARALLEL = (1, 6)
ORCHESTRATE_DEFAULTS = {"max_rounds": 3, "max_parallel": 3}
ORCHESTRATE_MAX_AGENTS = 16
ORCHESTRATE_OUTPUTS = ("summary",)
#: Keys that belong to ``settings.yaml``; in a ``garuda.yaml`` they conflict.
LEGACY_KEYS = ("runtimes", "disabled_runtimes", "runtime_refs", "routing", "models",
               "model_bindings", "model_bindings_default", "model_binding", "collection",
               "capacity", "agents", "hooks", "load_project_tools", "trust_project_hooks",
               "mcp_merge", "browser", "notify", "publish", "follow", "triggers")

USER, PROJECT, CLI, PACKAGE = "user-config", "trusted-project", "user-request", "package-default"


class GarudaConfigError(ConfigError):
    """A refused configuration. ``code`` is stable; ``path`` names the value."""

    def __init__(self, code: str, path: str, message: str):
        super().__init__(f"{code}: {path or '(file)'}: {message}")
        self.code = code
        self.path = path


def _fail(path: str, message: str, code: str = "config.invalid"):
    raise GarudaConfigError(code, path, message)


# --- parsing ---------------------------------------------------------------------


def _mapping(value, path, allowed: tuple[str, ...]) -> dict:
    if not isinstance(value, dict):
        _fail(path, "must be a mapping")
    for key in value:
        if not isinstance(key, str):
            _fail(path, f"keys must be strings, got {key!r}")
        if key == "authority":
            _fail(f"{path}.{key}".lstrip("."), "authority comes from the file, never a key")
        if key not in allowed:
            _fail(f"{path}.{key}".lstrip("."), f"unknown key (allowed: {', '.join(allowed)})")
    return value


def _named(data: dict, key: str) -> dict:
    """A section whose keys are names the user chooses, so any name is allowed."""
    value = data[key]
    return _mapping(value, key, tuple(value) if isinstance(value, dict) else ())


def _str(value, path) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail(path, "must be a non-empty string")
    return value


#: The longest name (role, step id, ...) ``_name`` accepts.
NAME_MAX = 48


def _name(value, path) -> str:
    import re

    value = _str(value, path)
    if not re.fullmatch(rf"[a-z0-9][a-z0-9_-]{{0,{NAME_MAX - 1}}}", value):
        _fail(path, f"{value!r} is not a name (lowercase letters, digits, '-', '_')")
    return value


def _int(value, path, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        _fail(path, f"must be an integer from {lo} to {hi}")
    return value


def _bool(value, path) -> bool:
    if not isinstance(value, bool):
        _fail(path, "must be true or false")
    return value


def _choice(value, path, choices) -> str:
    if value not in choices:
        _fail(path, f"must be one of {', '.join(choices)}")
    return value


def _names(value, path) -> list[str]:
    if not isinstance(value, list):
        _fail(path, "must be a list")
    out = [_name(v, f"{path}[{i}]") for i, v in enumerate(value)]
    if len(set(out)) != len(out):
        _fail(path, "has duplicates")
    return out


def _strs(value, path) -> list[str]:
    if not isinstance(value, list):
        _fail(path, "must be a list")
    return [_str(v, f"{path}[{i}]") for i, v in enumerate(value)]


def _confinement(value, path) -> dict:
    data = _mapping(value, path, ("image", "command", "mounts"))
    out: dict[str, Any] = {"image": _str(data.get("image"), f"{path}.image")}
    if "command" in data:
        out["command"] = _strs(data["command"], f"{path}.command")
    if "mounts" in data:
        mounts = _strs(data["mounts"], f"{path}.mounts")
        for i, mount in enumerate(mounts):
            if not mount.startswith("/"):
                _fail(f"{path}.mounts[{i}]", "must be an absolute path (mounted read-only)")
        out["mounts"] = mounts
    return out


def _harness(value, path) -> dict:
    # An empty entry (``claude:``) means no options; any other non-mapping refuses.
    data = _mapping({} if value is None else value, path, ("allowed_models", "max_parallel", "confinement",
                                        "handshake_timeout_sec", "readonly_without_docker"))
    out: dict[str, Any] = {}
    if "confinement" in data:
        out["confinement"] = _confinement(data["confinement"], f"{path}.confinement")
    if "readonly_without_docker" in data:
        # The opt-in separated tier for read-only steps without an image (#1137).
        out["readonly_without_docker"] = _choice(data["readonly_without_docker"],
                                                 f"{path}.readonly_without_docker", ("copy",))
    if "allowed_models" in data:
        out["allowed_models"] = _strs(data["allowed_models"], f"{path}.allowed_models")
    if "max_parallel" in data:
        out["max_parallel"] = _int(data["max_parallel"], f"{path}.max_parallel", 1, 64)
    if "handshake_timeout_sec" in data:
        out["handshake_timeout_sec"] = _int(data["handshake_timeout_sec"],
                                            f"{path}.handshake_timeout_sec",
                                            MIN_HANDSHAKE_SEC, MAX_HANDSHAKE_SEC)
    return out


def _candidate(value, path) -> dict:
    data = _mapping(value, path, ("harness", "model_id"))
    out = {"harness": _name(data.get("harness"), f"{path}.harness")}
    if "model_id" in data:
        out["model_id"] = _str(data["model_id"], f"{path}.model_id")
    return out


def _role(value, path) -> dict:
    data = _mapping(value, path, ("harness", "model_id", "effort", "permissions", "write_policy",
                                  "profile", "agent", "fallback", "consult", "description",
                                  "harness_mode", "approvals"))
    out: dict[str, Any] = {"harness": _name(data.get("harness"), f"{path}.harness")}
    if "model_id" in data:
        out["model_id"] = _str(data["model_id"], f"{path}.model_id")
    if "effort" in data:
        out["effort"] = _choice(data["effort"], f"{path}.effort", EFFORTS)
    if "permissions" in data:
        out["permissions"] = _choice(data["permissions"], f"{path}.permissions", PERMISSIONS)
    if "write_policy" in data:
        out["write_policy"] = _choice(data["write_policy"], f"{path}.write_policy",
                                      WRITE_POLICIES)
    if "profile" in data:
        out["profile"] = _name(data["profile"], f"{path}.profile")
    if "agent" in data:  # the agent definition the role runs under (H.10); same field as `profile`
        agent = _name(data["agent"], f"{path}.agent")
        if "profile" in out and out["profile"] != agent:
            _fail(f"{path}.agent", f"conflicts with {path}.profile; name one agent",
                  code="config.conflict")
        out["profile"] = agent
    if "description" in data:
        out["description"] = _str(data["description"], f"{path}.description")
    if "harness_mode" in data:  # the harness's own permission mode, checked per harness
        out["harness_mode"] = _str(data["harness_mode"], f"{path}.harness_mode")
    if "fallback" in data:
        if not isinstance(data["fallback"], list):
            _fail(f"{path}.fallback", "must be a list")
        out["fallback"] = [_candidate(c, f"{path}.fallback[{i}]")
                           for i, c in enumerate(data["fallback"])]
    if "consult" in data:
        out["consult"] = _names(data["consult"], f"{path}.consult")
    if "approvals" in data:
        out["approvals"] = _role_approvals(data["approvals"], f"{path}.approvals")
    return out


def _role_approvals(value, path) -> dict:
    """A role's ``approvals``: ``allow``, the shell-command patterns an unattended
    flow step of the role may run without a person (#861; see
    :mod:`garuda.acp.allow_list`). An empty list allows nothing."""
    from garuda.acp.allow_list import MAX_PATTERNS, normalize, pattern_problem

    data = _mapping(value, path, ("allow",))
    if "allow" not in data:
        _fail(f"{path}.allow", "is required (a list of command patterns; [] for none)")
    allow = data["allow"]
    if not isinstance(allow, list):
        _fail(f"{path}.allow", "must be a list")
    if len(allow) > MAX_PATTERNS:
        _fail(f"{path}.allow", f"may hold at most {MAX_PATTERNS} patterns")
    seen: set[str] = set()
    for i, pattern in enumerate(allow):
        _str(pattern, f"{path}.allow[{i}]")
        problem = pattern_problem(pattern)
        if problem is not None:
            _fail(f"{path}.allow[{i}]", problem)
        if normalize(pattern) in seen:
            _fail(f"{path}.allow[{i}]", "is a duplicate")
        seen.add(normalize(pattern))
    return {"allow": list(allow)}


def _artifacts(value, path) -> list[str]:
    if not isinstance(value, list):
        _fail(path, "must be a list")
    return [_choice(v, f"{path}[{i}]", ARTIFACTS) for i, v in enumerate(value)]


def _input(value, path) -> str | dict:
    """One ``inputs`` entry: a type, or ``{type: T, from: STEP}`` (#817).

    A plain type stays the plain string it always was, so the normalized
    definition (and its digest) of a flow without the mapping form is
    unchanged. ``from`` is a step id, or ``GROUP:ROLE`` for one member of a
    parallel group (the same ``:`` naming as the member's launch id).
    """
    if not isinstance(value, dict):
        return _choice(value, path, ARTIFACTS)
    data = _mapping(value, path, ("type", "from"))
    if "type" not in data:
        _fail(f"{path}.type", "is required")
    if "from" not in data:
        _fail(f"{path}.from", "is required (a plain type takes the latest earlier producer)")
    kind = _choice(data["type"], f"{path}.type", ARTIFACTS)
    source = _str(data["from"], f"{path}.from")
    step, _, member = source.partition(":")
    _name(step, f"{path}.from")
    if ":" in source:
        _name(member, f"{path}.from")
    return {"type": kind, "from": source}


def input_source(entry: str | dict) -> tuple[str, str | None, str | None]:
    """``(type, step, member)`` of an ``inputs`` entry; step is None for a plain type."""
    if isinstance(entry, str):
        return entry, None, None
    step, _, member = entry["from"].partition(":")
    return entry["type"], step, member or None


def _inputs(value, path) -> list:
    if not isinstance(value, list):
        _fail(path, "must be a list")
    return [_input(v, f"{path}[{i}]") for i, v in enumerate(value)]


def _step(value, path) -> dict:
    if isinstance(value, dict) and "flow" in value:
        _fail(f"{path}.flow", "a step cannot be a flow (nested flows are not supported)")
    data = _mapping(value, path, ("id", "role", "parallel", "delegate", "signoff", "check",
                                  "orchestrate", "write_policy", "inputs", "outputs", "retries",
                                  "review", "limits", "long_run", "prompt", "on_result",
                                  "max_hops", "requirements_gate", "repeat_watch"))
    out: dict[str, Any] = {}
    if "id" in data:
        out["id"] = _name(data["id"], f"{path}.id")
    if "requirements_gate" in data and "parallel" not in data:
        _fail(f"{path}.requirements_gate", "only a parallel group takes requirements_gate: it "
              "gates on the requirement ledgers the group's members write (#1174)")
    if sum(key in data for key in STEP_KINDS) != 1:
        _fail(path, "a step has exactly one of role, parallel, delegate, signoff, check or "
              "orchestrate" if "orchestrate" in data else
              "a step has exactly one of role, parallel, delegate, signoff or check"
              if "check" in data else
              "a step has exactly one of role, parallel, delegate or signoff"
              if "signoff" in data else
              "a step has exactly one of role or parallel" if "delegate" not in data
              else "a step has exactly one of role, parallel or delegate")
    if "delegate" in data:
        return _delegate_step(data, out, path)
    if "orchestrate" in data:
        return _orchestrate_step(data, out, path)
    if "signoff" in data:
        return _signoff_step(data, out, path)
    if "check" in data:
        return _check_step(data, out, path)
    if "role" in data:
        out["role"] = _name(data["role"], f"{path}.role")
    else:
        group = data["parallel"]
        if not isinstance(group, list) or not group:
            _fail(f"{path}.parallel", "must be a non-empty list of roles")
        if len(group) > MAX_PARALLEL_REVIEWERS:
            _fail(f"{path}.parallel", f"at most {MAX_PARALLEL_REVIEWERS} parallel reviewers")
        out["parallel"] = _names(group, f"{path}.parallel")
    if "write_policy" in data:
        out["write_policy"] = _choice(data["write_policy"], f"{path}.write_policy",
                                      WRITE_POLICIES)
        if "parallel" in out and out["write_policy"] == "no-edits":
            _fail(f"{path}.write_policy", "a parallel group cannot be no-edits")
    if "inputs" in data:
        out["inputs"] = _inputs(data["inputs"], f"{path}.inputs")
    if "outputs" in data:
        out["outputs"] = _artifacts(data["outputs"], f"{path}.outputs")
    if "retries" in data:
        out["retries"] = _int(data["retries"], f"{path}.retries", 0, MAX_RETRIES)
    if "on_result" in data:
        # Only when written, so a flow without it keeps its definition digest (#1054).
        if "parallel" in out:
            _fail(f"{path}.on_result", "a parallel group cannot route")
        routes = data["on_result"]
        if not isinstance(routes, dict) or not routes:
            _fail(f"{path}.on_result", "must be a non-empty mapping of result to step id")
        out["on_result"] = {_str(k, f"{path}.on_result"): _name(v, f"{path}.on_result.{k}")
                            for k, v in routes.items()}
    if "max_hops" in data:
        out["max_hops"] = _int(data["max_hops"], f"{path}.max_hops", 1, MAX_HOPS)
    if "limits" in data:
        out["limits"] = _limits(data["limits"], f"{path}.limits")
    if "long_run" in data:
        if "parallel" in out:
            _fail(f"{path}.long_run", "a parallel group cannot run long; give a single role step "
                  "long_run")
        out["long_run"] = _long_run(data["long_run"], f"{path}.long_run")
    if "prompt" in data:
        if "parallel" in out:
            _fail(f"{path}.prompt", "a parallel group cannot have a prompt; give each member "
                  "its own role step, or put shared instructions in the task")
        out["prompt"] = step_prompt(data["prompt"], f"{path}.prompt")
    if "review" in data:
        out["review"] = _review(data["review"], f"{path}.review")
    if "repeat_watch" in data:
        # Only when written, so a flow without it keeps its definition digest (#1206).
        if "parallel" in out:
            _fail(f"{path}.repeat_watch", "a parallel group cannot set repeat_watch; only a "
                  "role step's harness turn is watched")
        out["repeat_watch"] = _bool(data["repeat_watch"], f"{path}.repeat_watch")
    if "requirements_gate" in data:
        # Only when written, so a group without it keeps its definition digest (#1174).
        gate = data["requirements_gate"]
        if not isinstance(gate, bool):
            _fail(f"{path}.requirements_gate", "must be true or false")
        if gate and not set(out.get("outputs", [])) & {"review", "findings"}:
            _fail(f"{path}.requirements_gate", "the gate reads the members' requirement "
                  "ledgers, which only a review or findings output carries; add one to outputs")
        read = {input_source(e)[0] for e in out.get("inputs", [])}
        if gate and "plan" not in read:
            _fail(f"{path}.requirements_gate", "the gate needs the group to read a plan "
                  "(inputs: [plan]) whose requirements are numbered R1, R2, ...: without one, "
                  "each reviewer picks its own ids and the same id may name different "
                  "requirements, so an unmet row could be a numbering mismatch")
        bound = sorted(read & {"patch", "review", "findings"})
        if gate and bound:
            # artifacts.WORKSPACE_BOUND: after a fix, a resumed group would refuse them as stale.
            _fail(f"{path}.requirements_gate", f"a gated group reviews the workspace itself; it "
                  f"reads {', '.join(bound)} from an earlier step, which a resume after you fix "
                  "the workspace refuses as stale (flow.input_stale)")
        out["requirements_gate"] = gate
    return out


def _review(value, path: str) -> dict:
    """A step's ``review`` mapping (a role step's, an editing delegate step's or an
    orchestrate step's)."""
    review = _mapping(value, path,
                      ("by", "max_rounds", "independent", "gate", "verify_reported_model"))
    out = {"by": _name(review.get("by"), f"{path}.by")}
    if "max_rounds" in review:
        out["max_rounds"] = _int(review["max_rounds"], f"{path}.max_rounds", 0, MAX_RETRIES)
    if "independent" in review:
        if not isinstance(review["independent"], bool):
            _fail(f"{path}.independent", "must be true or false")
        out["independent"] = review["independent"]
    if "gate" in review:
        # strict (the default) derives severity from what a finding says (#988).
        if review["gate"] not in ("strict", "labels"):
            _fail(f"{path}.gate", "must be strict or labels")
        out["gate"] = review["gate"]
    if "verify_reported_model" in review:
        # off by default: reported models are recorded but only decide when on (#1049)
        if not isinstance(review["verify_reported_model"], bool):
            _fail(f"{path}.verify_reported_model", "must be true or false")
        out["verify_reported_model"] = review["verify_reported_model"]
    return out


def _delegate_step(data: dict, out: dict, path: str) -> dict:
    """A ``delegate`` step: a lead role writes tasks, one worker session runs per task.

    ``delegate`` is ``{lead, worker, citer, max_workers, max_rounds}`` (both counts
    are filled with their defaults, so the normalized step always carries them;
    the optional ``citer`` role is carried only when set, so a definition without
    one keeps its digest).
    ``outputs`` defaults to ``[notes, summary]`` and may only drop ``notes``;
    ``inputs``, ``prompt`` and ``limits`` are allowed; ``write_policy``,
    ``review``, ``retries``, ``long_run``, ``on_result``, ``max_hops`` and
    ``repeat_watch`` are refused.

    ``mode: edit`` (#1136) is stored only when written, so every other definition
    keeps its digest: ``max_workers`` 1 to 8 (default 3), one worker round
    (``delegate.max_rounds`` other than 1 refused), no ``citer``, and ``outputs``
    of ``patch`` and optionally ``notes`` (default both). Only that mode may set
    ``review`` (review rounds, ``review.max_rounds``; each reruns the whole step).
    """
    spec = data["delegate"]
    edit = isinstance(spec, dict) and "mode" in spec
    for key in ("write_policy", "review", "retries", "long_run", "on_result", "max_hops",
                "repeat_watch"):
        if key in data and not (edit and key == "review"):
            _fail(f"{path}.{key}", f"a delegate step cannot set {key}"
                  + (" (only a delegate step with mode: edit can be reviewed)"
                     if key == "review" else ""))
    spec = _mapping(data["delegate"], f"{path}.delegate",
                    ("mode", "lead", "worker", "citer", "max_workers", "max_rounds"))
    for key in ("lead", "worker"):
        if key not in spec:
            _fail(f"{path}.delegate.{key}", "is required (a role name)")
    if "mode" in spec:
        return _edit_delegate_step(data, spec, out, path)
    settings = {"lead": _name(spec.get("lead"), f"{path}.delegate.lead"),
                "worker": _name(spec.get("worker"), f"{path}.delegate.worker"),
                "max_workers": _int(spec.get("max_workers", DELEGATE_DEFAULTS["max_workers"]),
                                    f"{path}.delegate.max_workers", *DELEGATE_MAX_WORKERS),
                "max_rounds": _int(spec.get("max_rounds", DELEGATE_DEFAULTS["max_rounds"]),
                                   f"{path}.delegate.max_rounds", *DELEGATE_MAX_ROUNDS)}
    if settings["max_workers"] * settings["max_rounds"] > DELEGATE_MAX_SESSIONS:
        _fail(f"{path}.delegate", f"max_workers x max_rounds must be at most "
              f"{DELEGATE_MAX_SESSIONS} (this one is "
              f"{settings['max_workers'] * settings['max_rounds']})")
    if "citer" in spec:
        settings["citer"] = _name(spec.get("citer"), f"{path}.delegate.citer")
    out["delegate"] = settings
    if "inputs" in data:
        out["inputs"] = _inputs(data["inputs"], f"{path}.inputs")
    outputs = (_artifacts(data["outputs"], f"{path}.outputs") if "outputs" in data
               else list(DELEGATE_OUTPUTS))
    if "summary" not in outputs or not set(outputs) <= set(DELEGATE_OUTPUTS) \
            or len(set(outputs)) != len(outputs):
        _fail(f"{path}.outputs", "a delegate step outputs summary and, optionally, notes")
    out["outputs"] = outputs
    if "limits" in data:
        out["limits"] = _limits(data["limits"], f"{path}.limits")
    if "prompt" in data:
        out["prompt"] = step_prompt(data["prompt"], f"{path}.prompt")
    return out


def _edit_delegate_step(data: dict, spec: dict, out: dict, path: str) -> dict:
    """A ``delegate`` step with ``mode: edit`` (#1136): see :func:`_delegate_step`."""
    if spec["mode"] not in DELEGATE_MODES:
        _fail(f"{path}.delegate.mode", "must be edit (leave mode out for a research step)")
    if "citer" in spec:
        _fail(f"{path}.delegate.citer", "a delegate step with mode: edit has no citer")
    if "max_rounds" in spec and (type(spec["max_rounds"]) is not int or spec["max_rounds"] != 1):
        _fail(f"{path}.delegate.max_rounds", "a delegate step with mode: edit runs one round of "
              "workers; leave delegate.max_rounds out or set it to 1 (review rounds are "
              "review.max_rounds)")
    out["delegate"] = {
        "mode": spec["mode"],
        "lead": _name(spec.get("lead"), f"{path}.delegate.lead"),
        "worker": _name(spec.get("worker"), f"{path}.delegate.worker"),
        "max_workers": _int(spec.get("max_workers", EDIT_DEFAULT_WORKERS),
                            f"{path}.delegate.max_workers", *EDIT_MAX_WORKERS),
        "max_rounds": 1}
    if "inputs" in data:
        out["inputs"] = _inputs(data["inputs"], f"{path}.inputs")
    outputs = (_artifacts(data["outputs"], f"{path}.outputs") if "outputs" in data
               else list(EDIT_OUTPUTS))
    if "patch" not in outputs or not set(outputs) <= set(EDIT_OUTPUTS) \
            or len(set(outputs)) != len(outputs):
        _fail(f"{path}.outputs", "a delegate step with mode: edit outputs patch and, "
              "optionally, notes")
    out["outputs"] = outputs
    if "limits" in data:
        out["limits"] = _limits(data["limits"], f"{path}.limits")
    if "prompt" in data:
        out["prompt"] = step_prompt(data["prompt"], f"{path}.prompt")
    if "review" in data:
        out["review"] = _review(data["review"], f"{path}.review")
    return out


def is_edit_delegate(step: dict) -> bool:
    """Whether ``step`` is a ``delegate`` step with ``mode: edit`` (#1136)."""
    return isinstance(step.get("delegate"), dict) and step["delegate"].get("mode") == "edit"


#: Step keys an ``orchestrate`` step refuses, with why.
_ORCHESTRATE_REFUSED = {
    "write_policy": "its lead and agents run with their own roles' permissions",
    "retries": "a failed orchestrate step is never retried automatically yet",
    "long_run": "its sessions are bounded by max_rounds and max_parallel",
    "on_result": "an orchestrate step cannot route on its result yet",
    "max_hops": "an orchestrate step cannot route on its result yet",
    "repeat_watch": "only a role step's harness turn is watched",
}


def _orchestrate_step(data: dict, out: dict, path: str) -> dict:
    """An ``orchestrate`` step (#1234): a lead role splits the task across named agents.

    ``orchestrate`` is ``{lead, agents, max_rounds, max_parallel}``. ``agents`` maps
    an agent's name to its prompt (the name is then its role) or to ``{role,
    prompt, web}`` (``role`` defaults to the name, ``web`` to false), so two agents
    may share a role with different prompts. The lead's role may also back an
    agent: each is its own session. The normalized step always carries both
    counts and every agent as ``{role, prompt, web}``. Prompts follow the rules of
    a step's ``prompt`` (:func:`step_prompt`, at most :data:`STEP_PROMPT_MAX`
    characters). The possible sessions (every lead turn with its retry, and
    ``max_parallel`` tasks per round) are at most :data:`DELEGATE_MAX_SESSIONS`.

    ``outputs`` is ``[summary]`` (the default); ``inputs``, ``prompt``, ``limits``
    and ``review`` (#1240; each review round runs the step again on top of the
    applied work) are allowed; every other step key is refused. Whether the roles
    exist and can run here is checked with the whole configuration
    (:func:`_check_resolved`), and the user-level switch ``flows.orchestrate`` too.
    """
    for key, why in _ORCHESTRATE_REFUSED.items():
        if key in data:
            _fail(f"{path}.{key}", f"an orchestrate step cannot set {key}: {why}")
    at = f"{path}.orchestrate"
    spec = _mapping(data["orchestrate"], at, ("lead", "agents", "max_rounds", "max_parallel"))
    for key in ("lead", "agents"):
        if key not in spec:
            _fail(f"{at}.{key}", "is required" + (" (a role name)" if key == "lead" else
                                                  " (a mapping of agent name to its prompt)"))
    agents = spec["agents"]
    if not isinstance(agents, dict) or not agents:
        _fail(f"{at}.agents", "must be a non-empty mapping of agent name to its prompt or to "
              "{role, prompt, web}")
    if len(agents) > ORCHESTRATE_MAX_AGENTS:
        _fail(f"{at}.agents", f"at most {ORCHESTRATE_MAX_AGENTS} agents")
    settings: dict[str, Any] = {
        "lead": _name(spec["lead"], f"{at}.lead"),
        "agents": {},
        "max_rounds": _int(spec.get("max_rounds", ORCHESTRATE_DEFAULTS["max_rounds"]),
                           f"{at}.max_rounds", *ORCHESTRATE_MAX_ROUNDS),
        "max_parallel": _int(spec.get("max_parallel", ORCHESTRATE_DEFAULTS["max_parallel"]),
                             f"{at}.max_parallel", *ORCHESTRATE_MAX_PARALLEL)}
    for name, value in agents.items():
        where = f"{at}.agents.{name}"
        name = _name(name, f"{at}.agents")
        if isinstance(value, str):
            settings["agents"][name] = {"role": name, "prompt": step_prompt(value, where),
                                        "web": False}
            continue
        agent = _mapping(value, where, ("role", "prompt", "web"))
        if "prompt" not in agent:
            _fail(f"{where}.prompt", "is required (what this agent does)")
        web = agent.get("web", False)
        if not isinstance(web, bool):
            _fail(f"{where}.web", "must be true or false")
        settings["agents"][name] = {
            "role": _name(agent["role"], f"{where}.role") if "role" in agent else name,
            "prompt": step_prompt(agent["prompt"], f"{where}.prompt"), "web": web}
    rounds, tasks = settings["max_rounds"], settings["max_parallel"]
    sessions = 2 * (rounds + 1) + tasks * rounds
    if sessions > DELEGATE_MAX_SESSIONS:
        _fail(at, f"at most {DELEGATE_MAX_SESSIONS} sessions: 2 x (max_rounds + 1) lead turns "
              f"with their retries plus max_parallel x max_rounds tasks is {sessions} here "
              f"(max_rounds {rounds}, max_parallel {tasks}); lower one of them")
    out["orchestrate"] = settings
    if "inputs" in data:
        out["inputs"] = _inputs(data["inputs"], f"{path}.inputs")
    outputs = (_artifacts(data["outputs"], f"{path}.outputs") if "outputs" in data
               else list(ORCHESTRATE_OUTPUTS))
    if outputs != list(ORCHESTRATE_OUTPUTS):
        _fail(f"{path}.outputs", "an orchestrate step outputs summary (the lead's final answer); "
              "its file changes land in the workspace")
    out["outputs"] = outputs
    if "limits" in data:
        out["limits"] = _limits(data["limits"], f"{path}.limits")
    if "prompt" in data:
        out["prompt"] = step_prompt(data["prompt"], f"{path}.prompt")
    if "review" in data:
        out["review"] = _review(data["review"], f"{path}.review")
    return out


def is_orchestrate(step: dict) -> bool:
    """Whether ``step`` is an ``orchestrate`` step (#1234)."""
    return isinstance(step.get("orchestrate"), dict)


def _signoff_step(data: dict, out: dict, path: str) -> dict:
    """A ``signoff`` step (#1053): the flow waits for a person to approve an artifact.

    ``signoff`` is ``{artifact, timeout_min?, max_rounds?}``; only the keys
    written are stored, so the definition digest covers exactly what was asked
    for. It launches no agent, so every other step key is refused.
    """
    for key in data:
        if key not in ("id", "signoff"):
            _fail(f"{path}.{key}", f"a signoff step cannot set {key}")
    spec = _mapping(data["signoff"], f"{path}.signoff", ("artifact", "timeout_min", "max_rounds"))
    if "artifact" not in spec:
        _fail(f"{path}.signoff.artifact", "is required (the artifact to show)")
    if spec["artifact"] in _workspace_bound():
        _fail(f"{path}.signoff.artifact",
              f"a {spec['artifact']} describes the workspace, which can change after the "
              "sign-off; sign off on one of " + ", ".join(SIGNOFF_ARTIFACTS))
    settings = {"artifact": _choice(spec["artifact"], f"{path}.signoff.artifact",
                                    SIGNOFF_ARTIFACTS)}
    if "timeout_min" in spec:
        settings["timeout_min"] = _int(spec["timeout_min"], f"{path}.signoff.timeout_min",
                                       *SIGNOFF_TIMEOUT_MIN)
    if "max_rounds" in spec:
        settings["max_rounds"] = _int(spec["max_rounds"], f"{path}.signoff.max_rounds",
                                      *SIGNOFF_MAX_ROUNDS)
    out["signoff"] = settings
    return out


def _check_step(data: dict, out: dict, path: str) -> dict:
    """A ``check`` step (#1138): Garuda runs a command and launches no agent.

    ``check`` takes what a ``checks:`` entry takes plus ``timeout_min``; only
    the keys written are stored, so the definition digest covers exactly what
    was asked for. ``mode: docker`` is refused in this version. The step may set
    ``outputs: [findings]`` (Garuda's record of the run), ``on_result`` and
    ``max_hops``; every other step key is refused.
    """
    for key in data:
        if key not in ("id", "check", "outputs", "on_result", "max_hops"):
            _fail(f"{path}.{key}", f"a check step cannot set {key}")
    spec = data["check"]
    timeout = None
    if isinstance(spec, dict) and "timeout_min" in spec:
        timeout = _int(spec["timeout_min"], f"{path}.check.timeout_min", *CHECK_STEP_TIMEOUT_MIN)
        spec = {k: v for k, v in spec.items() if k != "timeout_min"}
    settings = _check(spec, f"{path}.check")
    if settings.get("mode") == "docker":
        _fail(f"{path}.check.mode", "a check step runs on the host; mode: docker is not "
              "supported in a check step yet")
    if timeout is not None:
        settings["timeout_min"] = timeout
    out["check"] = settings
    if "outputs" in data:
        outputs = _artifacts(data["outputs"], f"{path}.outputs")
        if outputs != ["findings"]:
            _fail(f"{path}.outputs", "a check step outputs only findings (Garuda's record of "
                  "the command's run)")
        out["outputs"] = outputs
    if "on_result" in data:
        routes = data["on_result"]
        if not isinstance(routes, dict) or not routes:
            _fail(f"{path}.on_result", "must be a non-empty mapping of result to step id")
        out["on_result"] = {_str(k, f"{path}.on_result"): _name(v, f"{path}.on_result.{k}")
                            for k, v in routes.items()}
    if "max_hops" in data:
        out["max_hops"] = _int(data["max_hops"], f"{path}.max_hops", 1, MAX_HOPS)
    return out


def _workspace_bound() -> tuple[str, ...]:
    from garuda.flows.artifacts import WORKSPACE_BOUND

    return WORKSPACE_BOUND


def validate_flow_signoffs(steps: list[dict], *, path: str) -> None:
    """A ``signoff`` step shows the artifact of the plain role step just before it (#1053).

    That step is the one a rejection note is sent back to, so it must be a
    single role step (not parallel, delegate, reviewed or another sign-off)
    that declares the artifact. A sign-off is never the first step.
    """
    for i, step in enumerate(steps):
        if "signoff" not in step:
            continue
        at = f"{path}[{i}].signoff"
        if i == 0:
            _fail(at, "a signoff step cannot be the first step; it signs off on the step "
                  "before it")
        producer = steps[i - 1]
        if "role" not in producer or producer.get("review") or producer.get("long_run"):
            _fail(at, f"step {producer['id']!r} before it must be a plain role step (not "
                  "parallel, delegate, reviewed, long-running or another signoff)")
        kind = step["signoff"]["artifact"]
        if kind not in producer.get("outputs", []):
            _fail(f"{at}.artifact", f"step {producer['id']!r} before it does not output a {kind}")


def signoff_producer(steps: list[dict], step: dict) -> dict:
    """The step whose artifact a ``signoff`` step shows: the one just before it."""
    return steps[step["index"] - 1]


def step_roles(step: dict) -> list[str]:
    """Every role a step names: its role, its parallel members, a delegate step's
    lead, worker and citer, an orchestrate step's lead and agent roles, and its reviewer;
    in that order, without repeats."""
    names = [step.get("role"), *step.get("parallel", []),
             *((step.get("delegate") or {}).get(key) for key in ("lead", "worker", "citer")),
             *(_orchestrate_roles(step) if "orchestrate" in step else ()),
             (step.get("review") or {}).get("by")]
    out: list[str] = []
    for name in names:
        if name and name not in out:
            out.append(name)
    return out


def _orchestrate_roles(step: dict) -> list[str]:
    from garuda.flows.orchestrate import step_roles as roles

    return roles(step)


def step_prompt(value, path) -> str:
    """A step's own instructions (#980): operator text, sent unfenced after the task.

    Stored stripped, and only when written, so a flow without it keeps its
    definition digest. It may not look like Garuda's own prompt text: no line
    may start with ``[garuda]`` and no ``fence=`` may appear, so it can neither
    forge a ``[garuda]`` line nor pass for a fenced block (an input, a diff,
    the review packet or findings). Control characters other than a newline or
    a tab are refused.
    """
    if not isinstance(value, str) or not value.strip():
        _fail(path, "must be a non-empty string")
    text = value.strip()
    if len(text) > STEP_PROMPT_MAX:
        _fail(path, f"at most {STEP_PROMPT_MAX} characters (this one has {len(text)})")
    if any(c not in "\n\t" and (ord(c) < 32 or 127 <= ord(c) < 160) for c in text):
        _fail(path, "must not contain control characters other than newlines and tabs")
    for number, line in enumerate(text.split("\n"), 1):
        if line.lstrip().lower().startswith("[garuda]"):
            _fail(path, f"line {number} starts with [garuda]; those lines are Garuda's own")
    if "fence=" in text.lower():
        _fail(path, "must not contain fence=; fenced blocks are Garuda's own")
    return text


def _limits(value, path) -> dict:
    """A step's (or a flow's default) liveness limits, whole minutes (#828).

    Present keys only, so a flow without ``limits`` parses (and digests) exactly
    as before. While a tool call runs, ``tool_silence_min`` replaces
    ``silence_min``, so it may not be the shorter of the two.
    """
    data = _mapping(value, path, tuple(STEP_LIMITS))
    if not data:
        _fail(path, f"must set at least one of {', '.join(STEP_LIMITS)}")
    out = {key: _int(data[key], f"{path}.{key}", *STEP_LIMITS[key])
           for key in STEP_LIMITS if key in data}
    _check_silences(out, path)
    return out


def _long_run(value, path) -> dict:
    """A step's (or a flow's default) turn loop (``long_run``): present keys only,
    so a flow without it parses and digests exactly as before. ``{}`` takes every
    default."""
    data = _mapping(value, path, tuple(LONG_RUN))
    out = {key: _int(data[key], f"{path}.{key}", *LONG_RUN[key])
           for key in LONG_RUN if key in data}
    _check_long_run(out, path)
    return out


def _check_long_run(long_run: dict, path: str) -> None:
    """An explicit ``session_hours`` longer than the effective ``max_hours`` (its
    default when unset) is refused; an unset one is clamped to it at run time."""
    from garuda.flows.long_step import DEFAULTS

    if long_run.get("session_hours", 0) > long_run.get("max_hours", DEFAULTS["max_hours"]):
        _fail(f"{path}.session_hours", "must not be longer than max_hours")


def _check_silences(limits: dict, path: str) -> None:
    if limits.get("tool_silence_min", float("inf")) < limits.get("silence_min", 0):
        _fail(f"{path}.tool_silence_min", "must not be shorter than silence_min")


def auto_step_id(step: dict, index: int) -> str:
    """The id of a step without one: ``ROLE-N`` (``group-N`` for a parallel group,
    and the kind's own name for the others, as ``delegate-N``).

    A role name near :data:`NAME_MAX` would give an id longer than a step id may
    be, which ``inputs`` could then not name; the role part is cut so the id fits.
    The ``-N`` suffix keeps it unique, and every id that already fit is unchanged.
    """
    suffix = f"-{index + 1}"
    if "delegate" in step:
        return "delegate" + suffix
    if "orchestrate" in step:
        return "orchestrate" + suffix
    if "signoff" in step:
        return "signoff" + suffix
    if "check" in step:
        return "check" + suffix
    return (step.get("role") or "group")[:NAME_MAX - len(suffix)] + suffix


def effective_flow_steps(flow: dict, *, path: str = "flow.steps") -> list[dict]:
    """Freeze the IDs used by admission, execution, receipts and resume."""
    steps = []
    seen = set()
    for index, step in enumerate(flow["steps"]):
        sid = step.get("id") or auto_step_id(step, index)
        if sid in seen:
            _fail(path, f"step ids must be unique (duplicate {sid!r})")
        seen.add(sid)
        steps.append({**step, "id": sid, "index": index})
    return steps


def validate_flow_inputs(steps: list[dict], *, path: str) -> None:
    """Every step input must be an output of an earlier step.

    The engine hands a step the latest earlier artifact of each plain input
    kind (every member's, from a parallel group); a kind no earlier step
    declares can never exist, so the flow is refused at load time instead of
    stopping with ``flow.input_missing`` mid-run.

    A ``{type, from}`` entry (#817) names its producer: ``from`` must be an
    earlier step that declares that output, and ``GROUP:ROLE`` must name a
    member of a parallel group. Within one step a type is asked for either
    plainly or by producer, never both, and the same producer (a group or
    one of its members) is named at most once per type, so no artifact is
    delivered twice.
    """
    available: set[str] = set()
    earlier: dict[str, dict] = {}
    for i, step in enumerate(steps):
        plain: set[str] = set()
        named: dict[str, set[str]] = {}
        for j, entry in enumerate(step.get("inputs", [])):
            at = f"{path}[{i}].inputs[{j}]"
            kind, source, member = input_source(entry)
            if source is None:
                if kind not in available:
                    _fail(at, f"no earlier step outputs a {kind}"
                          + (f" (earlier steps output {', '.join(sorted(available))})"
                             if available else " (it is the first step)"))
                if kind in named:
                    _fail(at, f"{kind} is also asked for by producer; use one form per type")
                plain.add(kind)
                continue
            at_from = f"{at}.from"
            producer = earlier.get(source)
            if producer is None:
                later = any(s["id"] == source for s in steps[i:])
                _fail(at_from, f"step {source!r} "
                      + ("is not earlier than this step" if later else "does not exist")
                      + (f" (earlier steps: {', '.join(earlier)})"
                         if earlier else " (it is the first step)"))
            if kind not in producer.get("outputs", []):
                _fail(at_from, f"step {source!r} does not output a {kind}")
            if member is not None and member not in producer.get("parallel", []):
                _fail(at_from, f"{member!r} is not a member of parallel step {source!r}"
                      if "parallel" in producer else f"step {source!r} is not a parallel group")
            if kind in plain:
                _fail(at, f"{kind} is also asked for plainly; use one form per type")
            taken = named.setdefault(kind, set())
            if source in taken or f"{source}:{member}" in taken or (
                    member is None and any(t.startswith(f"{source}:") for t in taken)):
                _fail(at, f"duplicate input: {kind} from {entry['from']!r} is already delivered")
            taken.add(source if member is None else f"{source}:{member}")
        available.update(step.get("outputs", []))
        earlier[step["id"]] = step


def validate_flow_reviews(steps: list[dict], *, path: str) -> None:
    """Validate the terminal review at each point the engine invokes it."""
    available: set[str] = set()
    for i, step in enumerate(steps):
        available.update(step.get("outputs", []))
        review = step.get("review")
        if not review:
            continue
        if "parallel" in step:
            _fail(f"{path}[{i}].review", "a parallel group cannot be reviewed")
        if review["by"] == step.get("role"):
            _fail(f"{path}[{i}].review.by", "a step cannot review itself")
        for key in ("lead", "worker"):
            if review["by"] == (step.get("delegate") or {}).get(key):
                _fail(f"{path}[{i}].review.by", f"a step cannot review itself: {review['by']} "
                      f"is its {key}")
        if is_orchestrate(step):
            from garuda.flows.orchestrate import parts

            for part, role in parts(step):
                if review["by"] == role:
                    _fail(f"{path}[{i}].review.by", f"a step cannot review itself: {role} is "
                          f"the role of its {part}")
        terminal = steps[-1]
        if i == len(steps) - 1 or terminal.get("role") != review["by"]:
            _fail(f"{path}[{i}].review.by",
                  "must name the flow's terminal reviewer (the role of its last step)")
        terminal_outputs = terminal.get("outputs", [])
        if "review" not in terminal_outputs:
            _fail(f"{path}[{len(steps) - 1}].outputs", "the terminal reviewer must output a review")
        plain = {e for e in terminal.get("inputs", []) if isinstance(e, str)}
        missing = plain - available
        if missing:
            _fail(f"{path}[{len(steps) - 1}].inputs",
                  f"{', '.join(sorted(missing))} must be produced before or by step {step['id']!r}, "
                  "which the terminal reviewer reviews immediately")
        # The mapping form (#817): its producer must run before or be the reviewed step.
        order = {s["id"]: k for k, s in enumerate(steps)}
        for j, entry in enumerate(terminal.get("inputs", [])):
            _, source, _ = input_source(entry)
            if source is not None and order.get(source, len(steps)) > i:
                _fail(f"{path}[{len(steps) - 1}].inputs[{j}].from",
                      f"step {source!r} runs after step {step['id']!r}, "
                      "which the terminal reviewer reviews immediately")
        available.update(terminal_outputs)


def validate_flow_retries(steps: list[dict], *, path: str) -> None:
    """``retries`` applies to plain steps only (#810).

    A reviewed step reruns through ``review.max_rounds``, the terminal reviewer
    of a reviewed flow runs inside that loop, and a parallel group reviews one
    snapshot; none of them is retried, so the key is refused there.
    """
    reviewed = any(step.get("review") for step in steps)
    for i, step in enumerate(steps):
        if "retries" not in step:
            continue
        if "parallel" in step:
            _fail(f"{path}[{i}].retries", "a parallel group cannot be retried")
        if step.get("review"):
            _fail(f"{path}[{i}].retries", "a reviewed step reruns through review.max_rounds")
        if reviewed and i == len(steps) - 1:
            _fail(f"{path}[{i}].retries",
                  "the terminal reviewer of a reviewed flow runs once per review round")


def validate_flow_branches(steps: list[dict], *, path: str) -> None:
    """``on_result`` and ``max_hops`` (#1054): known results and targets, no
    undeclared loop, and a graph that can always finish. A no-op without them."""
    from garuda.flows.branching import validate

    validate(steps, path=path, fail=_fail)


def _flow(value, path) -> dict:
    data = _mapping(value, path, ("steps", "description", "limits", "long_run", "isolation",
                                  "infra_wait", "repeat_watch"))
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        _fail(f"{path}.steps", "must be a non-empty list")
    if len(steps) > MAX_STEPS:
        _fail(f"{path}.steps", f"at most {MAX_STEPS} steps")
    out: dict[str, Any] = {"steps": [_step(s, f"{path}.steps[{i}]") for i, s in enumerate(steps)]}
    steps_path = f"{path}.steps"
    steps = effective_flow_steps(out, path=steps_path)
    validate_flow_inputs(steps, path=steps_path)
    validate_flow_reviews(steps, path=steps_path)
    validate_flow_retries(steps, path=steps_path)
    validate_flow_branches(steps, path=steps_path)
    validate_flow_signoffs(steps, path=steps_path)
    if "limits" in data:
        out["limits"] = _limits(data["limits"], f"{path}.limits")
    if "long_run" in data:
        out["long_run"] = _long_run(data["long_run"], f"{path}.long_run")
    for i, step in enumerate(out["steps"]):
        if "limits" in step and "limits" in out:  # a step overrides the default per key
            _check_silences({**out["limits"], **step["limits"]}, f"{steps_path}[{i}].limits")
        if "long_run" in step and "long_run" in out:
            _check_long_run({**out["long_run"], **step["long_run"]}, f"{steps_path}[{i}].long_run")
    if "description" in data:
        out["description"] = _str(data["description"], f"{path}.description")
    if "isolation" in data:
        # Only when written: a flow without it keeps its definition digest.
        out["isolation"] = _choice(data["isolation"], f"{path}.isolation", FLOW_ISOLATION)
    if "infra_wait" in data:
        # Only when written, as for isolation: wait out a network, provider or harness
        # failure instead of failing the step (garuda/flows/infra_wait.py).
        if not isinstance(data["infra_wait"], bool):
            _fail(f"{path}.infra_wait", "must be true or false")
        out["infra_wait"] = data["infra_wait"]
    if "repeat_watch" in data:
        # Only when written: the repeated-failure watch on the flow's ACP role steps,
        # over flows.protections; a step's own key wins (#1206).
        out["repeat_watch"] = _bool(data["repeat_watch"], f"{path}.repeat_watch")
    return out


def _check(value, path) -> dict:
    if isinstance(value, str):
        return {"run": _str(value, path)}
    data = _mapping(value, path, ("run", "cwd", "env", "mode", "image"))
    run = data.get("run")
    if isinstance(run, list):
        out: dict[str, Any] = {"run": _strs(run, f"{path}.run")}
        if not out["run"]:
            _fail(f"{path}.run", "must not be empty")
    else:
        out = {"run": _str(run, f"{path}.run")}
    if "cwd" in data:
        cwd = _str(data["cwd"], f"{path}.cwd")
        if cwd.startswith("/") or ".." in Path(cwd).parts:
            _fail(f"{path}.cwd", "must be a path inside the repository")
        out["cwd"] = cwd
    if "env" in data:
        env = data["env"]
        if not isinstance(env, dict) or not all(isinstance(k, str) and k for k in env):
            _fail(f"{path}.env", "must map variable names to strings")
        out["env"] = {k: _str(v, f"{path}.env.{k}") for k, v in env.items()}
    if "mode" in data:
        out["mode"] = _choice(data["mode"], f"{path}.mode", ("host", "docker"))
    if "image" in data:
        # The image a `mode: docker` check runs in; a host check has no image.
        if out.get("mode") != "docker":
            _fail(f"{path}.image", "applies only to a check with `mode: docker`")
        image = _str(data["image"], f"{path}.image")
        if image.startswith("-") or any(c.isspace() for c in image):
            _fail(f"{path}.image", "must be a Docker image reference")
        out["image"] = image
    return out


def parse(data: Any, *, source: str = "") -> dict:
    """Validate a parsed ``garuda.yaml`` document; returns its normalized form."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        _fail("", "the file must hold a mapping")
    for key in data:
        if key in LEGACY_KEYS:
            _fail(key, "is a settings.yaml key; it does not belong in garuda.yaml "
                       "(see `garuda config migrate`)", code="config.conflict")
    _mapping(data, "", ("version", "defaults", "harnesses", "roles", "flows", "checks",
                        "check_limits", "consults", "sessions", "approvals"))
    # An integer only: ``true`` and ``1.0`` compare equal to 1 but are not a version.
    if type(data.get("version")) is not int or data.get("version") != VERSION:
        _fail("version", f"must be {VERSION}", code="config.unsupported_version")
    out: dict[str, Any] = {"version": VERSION}
    if "defaults" in data:
        defaults = _mapping(data["defaults"], "defaults", ("role",))
        out["defaults"] = {"role": _name(defaults.get("role"), "defaults.role")} if defaults else {}
    if "harnesses" in data:
        harnesses = _named(data, "harnesses")
        out["harnesses"] = {_name(k, f"harnesses.{k}"): _harness(v, f"harnesses.{k}")
                            for k, v in harnesses.items()}
    if "roles" in data:
        roles = _named(data, "roles")
        out["roles"] = {_name(k, f"roles.{k}"): _role(v, f"roles.{k}") for k, v in roles.items()}
    if "flows" in data:
        flows = _named(data, "flows")
        out["flows"] = {_name(k, f"flows.{k}"): _flow(v, f"flows.{k}") for k, v in flows.items()}
    if "checks" in data:
        if not isinstance(data["checks"], list):
            _fail("checks", "must be a list")
        out["checks"] = [_check(c, f"checks[{i}]") for i, c in enumerate(data["checks"])]
    if "check_limits" in data:
        limits = _mapping(data["check_limits"], "check_limits", tuple(CHECK_LIMITS))
        out["check_limits"] = {key: _int(limits[key], f"check_limits.{key}", 1, CHECK_LIMITS[key][1])
                               for key in CHECK_LIMITS if key in limits}
    if "consults" in data:
        consults = _mapping(data["consults"], "consults",
                            ("max_per_session", "timeout_sec", "max_answer_chars",
                             "max_question_chars", "max_brief_tokens", "max_turns",
                             "max_output_tokens"))
        out["consults"] = {}
        if "max_per_session" in consults:
            out["consults"]["max_per_session"] = _int(
                consults["max_per_session"], "consults.max_per_session", 0, MAX_CONSULTS)
        if "timeout_sec" in consults:
            out["consults"]["timeout_sec"] = _int(consults["timeout_sec"],
                                                  "consults.timeout_sec", 1, 3600)
        if "max_answer_chars" in consults:
            out["consults"]["max_answer_chars"] = _int(
                consults["max_answer_chars"], "consults.max_answer_chars", 1, 100_000)
        for key, high in (("max_question_chars", 100_000), ("max_brief_tokens", 32_768),
                          ("max_turns", 50), ("max_output_tokens", 32_768)):
            if key in consults:
                out["consults"][key] = _int(consults[key], f"consults.{key}", 1, high)
    if "sessions" in data:
        sessions = _mapping(data["sessions"], "sessions", ("isolation", "keep_days"))
        out["sessions"] = {}
        if "isolation" in sessions:
            out["sessions"]["isolation"] = _choice(sessions["isolation"], "sessions.isolation",
                                                   ISOLATION)
        if "keep_days" in sessions:
            out["sessions"]["keep_days"] = _int(sessions["keep_days"], "sessions.keep_days",
                                                1, 3650)
    if "approvals" in data:
        approvals = _mapping(data["approvals"], "approvals",
                             ("park_timeout_sec", "signoff_steps", "parallel_edits",
                              "owned_delegate", "confined_copies", "owned_shapes"))
        out["approvals"] = {}
        if "park_timeout_sec" in approvals:
            out["approvals"]["park_timeout_sec"] = _int(
                approvals["park_timeout_sec"], "approvals.park_timeout_sec",
                MIN_PARK_TIMEOUT_SEC, MAX_PARK_TIMEOUT_SEC)
        if "signoff_steps" in approvals:
            # Off by default (#1053); only when written, so other files parse as before.
            if not isinstance(approvals["signoff_steps"], bool):
                _fail("approvals.signoff_steps", "must be true or false")
            out["approvals"]["signoff_steps"] = approvals["signoff_steps"]
        if "parallel_edits" in approvals:
            # Off by default (#1136); only when written, as signoff_steps.
            if not isinstance(approvals["parallel_edits"], bool):
                _fail("approvals.parallel_edits", "must be true or false")
            out["approvals"]["parallel_edits"] = approvals["parallel_edits"]
        if "owned_delegate" in approvals:
            # Off by default (#1172); only when written, as signoff_steps.
            if not isinstance(approvals["owned_delegate"], bool):
                _fail("approvals.owned_delegate", "must be true or false")
            out["approvals"]["owned_delegate"] = approvals["owned_delegate"]
        if "confined_copies" in approvals:
            # Off by default (#1183); only when written, as signoff_steps.
            if not isinstance(approvals["confined_copies"], bool):
                _fail("approvals.confined_copies", "must be true or false")
            out["approvals"]["confined_copies"] = approvals["confined_copies"]
        if "owned_shapes" in approvals:
            # Off by default (#1207); only when written, as signoff_steps.
            if not isinstance(approvals["owned_shapes"], bool):
                _fail("approvals.owned_shapes", "must be true or false")
            out["approvals"]["owned_shapes"] = approvals["owned_shapes"]
    _check_references(out)
    return out


def _check_references(doc: dict) -> None:
    roles = doc.get("roles", {})
    for name, role in roles.items():
        for consulted in role.get("consult", []):
            if consulted == name:
                _fail(f"roles.{name}.consult", "a role cannot consult itself")


def load_text(text: str, *, source: str = "") -> dict:
    """Parse YAML text safely (no tags, unique keys) and validate it."""
    import yaml

    from garuda.agents.frontmatter import (
        MAX_ALIASES,
        UnhashableKeyError,
        alias_count,
        load_yaml_unique,
    )

    try:
        if alias_count(text) > MAX_ALIASES:
            _fail("", f"uses more than {MAX_ALIASES} YAML aliases")
        data = load_yaml_unique(text)
    except UnhashableKeyError as exc:
        _fail(exc.key_path if exc.key_path != "(top level)" else "",
              f"a key must be a scalar, not a {exc.kind} (line {exc.line})")
    except yaml.YAMLError as exc:
        _fail("", f"not valid YAML: {exc}")
    return parse(data, source=source)


def dump(doc: dict) -> str:
    """The canonical YAML of a normalized document (round-trips through parse)."""
    import yaml

    return yaml.safe_dump(doc, sort_keys=False, default_flow_style=False, allow_unicode=True)


def user_path() -> Path:
    from garuda.config.agent_home import global_settings_path

    return global_settings_path().expanduser().parent / "garuda.yaml"


def project_path(workspace) -> Path:
    """Where the project file lives; read it through ``project_trust``."""
    from garuda.core.sessions import project_root

    return Path(project_root(str(Path(workspace).resolve()))) / "garuda.yaml"


def load_file(path: Path) -> dict | None:
    try:
        text = read_source_text(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        _fail("", f"{path} is unreadable: {exc}")
    except UnicodeDecodeError:
        _fail("", f"{path} is not UTF-8")
    try:
        return load_text(text, source=str(path))
    except GarudaConfigError as exc:
        raise GarudaConfigError(exc.code, exc.path, f"{path}: {str(exc).split(': ', 2)[-1]}") \
            from exc


# --- layering ----------------------------------------------------------------------


@dataclass
class Resolved:
    """The effective configuration with a source for every leaf."""

    config: dict
    provenance: dict[str, str] = field(default_factory=dict)
    role: str | None = None
    #: Project values left out because the project file is not trusted (C.2).
    withheld: list[str] = field(default_factory=list)
    #: Untrusted project models admitted for external runtimes only.
    external_project_models: frozenset[str] = frozenset()

    def selected_role(self) -> dict | None:
        return self.config.get("roles", {}).get(self.role) if self.role else None


def _stricter(a: str | None, b: str | None) -> str | None:
    if a is None or b is None:
        return a or b
    return a if PERMISSIONS.index(a) <= PERMISSIONS.index(b) else b


def _is_subsequence(part: list, whole: list) -> bool:
    it = iter(whole)
    return all(any(x == y for y in it) for x in part)


def _check_key(check: dict) -> tuple:
    run = check["run"]
    return (tuple(run) if isinstance(run, list) else run, check.get("cwd", "."),
            tuple(sorted((check.get("env") or {}).items())), check.get("mode", "host"),
            check.get("image"))


def _check_project_ceiling(path: str, wanted: str | None, ceiling: str) -> None:
    if wanted and PERMISSIONS.index(wanted) > PERMISSIONS.index(ceiling):
        _fail(f"{path}.permissions", f"{wanted} is above the project ceiling {ceiling} "
              "(agents.project_ceiling in settings.yaml)", code="config.project_widening")


def _narrow_role(name: str, user: dict | None, project: dict, ceiling: str) -> dict:
    from garuda.acp.allow_list import normalize

    path = f"roles.{name}"
    if user is None:
        for key in ("fallback", "consult"):
            if project.get(key):
                _fail(f"{path}.{key}", f"{key} grants are user-only; a project cannot add them",
                      code="config.project_widening")
        if (project.get("approvals") or {}).get("allow"):
            _fail(f"{path}.approvals.allow",
                  "allow-list patterns are user-only; a project cannot add them",
                  code="config.project_widening")
        _check_project_ceiling(path, project.get("permissions"), ceiling)
        return project
    role = dict(project)
    if user.get("write_policy") == "no-edits":
        role["write_policy"] = "no-edits"
    if user.get("permissions") is None:
        _check_project_ceiling(path, project.get("permissions"), ceiling)
    role["permissions"] = _stricter(user.get("permissions"), project.get("permissions"))
    if role["permissions"] is None:
        role.pop("permissions")
    if "fallback" in project:
        if not _is_subsequence(project["fallback"], user.get("fallback", [])):
            _fail(f"{path}.fallback", "a project may only remove fallback entries",
                  code="config.project_widening")
    elif "fallback" in user:
        role["fallback"] = user["fallback"]
    if "consult" in project:
        if not set(project["consult"]) <= set(user.get("consult", [])):
            _fail(f"{path}.consult", "a project may only remove consult grants",
                  code="config.project_widening")
    elif "consult" in user:
        role["consult"] = user["consult"]
    if "approvals" in project:
        mine = {normalize(p) for p in (user.get("approvals") or {}).get("allow", [])}
        for i, pattern in enumerate(project["approvals"]["allow"]):
            if normalize(pattern) not in mine:
                _fail(f"{path}.approvals.allow[{i}]",
                      "a project may only remove allow-list patterns, never add one",
                      code="config.project_widening")
    elif "approvals" in user:
        role["approvals"] = user["approvals"]
    return role


def _narrow_harnesses(user: dict, project: dict, capacity: dict | None = None) -> dict:
    """A project's narrowing of the user's harnesses. ``capacity`` is the legacy
    settings ceiling, which bounds a project ``max_parallel`` the user left unset."""
    out = copy.deepcopy(user)
    for name, spec in project.items():
        path = f"harnesses.{name}"
        if name not in user:
            _fail(path, "harnesses are user-only; a project cannot add one",
                  code="config.project_widening")
        base = out[name]
        if "allowed_models" in spec:
            if "allowed_models" in base and not set(spec["allowed_models"]) <= set(
                    base["allowed_models"]):
                _fail(f"{path}.allowed_models", "a project may only remove models",
                      code="config.project_widening")
            base["allowed_models"] = spec["allowed_models"]
        if "max_parallel" in spec:
            ceiling = base.get("max_parallel", (capacity or {}).get(name) or 64)
            base["max_parallel"] = min(spec["max_parallel"], ceiling)
        if "confinement" in spec:
            _fail(f"{path}.confinement", "confinement is user-only",
                  code="config.project_widening")
        if "readonly_without_docker" in spec:
            _fail(f"{path}.readonly_without_docker", "the separated read-only tier is user-only",
                  code="config.project_widening")
        if "handshake_timeout_sec" in spec:
            _fail(f"{path}.handshake_timeout_sec", "the ACP startup deadline is user-only",
                  code="config.project_widening")
    return out


def check_limits(resolved) -> dict[str, int]:
    """The effective ``check_limits`` of a resolved configuration, defaults filled in."""
    config = getattr(resolved, "config", None) or {}
    configured = config.get("check_limits") or {}
    return {key: configured.get(key, default) for key, (default, _high) in CHECK_LIMITS.items()}


def resolve(
    user: dict | None = None,
    project: dict | None = None,
    *,
    cli_role: str | None = None,
    cli_runtime: str | None = None,
    cli_model: str | None = None,
    cli_checks: list[str] = (),
    package: dict | None = None,
    legacy_capacity: dict | None = None,
    project_ceiling: str = "smart",
    files: dict[str, str] | None = None,
    default_role: bool = True,
) -> Resolved:
    """Layer package < user < project < CLI. See the module docstring.

    ``files`` maps a layer (``USER``, ``PROJECT``) to the file it was read
    from, so a cross-reference error names the file like a parse error does.
    ``default_role=False`` skips ``defaults.role`` (an explicit ``cli_role``
    still applies), as for a ``--resume … --as`` continuation (#654).
    """
    layers = [(PACKAGE, package or {}), (USER, user or {}), (PROJECT, project or {})]
    config: dict[str, Any] = {"version": VERSION}
    prov: dict[str, str] = {}

    # roles and flows: whole-definition replacement, with project narrowing
    roles: dict[str, dict] = {}
    for source, doc in layers:
        for name, role in doc.get("roles", {}).items():
            if source == PROJECT:
                role = _narrow_role(name, roles.get(name), role, project_ceiling)
            roles[name] = role
            prov[f"roles.{name}"] = source
    flows: dict[str, dict] = {}
    for source, doc in layers:
        for name, flow in doc.get("flows", {}).items():
            flows[name] = flow
            prov[f"flows.{name}"] = source

    # user-only: harnesses and sessions.keep_days
    harnesses = copy.deepcopy((package or {}).get("harnesses", {}))
    harnesses.update(copy.deepcopy((user or {}).get("harnesses", {})))
    for name in harnesses:
        prov[f"harnesses.{name}"] = USER if name in (user or {}).get("harnesses", {}) else PACKAGE
    # The user's ceiling must agree with settings.yaml `capacity`; a project
    # value only lowers the resolved view (capacity never reads it), so it is
    # compared after this check, not against it.
    for name, spec in harnesses.items():
        legacy = (legacy_capacity or {}).get(name)
        if legacy is not None and "max_parallel" in spec and spec["max_parallel"] != legacy:
            _fail(f"harnesses.{name}.max_parallel",
                  f"is {spec['max_parallel']} but settings.yaml capacity.{name} is {legacy}",
                  code="config.conflict")
    if (project or {}).get("harnesses"):
        harnesses = _narrow_harnesses(harnesses, project["harnesses"], legacy_capacity)
        for name in project["harnesses"]:
            prov[f"harnesses.{name}"] = PROJECT

    sessions: dict[str, Any] = {}
    for source, doc in layers:
        for key, value in doc.get("sessions", {}).items():
            if source == PROJECT and key == "keep_days":
                _fail("sessions.keep_days", "is user-only", code="config.project_widening")
            sessions[key] = value
            prov[f"sessions.{key}"] = source

    consults: dict[str, int] = {}
    for source, doc in layers:
        for key, value in doc.get("consults", {}).items():
            if source == PROJECT:
                # a project only lowers what it would get without it: the user's value, else
                # the built-in default (#1011); a higher value is ignored, not refused
                if value >= consults.get(key, CONSULT_DEFAULTS[key]):
                    continue
            elif key in consults and value >= consults[key]:
                continue  # limits only tighten
            consults[key] = value
            prov[f"consults.{key}"] = source

    # check limits: the user may raise them to the maximum; a project only lowers them
    bounds: dict[str, int] = {}
    for source, doc in layers:
        for key, value in doc.get("check_limits", {}).items():
            effective = bounds.get(key, CHECK_LIMITS[key][0])
            if source == PROJECT and value > effective:
                _fail(f"check_limits.{key}",
                      f"{value} would raise the {effective} s limit the project gets; "
                      "a project may only lower check limits", code="config.project_widening")
            bounds[key] = value
            prov[f"check_limits.{key}"] = source
    approvals: dict[str, Any] = {}
    for source, doc in layers:
        value = doc.get("approvals", {}).get("park_timeout_sec")
        if value is None:
            continue
        if source == PROJECT and value >= approvals.get("park_timeout_sec",
                                                         DEFAULT_PARK_TIMEOUT_SEC):
            continue  # a project may only lower the wait
        approvals["park_timeout_sec"] = value
        prov["approvals.park_timeout_sec"] = source
    for source, doc in layers:
        value = doc.get("approvals", {}).get("signoff_steps")
        if value is None:
            continue
        if source == PROJECT and value and not approvals.get("signoff_steps"):
            # A project may turn sign-off steps off, never on (#1053).
            _fail("approvals.signoff_steps", "a project may turn signoff steps off, never on; "
                  "set it in your user garuda.yaml", code="config.project_widening")
        approvals["signoff_steps"] = value
        prov["approvals.signoff_steps"] = source
    for source, doc in layers:
        value = doc.get("approvals", {}).get("parallel_edits")
        if value is None:
            continue
        if source == PROJECT and value and not approvals.get("parallel_edits"):
            # A project may turn parallel edits off, never on (#1136).
            _fail("approvals.parallel_edits", "a project may turn parallel edits off, never on; "
                  "set it in your user garuda.yaml", code="config.project_widening")
        approvals["parallel_edits"] = value
        prov["approvals.parallel_edits"] = source
    for source, doc in layers:
        value = doc.get("approvals", {}).get("owned_delegate")
        if value is None:
            continue
        if source == PROJECT and value and not approvals.get("owned_delegate"):
            # A project may turn owned delegate steps off, never on (#1172).
            _fail("approvals.owned_delegate", "a project may turn owned delegate steps off, "
                  "never on; set it in your user garuda.yaml", code="config.project_widening")
        approvals["owned_delegate"] = value
        prov["approvals.owned_delegate"] = source
    for source, doc in layers:
        value = doc.get("approvals", {}).get("owned_shapes")
        if value is None:
            continue
        if source == PROJECT and value and not approvals.get("owned_shapes"):
            # A project may turn owned flow shapes off, never on (#1207).
            _fail("approvals.owned_shapes", "a project may turn owned flow shapes off, "
                  "never on; set it in your user garuda.yaml", code="config.project_widening")
        approvals["owned_shapes"] = value
        prov["approvals.owned_shapes"] = source
    for source, doc in layers:
        value = doc.get("approvals", {}).get("confined_copies")
        if value is None:
            continue
        if source == PROJECT and value and not approvals.get("confined_copies"):
            # A project may turn copy confinement off, never on (#1183).
            _fail("approvals.confined_copies", "a project may turn copy confinement off, "
                  "never on; set it in your user garuda.yaml", code="config.project_widening")
        approvals["confined_copies"] = value
        prov["approvals.confined_copies"] = source

    checks: list[dict] = []
    seen: set = set()
    for source, doc in [*layers, (CLI, {"checks": [{"run": c} for c in cli_checks]})]:
        for check in doc.get("checks", []):
            key = _check_key(check)
            if key not in seen:
                seen.add(key)
                prov[f"checks[{len(checks)}]"] = source
                checks.append(check)

    if roles:
        config["roles"] = roles
    if flows:
        config["flows"] = flows
    if harnesses:
        config["harnesses"] = harnesses
    if sessions:
        config["sessions"] = sessions
    if consults:
        config["consults"] = consults
    if bounds:
        config["check_limits"] = bounds
    if approvals:
        config["approvals"] = approvals
    if checks:
        config["checks"] = checks

    # the selected role: CLI, else the nearest default unless legacy flags or an
    # explicit continuation target (--as, default_role=False) bypass it
    role, role_source = None, None
    if cli_role:
        role, role_source = cli_role, CLI
    elif default_role and not (cli_runtime or cli_model):
        for source, doc in reversed(layers):
            if doc.get("defaults", {}).get("role"):
                role, role_source = doc["defaults"]["role"], source
                break
    if role is not None:
        if role not in roles:
            _fail("defaults.role" if role_source != CLI else "--role",
                  f"names no role ({', '.join(sorted(roles)) or 'none defined'})")
        config["defaults"] = {"role": role}
        prov["defaults.role"] = role_source
        spec = roles[role]
        if cli_runtime and cli_runtime != spec["harness"]:
            _fail("--runtime", f"{cli_runtime} contradicts role {role} ({spec['harness']})",
                  code="config.conflict")
        if cli_model and spec.get("model_id") and cli_model != spec["model_id"]:
            _fail("--model", f"{cli_model} contradicts role {role} ({spec['model_id']})",
                  code="config.conflict")
    _check_resolved(config, prov, files or {})
    return Resolved(config=config, provenance=prov, role=role)


def _check_resolved(config: dict, prov: dict[str, str], files: dict[str, str]) -> None:
    def fail(path: str, owner: str, message: str, code: str = "config.invalid") -> None:
        # Name the file that defined the failing value, as load_file does.
        file = files.get(prov.get(owner, ""))
        _fail(path, f"{file}: {message}" if file else message, code=code)

    roles = config.get("roles", {})
    harnesses = config.get("harnesses", {})
    for name, role in roles.items():
        candidates = [(role, f"roles.{name}")] + [
            (candidate, f"roles.{name}.fallback[{index}]")
            for index, candidate in enumerate(role.get("fallback", []))]
        for candidate, path in candidates:
            allowed = harnesses.get(candidate["harness"], {}).get("allowed_models")
            if (allowed is not None and candidate.get("model_id")
                    and candidate["model_id"] not in allowed):
                fail(f"{path}.model_id", f"roles.{name}",
                     f"{candidate['model_id']} is not in "
                     f"harnesses.{candidate['harness']}.allowed_models")
        for consulted in role.get("consult", []):
            if consulted not in roles:
                fail(f"roles.{name}.consult", f"roles.{name}", f"names no role {consulted!r}")
    signoffs = signoff_steps_enabled(config)
    edits = parallel_edits_enabled(config)
    for name, flow in config.get("flows", {}).items():
        for i, step in enumerate(flow["steps"]):
            if "signoff" in step and not signoffs:
                fail(f"flows.{name}.steps[{i}].signoff", f"flows.{name}",
                     "signoff steps are off; set approvals.signoff_steps: true in your user "
                     "garuda.yaml to use them", code="config.signoff_disabled")
            if is_edit_delegate(step) and not edits:
                fail(f"flows.{name}.steps[{i}].delegate.mode", f"flows.{name}",
                     "parallel edits are off; set approvals.parallel_edits: true in your user "
                     "garuda.yaml to use a delegate step with mode: edit",
                     code="config.parallel_edits_disabled")
            for ref in step_roles(step):
                if ref not in roles:
                    fail(f"flows.{name}.steps[{i}]", f"flows.{name}", f"names no role {ref!r}")
            if "orchestrate" in step:
                _check_orchestrate(step, roles, f"flows.{name}.steps[{i}].orchestrate",
                                   lambda path, message, code="config.invalid", name=name:
                                   fail(path, f"flows.{name}", message, code=code))


def _check_orchestrate(step: dict, roles: dict, at: str, fail) -> None:
    """An orchestrate step's switch and roles, with the whole configuration (#1234).

    The user-level ``flows: {orchestrate: true}`` in ``settings.yaml`` must be on
    (``config.orchestrate_disabled``); every role exists (checked above) and no
    native-loop or read-only agent has ``web: true``, as far as the configuration says.
    """
    from garuda.flows import orchestrate

    if not orchestrate.enabled():
        fail(at, orchestrate.DISABLED_MESSAGE, code=orchestrate.CONFIG_DISABLED)
    for part, role in orchestrate.parts(step):
        why = orchestrate.configured_role_problem(roles[role],
                                                  web=orchestrate.part_web(step, part))
        if why:
            fail(f"{at}.lead" if part == "lead" else f"{at}.agents.{part.split(' ', 1)[1]}",
                 f"the {part} role {role} {why}")


def signoff_steps_enabled(config: dict | None) -> bool:
    """``approvals.signoff_steps`` of a resolved configuration: off unless set true (#1053)."""
    return ((config or {}).get("approvals") or {}).get("signoff_steps") is True


def parallel_edits_enabled(config: dict | None) -> bool:
    """``approvals.parallel_edits`` of a resolved configuration: off unless set true (#1136)."""
    return ((config or {}).get("approvals") or {}).get("parallel_edits") is True


def owned_delegate_enabled(config: dict | None) -> bool:
    """``approvals.owned_delegate`` of a resolved configuration: off unless set true (#1172).

    On, a checked CLI flow (``garuda flow run --check``) and a dashboard flow start
    or owned resume run a ``delegate`` step (``mode: research``, or ``mode: edit``
    with ``approvals.parallel_edits``): each of its sessions is an owned worker whose
    process tree is proved closed (:mod:`garuda.flows.delegate`,
    :mod:`garuda.flows.delegate_edit`).
    """
    return ((config or {}).get("approvals") or {}).get("owned_delegate") is True


def owned_shapes_enabled(config: dict | None) -> bool:
    """``approvals.owned_shapes`` of a resolved configuration: off unless set true (#1207).

    On, a checked CLI flow (``garuda flow run --check``) and a dashboard flow start
    run step ``retries`` (each attempt its own owned worker, proved closed before
    the next starts), parallel groups (each member its own read-only owned worker)
    and ``on_result`` routes in a flow without a check step (each visit an owned
    attempt). A resume reads the value the flow recorded when it started, never
    this setting.
    """
    return ((config or {}).get("approvals") or {}).get("owned_shapes") is True


def confined_copies_enabled(config: dict | None) -> bool:
    """``approvals.confined_copies`` of a resolved configuration: off unless set true (#1183).

    On, every session of an owned ``delegate`` step with ``mode: edit`` (a checked CLI
    flow or a dashboard start with ``approvals.owned_delegate``) runs its harness
    in its own user, mount and PID namespaces plus a Landlock ruleset, so it can
    write only its own copy (:mod:`garuda.runtime.copy_confinement`); a host without
    Landlock or unprivileged user namespaces refuses the flow before anything starts
    (``flow.copy_confinement_unavailable``).
    """
    return ((config or {}).get("approvals") or {}).get("confined_copies") is True


def load_effective(workspace, *, cli_role=None, cli_runtime=None, cli_model=None,
                   cli_checks=(), default_role=True) -> Resolved | None:
    """Both files layered with the CLI request; ``None`` when neither file exists.

    The project file is read once, without following symlinks; values that
    need trust are withheld unless those exact bytes are trusted (C.2).
    """
    from garuda.config.project_trust import load_project

    user = load_file(user_path())
    loaded = load_project(workspace)
    project = loaded.doc
    if user is None and project is None and not cli_role and not cli_checks:
        return None
    from garuda.agents.authority import project_ceiling
    from garuda.config.agent_home import _load_global_settings

    settings = _load_global_settings()
    try:
        ceiling = project_ceiling(settings)
    except ConfigError as exc:
        raise GarudaConfigError("config.invalid", "agents.project_ceiling", str(exc)) from exc
    capacity = settings.get("capacity")
    resolved = resolve(user, project, cli_role=cli_role, cli_runtime=cli_runtime,
                       cli_model=cli_model, cli_checks=list(cli_checks),
                       legacy_capacity=capacity if isinstance(capacity, dict) else None,
                       project_ceiling=ceiling, default_role=default_role,
                       files={USER: str(user_path()),
                              **({PROJECT: str(loaded.file.path)} if loaded.file else {})})
    resolved.withheld = loaded.withheld
    if not loaded.trusted:
        resolved.external_project_models = frozenset(
            name for name, role in (project or {}).get("roles", {}).items()
            if "model_id" in role
        )
    return resolved


def park_timeout_sec(workspace) -> int:
    """How long a background step's parked approval waits before it is denied (#834).

    ``approvals.park_timeout_sec`` of the effective configuration for
    ``workspace``, else the 300 s default. A configuration that cannot be read
    here keeps the default: the run itself reports that configuration error.
    """
    import logging

    try:
        resolved = load_effective(workspace)
    except (GarudaConfigError, ConfigError, OSError):
        logging.getLogger(__name__).warning("approval park timeout not read; using the default",
                                            exc_info=True)
        return DEFAULT_PARK_TIMEOUT_SEC
    value = ((resolved.config if resolved else {}).get("approvals") or {}).get("park_timeout_sec")
    return value if isinstance(value, int) else DEFAULT_PARK_TIMEOUT_SEC


# --- migration ---------------------------------------------------------------------


def migrate(settings: dict, existing: dict | None) -> dict:
    """The user ``garuda.yaml`` that carries what ``settings.yaml`` already says.

    Trusted runtimes become ``harnesses`` and ``capacity`` becomes their
    ``max_parallel``. Nothing in ``settings.yaml`` is removed — both keep
    working — and a value that disagrees with ``existing`` is a conflict.
    Applying the result again changes nothing.
    """
    doc = copy.deepcopy(existing) if existing else {"version": VERSION}
    harnesses = doc.setdefault("harnesses", {})
    runtimes = settings.get("runtimes") or []
    if not isinstance(runtimes, list):
        _fail("settings.runtimes", "must be a list")
    for i, manifest in enumerate(runtimes):
        if isinstance(manifest, dict) and isinstance(manifest.get("runtime_id"), str):
            harnesses.setdefault(_name(manifest["runtime_id"], f"settings.runtimes[{i}]"), {})
    capacity = settings.get("capacity") or {}
    if not isinstance(capacity, dict):
        _fail("settings.capacity", "must be a mapping")
    for name, limit in capacity.items():
        spec = harnesses.setdefault(_name(name, f"settings.capacity.{name}"), {})
        limit = _int(limit, f"settings.capacity.{name}", 1, 64)
        if "max_parallel" in spec and spec["max_parallel"] != limit:
            _fail(f"harnesses.{name}.max_parallel",
                  f"is {spec['max_parallel']} but settings.yaml capacity.{name} is {limit}",
                  code="config.conflict")
        spec["max_parallel"] = limit
    if not harnesses:
        doc.pop("harnesses")
    return parse(doc)


def semantic_diff(before: dict | None, after: dict) -> list[str]:
    """Leaf-level changes, as ``+ path: value`` / ``~ path: old -> new``."""
    def leaves(doc, prefix=""):
        if isinstance(doc, dict) and (doc or not prefix):
            # An empty mapping is a leaf, except the whole document: an empty
            # document has no leaves (not one named "").
            for key, value in doc.items():
                yield from leaves(value, f"{prefix}.{key}" if prefix else key)
        else:
            yield prefix, doc

    old = dict(leaves(before or {}))
    new = dict(leaves(after))
    lines = [f"+ {k}: {v}" for k, v in new.items() if k not in old]
    lines += [f"~ {k}: {old[k]} -> {v}" for k, v in new.items() if k in old and old[k] != v]
    lines += [f"- {k}: {v}" for k, v in old.items() if k not in new]
    return lines
