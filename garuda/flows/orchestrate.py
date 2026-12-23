"""The ``orchestrate`` step (#1234): a lead agent splits a task across named agents.

This module holds what every later part builds on (#1235):

- the user-level switch ``flows: {orchestrate: true}`` in the global
  ``settings.yaml`` (:func:`garuda.config.agent_home.global_settings_path`),
  never a project file: off by default; absent, invalid or unreadable is off
  (fail closed, with one warning). While it is off, a configuration with an
  ``orchestrate`` step is refused when it loads (``config.orchestrate_disabled``)
  and a flow with one is refused before it starts (``flow.orchestrate_disabled``);
- the role rule: the lead and every agent run on a harness (ACP) role that is
  not read-only; a native-loop or read-only role is refused when the
  configuration loads (by its configured ``harness`` and ``permissions``) and
  again before the flow starts (by its resolved plan,
  ``flow.orchestrate_role_unsupported``);
- the refusals of every run that cannot hold the step yet
  (``flow.orchestrate_unsupported``): checked runs (``--check``),
  dashboard-started and other owned runs, queued background runs and quota
  recovery continuations;
- :func:`run`, the engine's dispatch for the step. The loop itself arrives in
  #1236; until then a step that gets past every gate stops with
  ``flow.orchestrate_unavailable`` before any session, intent or receipt.

The step's configuration is parsed by ``garuda.config.garuda_yaml._orchestrate_step``.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: The key of the global ``flows`` entry this module validates (it is in
#: :data:`~garuda.config.agent_home.FLOWS_SETTING_KEYS`).
SETTING = "orchestrate"
SWITCH = "`flows: {orchestrate: true}` in your user-level settings.yaml"
CONFIG_DISABLED = "config.orchestrate_disabled"
DISABLED_STOP = "flow.orchestrate_disabled"
DISABLED_MESSAGE = (f"orchestrate steps are off; set {SWITCH} (~/.agent/settings.yaml, never a "
                    "project file) to use them")
UNSUPPORTED_STOP = "flow.orchestrate_unsupported"
UNAVAILABLE_STOP = "flow.orchestrate_unavailable"
UNAVAILABLE_MESSAGE = ("the orchestrate step is configured and admitted, but its run loop is not "
                       "in this Garuda version yet (#1236); nothing ran for it. Remove the step "
                       "or run the flow again after upgrading")
ROLE_STOP = "flow.orchestrate_role_unsupported"


def parse_settings(raw) -> bool:
    """Validate the ``flows`` entry's ``orchestrate`` key; raises ValueError when invalid."""
    from garuda.config.agent_home import FLOWS_SETTING_KEYS

    if raw is None:
        return False
    if not isinstance(raw, dict):
        raise ValueError("flows must be a mapping, for example {orchestrate: true}")
    unknown = sorted(str(k) for k in raw if k not in FLOWS_SETTING_KEYS)
    if unknown:
        known = ", ".join(sorted(FLOWS_SETTING_KEYS))
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; known keys are {known}")
    value = raw.get(SETTING, False)
    if not isinstance(value, bool):
        raise ValueError("orchestrate must be true or false")
    return value is True


def enabled() -> bool:
    """Whether ``flows.orchestrate`` is on in the user-level settings. Invalid is off."""
    from garuda.flows import branching

    try:
        return parse_settings(branching._read_raw())
    except Exception as exc:  # noqa: BLE001 - an invalid setting is off, never a crash
        logger.warning("flows: ignored an invalid flows.orchestrate setting: %s", str(exc)[:200])
        return False


def is_orchestrate(step) -> bool:
    return isinstance(step, dict) and "orchestrate" in step


def step_roles(step: dict) -> list[str]:
    """The lead's role, then every agent's role, without repeats."""
    spec = step.get("orchestrate") if isinstance(step.get("orchestrate"), dict) else {}
    names = [spec.get("lead")]
    agents = spec.get("agents") if isinstance(spec.get("agents"), dict) else {}
    names += [agent.get("role") for agent in agents.values() if isinstance(agent, dict)]
    out: list[str] = []
    for name in names:
        if isinstance(name, str) and name and name not in out:
            out.append(name)
    return out


def parts(step: dict) -> list[tuple[str, str]]:
    """``(part, role)`` for the lead and each agent: ``("lead", ROLE)``, ``("agent NAME", ROLE)``."""
    spec = step["orchestrate"]
    return [("lead", spec["lead"])] + [(f"agent {name}", agent["role"])
                                       for name, agent in spec["agents"].items()]


def configured_role_problem(role: dict) -> str | None:
    """Why a configured role cannot lead or be an agent, from ``garuda.yaml`` alone, or None.

    The same rule as :func:`plan_problem`, from what the configuration says: the
    built-in native loop (``harness: native``) and read-only roles. A runtime
    whose kind only its manifest knows is checked again, by its plan, before the
    flow starts.
    """
    from garuda.runtime.registry import BUILTIN_NATIVE_ID

    if role.get("harness") == BUILTIN_NATIVE_ID:
        return _NATIVE
    if role.get("permissions") == "readonly" or role.get("write_policy") == "no-edits":
        return _READ_ONLY
    return None


_NATIVE = ("runs on the native loop; an orchestrate step runs harness (ACP) roles only in this "
           "version (its agents need the repair turn for a missing notes block, which the "
           "native loop does not take)")
_READ_ONLY = ("is read-only (permissions: readonly or write_policy: no-edits); the lead and the "
              "agents of an orchestrate step work in their own copies of the workspace, so give "
              "the role another permissions mode (a read-only task is one with paths: [])")


def plan_problem(plan, spec: dict) -> str | None:
    """Why a resolved role plan cannot lead or be an agent, or None (as
    ``delegate_edit._unsupported`` for an editing delegate step)."""
    if plan is None or plan.kind != "acp":
        return _NATIVE
    if (plan.write_policy == "no-edits" or spec.get("write_policy") == "no-edits"
            or plan.permissions == "readonly"):
        return _READ_ONLY
    return None


def session_plans(runner, step: dict) -> dict[str, object]:
    """``{role: plan}`` for the lead and every agent role, as their sessions would run.

    Refuses a native-loop or read-only role before anything launches
    (``flow.orchestrate_role_unsupported``).
    """
    from garuda.flows.engine import FlowStopped

    plans: dict[str, object] = {}
    for part, role in parts(step):
        if role in plans:
            continue
        plan = runner._role_plan(role, step=step["id"])
        spec = runner.resolved.config.get("roles", {}).get(role, {})
        why = plan_problem(plan, spec)
        if why:
            raise FlowStopped(ROLE_STOP, f"the {part} role {role} {why}", step=step["id"])
        plans[role] = plan
    return plans


def run_refusal(runner) -> tuple[str, str] | None:
    """``(code, message)`` refusing a flow with an orchestrate step in this run, or None.

    Every run kind the step cannot run in yet, then the switch. Read from the
    runner's own fields only, so every gate asks the same question.
    """
    step = next((s for s in runner.steps if is_orchestrate(s)), None)
    if step is None:
        return None
    how = f"run `garuda flow run {runner.name}` from a terminal without --check"
    if runner.verification_request is not None or runner.verification_cli_checks is not None:
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which a checked "
                                  f"flow (--check) cannot run yet; {how}")
    if runner.operation_binding is not None:
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which a "
                                  f"dashboard-started flow cannot run yet; {how}")
    if runner.require_owned or runner.background_admission is not None \
            or runner.launch_kind != "flow":
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which an owned, "
                                  f"queued or background run cannot run yet; {how}")
    if runner.quota_recovery is not None:
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which quota "
                                  f"recovery cannot continue yet; {how}")
    if not enabled():
        return DISABLED_STOP, DISABLED_MESSAGE
    return None


async def run(runner, step: dict, done: list, lease, *, attempt: int) -> dict:
    """Run one attempt of the step. Until #1236: stop before any session or intent."""
    from garuda.flows.engine import FlowStopped

    raise FlowStopped(UNAVAILABLE_STOP, f"step {step['id']}: {UNAVAILABLE_MESSAGE}",
                      step=step["id"])
