"""What the user already has, for a draft: roles and what each may do, settings, taken names.

:func:`powers` is read from Garuda's own role rules (:mod:`garuda.runtime.roles`), never from
a description. It errs towards saying a step *can* do something: a harness or mode Garuda
cannot classify can do everything.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from garuda.config import garuda_yaml as gy


@dataclass(frozen=True)
class Powers:
    """What an agent may do in a flow step; each a short phrase, or ``None`` for "no"."""

    edit: str | None = None
    run: str | None = None
    web: str | None = None


EVERYTHING = Powers("can change files", "can run commands", "can use the web")


@dataclass
class Setup:
    """The user's configuration as a draft sees it. ``config`` is the user file alone: a flow
    in it must work in every project, so nothing of a project file is offered."""

    resolved: gy.Resolved
    catalog: object
    workspace: str
    taken: frozenset[str]

    @property
    def roles(self) -> dict:
        return self.resolved.config.get("roles", {})

    def plan(self, role: str):
        from garuda.runtime.roles import plan_role

        return plan_role(replace(self.resolved, role=role), self.catalog)


def load(workspace) -> Setup | None:
    """The user's setup, or ``None`` without a user ``garuda.yaml`` that defines a role."""
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.flows import packaged

    user = gy.load_file(gy.user_path())
    if not user or not user.get("roles"):
        return None
    effective = gy.load_effective(workspace)  # a project's flow of the same name would win
    return Setup(resolved=resolve(user), catalog=prepare_runtime_catalog(workspace),
                 workspace=str(workspace), taken=frozenset(packaged.available(effective)))


def resolve(user: dict) -> gy.Resolved:
    """``user`` alone, resolved with the checks a load makes."""
    from garuda.config.agent_home import _load_global_settings

    capacity = _load_global_settings().get("capacity")
    return gy.resolve(user, None, legacy_capacity=capacity if isinstance(capacity, dict) else None)


# --- what a role may do -----------------------------------------------------------------


def powers(plan, *, no_edits: bool = False) -> Powers:
    from garuda.runtime.roles import RoleRefused, acp_permission, required_authority, step_allow_list
    from garuda.workspace.confined_acp import readonly_tier

    if plan is None:
        return EVERYTHING
    if plan.kind != "acp":
        if no_edits or plan.write_policy == "no-edits" or plan.permissions == "readonly":
            return Powers(None, "can run commands that only read", "can use the web")
        return EVERYTHING
    codex = plan.runtime_id == "codex"
    if acp_permission(plan, no_edits=no_edits) == "readonly":
        if readonly_tier(plan.harness, plan.runtime_id) == "docker":
            return Powers(None, "can run commands, only inside its Docker container",
                          "can use the web")
        return Powers(None, "can run commands that only read, in Codex's sandbox" if codex else None)
    try:
        authority = required_authority(plan)
    except RoleRefused:
        return EVERYTHING
    allow = step_allow_list(plan)
    listed = ("can run commands you allowed: " + ", ".join(allow)) if allow else None
    if authority == "readonly":
        return Powers(None, listed or ("can run commands that only read, in Codex's sandbox"
                                       if codex else None))
    if authority == "smart":
        return Powers("can change files", "can run commands in Codex's sandbox" if codex
                      else listed or "can run a few file commands")
    return EVERYTHING


def enforced(plan) -> bool:
    """Whether a step of this role can be made read-only with ``write_policy: no-edits``."""
    from garuda.workspace.confined_acp import readonly_tier

    return plan.kind != "acp" or readonly_tier(plan.harness, plan.runtime_id) is not None


def web_worker(plan) -> bool:
    """Whether the role may lead, work or cite in a research ``delegate`` step."""
    from garuda.flows.delegate import _unsupported

    return _unsupported(plan, {"write_policy": plan.write_policy}) is None


# --- as text for the model ----------------------------------------------------------------


def _role_line(setup: Setup, name: str) -> str:
    spec = setup.roles[name]
    head = f"- {name}: harness {spec['harness']}"
    head += f", model_id {spec['model_id']}" if spec.get("model_id") else ", no model_id set"
    head += f", permissions {spec.get('permissions', 'smart')}"
    if spec.get("harness_mode"):
        head += f", harness_mode {spec['harness_mode']}"
    if spec.get("write_policy"):
        head += f", write_policy {spec['write_policy']}"
    try:
        plan = setup.plan(name)
    except Exception as exc:  # noqa: BLE001 - a role that cannot run is named, never offered
        return f"{head}. Cannot run here: {' '.join(str(exc).split())[:200]}. Do not use it."
    can = powers(plan)
    facts = ["; ".join(p for p in (can.edit, can.run, can.web) if p) or
             "changes nothing, runs nothing, no web: it reads and writes text"]
    facts.append("write_policy: no-edits and permissions: readonly work on this harness"
                 if enforced(plan) else
                 "write_policy: no-edits and permissions: readonly are REFUSED on this harness")
    if web_worker(plan):
        facts.append("can be lead, worker or citer of a research delegate step")
    if spec.get("description"):
        facts.append(f"described as: {' '.join(spec['description'].split())[:200]}")
    return f"{head}. {'. '.join(facts)}."


def describe(setup: Setup) -> str:
    """The user's setup, in the words the skill uses."""
    from garuda.flows import branching, orchestrate

    config = setup.resolved.config
    known: dict[str, set] = {}
    for role in setup.roles.values():
        for entry in (role, *role.get("fallback", ())):
            known.setdefault(entry["harness"], set()).add(entry.get("model_id") or "(none set)")
    for name, spec in config.get("harnesses", {}).items():
        known.setdefault(name, set()).update(spec.get("allowed_models", ()))

    def offered(on: bool) -> str:
        return "on" if on else "off; you may use it, Garuda asks the user to turn it on"

    checks_on = branching.enabled() and branching.check_steps_enabled()
    return "\n".join([
        "Roles:", *(_role_line(setup, name) for name in setup.roles),
        "Harnesses and models a new role may use:",
        *(f"- {name}: {', '.join(sorted(models)) or '(none set)'}" for name, models in known.items()),
        "Settings:",
        f"- signoff steps: {offered(gy.signoff_steps_enabled(config))}",
        f"- check steps and on_result: {offered(checks_on)}",
        f"- delegate with mode edit: {offered(gy.parallel_edits_enabled(config))}",
        "- orchestrate steps: " + ("on" if orchestrate.enabled() else "off; do NOT use them"),
        f"Flow names already taken: {', '.join(sorted(setup.taken))}",
    ])
