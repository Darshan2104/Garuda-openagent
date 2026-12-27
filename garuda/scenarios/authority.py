"""Server-held authority for dashboard flow starters.

The browser receives this envelope with a preview and returns only its digest.
The envelope is descriptive, not a credential: the protected start request and
the server's current policy remain the authority to execute.
"""

from __future__ import annotations

from garuda.runtime.roles import acp_permission
from garuda.scenarios.digests import digest

_PERMISSION_RANK = {"readonly": 0, "smart": 1, "auto": 2, "yolo": 3}


def _effective_permission(context, role: str, *, no_edits: bool) -> str:
    plan = context.role_plans[role]
    if plan.kind == "acp":
        return acp_permission(plan, no_edits=no_edits)
    if no_edits:
        return "readonly"
    configured = context.resolved.config.get("roles", {}).get(role, {})
    mode = plan.permissions or configured.get("permissions")
    if mode is None and plan.agent_spec is not None:
        try:
            mode = plan.agent_spec.resolved().leaves.get("permissions.mode")
        except (AttributeError, TypeError, ValueError):
            mode = None
    return mode if mode in _PERMISSION_RANK else "smart"


def _role_scope(context, role: str, *, no_edits: bool, max_permission: str, block) -> dict:
    """One role's admitted identity, after the blockers shared by every launch kind."""
    role_plan = context.role_plans[role]
    configured = context.resolved.config.get("roles", {}).get(role, {})
    candidates = context.fallback_plans.get(role, (role_plan,))
    if configured.get("fallback") and len(candidates) != len(configured["fallback"]) + 1:
        block("starter.fallback_unprepared", f"Role {role} has an unresolved fallback chain.",
              "Preview the starter again.")
    for candidate in candidates[1:]:
        permission = (acp_permission(candidate, no_edits=no_edits) if candidate.kind == "acp"
                      else "readonly" if no_edits else candidate.permissions)
        if _PERMISSION_RANK.get(permission, 99) > _PERMISSION_RANK.get(max_permission, -1):
            block("starter.permission_exceeds_ceiling",
                  f"Fallback {candidate.runtime_id} for {role} exceeds the dashboard ceiling.",
                  "Tighten the role or its agent profile.")
        if candidate.kind == "acp" and permission == "readonly":
            import shutil

            from garuda.workspace.confined_acp import Confinement

            if Confinement.from_config(candidate.harness) is None or not shutil.which("docker"):
                block("workspace.readonly_unenforced", f"Fallback {candidate.runtime_id} requires confinement.",
                      "Configure its user confinement image and install Docker.")
    permission = _effective_permission(context, role, no_edits=no_edits)
    if (_PERMISSION_RANK.get(permission, 99)
            > _PERMISSION_RANK.get(max_permission, -1)):
        block("starter.permission_exceeds_ceiling",
              f"Role {role} requests {permission}, above the dashboard ceiling {max_permission}.",
              "Tighten the role or explicitly restart the dashboard with that ceiling.")
    if role_plan.kind == "acp" and permission == "readonly":
        import shutil

        from garuda.workspace.confined_acp import Confinement

        confinement = Confinement.from_config(role_plan.harness)
        if confinement is None or not shutil.which("docker"):
            block("workspace.readonly_unenforced",
                  f"Role {role} requires a configured confinement image and Docker executable.",
                  "Configure the user harness confinement image and install Docker; launch will prove confinement.")
    return {"runtime_id": role_plan.runtime_id, "kind": role_plan.kind,
            "model_id": role_plan.model_id, "role_digest": role_plan.digest,
            "permission": permission, "write_policy": role_plan.write_policy,
            **({"candidates": [candidate.record() for candidate in candidates]} if len(candidates) > 1 else {})}


def _host_blockers(max_permission: str, backend_available: bool,
                   approval_available: bool, block) -> None:
    if max_permission not in _PERMISSION_RANK:
        block("starter.permission_ceiling_invalid",
              "The dashboard permission ceiling is unsupported.",
              "Restart the dashboard with a supported permission ceiling.")
    if not backend_available:
        block("starter.ownership_unavailable",
              "Owned starter runs require the Linux descendant supervisor.",
              "Run this starter from a Garuda dashboard on Linux.")
    if not approval_available:
        block("starter.approval_unavailable",
              "The dashboard approval broker is unavailable.",
              "Restart the dashboard in write mode with its agent loop attached.")


def _capabilities(backend_available: bool, approval_available: bool) -> dict:
    return {
        "process_cleanup": "linux-subreaper" if backend_available else "unavailable",
        "approvals": "dashboard-broker" if approval_available else "unavailable",
        "strict_parent_publication": True,
        "automatic_relaunch": False,
    }


def _checked(plan) -> bool:
    """Whether this flow start runs checks at finalization (a checked owned flow)."""
    return any(check.get("execution") == "available-at-flow-finalization"
               for check in getattr(plan, "checks", None) or ())


def _owned_shape_blockers(name: str, flow: dict, block, *, checked: bool,
                          owned_shapes: bool = False) -> None:
    """Flow shapes the owned engine refuses after admission, refused before it.

    Step ``retries`` follow the CLI rule (#810): a reviewed step, the terminal
    reviewer of a reviewed flow and a parallel group refuse them when the
    configuration loads (for every caller), and a checked flow refuses them with
    the engine's own ``flow.retries_unsupported``; a dashboard-owned flow without
    checks runs them. With ``approvals.owned_shapes: true`` (``owned_shapes``,
    #1207) a checked flow runs them too. A non-shared ``isolation`` refuses
    (``starter.isolation_unsupported``); parallel groups are refused below unless
    ``owned_shapes`` admits them. ``on_result`` routes (#1054) are refused
    unless ``owned_shapes`` admits them (#1207 part 3); a check step (#1138) is
    refused whatever the setting: its command runs outside any owned worker.
    Packaged flows have none of these shapes, so the packaged starters'
    authority is unchanged. Blockers are not part of the envelope or its digest.
    """
    from garuda.config.garuda_yaml import effective_flow_steps
    from garuda.flows.engine import RETRIES_UNSUPPORTED, retries_refused

    for step in effective_flow_steps(flow):
        if step.get("retries") and retries_refused(verification=checked,
                                                   owned_shapes=owned_shapes):
            block(RETRIES_UNSUPPORTED,
                  f"Step {step['id']} sets retries: {step['retries']}, which a checked flow "
                  "runs only with approvals.owned_shapes: true: its evidence and resume "
                  "checkpoint assume a stopped attempt ends the run.",
                  "Set approvals.owned_shapes: true in your user garuda.yaml, or remove the "
                  f"step's retries or the checks; `garuda flow run {name}` without --check "
                  "runs them.")
    routes = any("on_result" in step for step in flow.get("steps", []))
    checks = any("check" in step for step in flow.get("steps", []))
    if checks or (routes and not owned_shapes):
        from garuda.flows.branching import UNSUPPORTED_STOP

        block(UNSUPPORTED_STOP,
              f"Flow {name} routes on step results ("
              + ("on_result or a check step" if checks else "on_result")
              + "), which a dashboard start does not run"
              + (" yet" if checks else " unless approvals.owned_shapes is true")
              + ": owned evidence and resume assume steps run in list order.",
              ("" if checks else "Set approvals.owned_shapes: true in your user garuda.yaml, or ")
              + f"{'Run' if checks else 'run'} `garuda flow run {name}` from a terminal without "
              "checks.")
    isolation = flow.get("isolation", "shared")
    if isolation != "shared":
        block("starter.isolation_unsupported",
              f"Flow {name} sets isolation: {isolation}; a dashboard start runs only in the "
              "shared checkout.",
              f"Run `garuda flow run {name}` from a terminal, or remove the flow's isolation.")


def start_authority(plan, context, **policy) -> dict:
    """The authority envelope for the plan's launch kind."""
    if plan.kind == "run" and context.kind == "run":
        return run_authority(plan, context, **policy)
    return flow_authority(plan, context, **policy)


def run_authority(plan, context, *, max_permission: str, server_epoch: str,
                  backend_available: bool, approval_available: bool) -> dict:
    """Server policy for one owned run-kind start (run-with-role, ask-role).

    Only options the owned role-run parent actually honours are admitted;
    every other run option refuses here instead of being silently dropped.
    """
    blockers: list[dict[str, str]] = []

    def block(code: str, message: str, fix: str) -> None:
        blockers.append({"code": code, "message": message, "fix": fix,
                         "level": "error"})

    if plan.kind != "run" or context.kind != "run" or context.flow is not None:
        block("starter.launch_kind_mismatch",
              "This preview is not a run-kind starter.",
              "Preview the starter again.")
    _host_blockers(max_permission, backend_available, approval_available, block)
    options = dict(plan.options)
    configured = context.resolved.config.get("roles", {}).get(plan.target, {})
    # The engine applies the starter's no-edits and the role's own policy alike.
    no_edits = (bool(plan.provenance.get("no_edits"))
                or configured.get("write_policy") == "no-edits")
    role = None
    if plan.target in context.role_plans:
        role = _role_scope(context, plan.target, no_edits=no_edits,
                           max_permission=max_permission, block=block)
    else:
        block("starter.role_unprepared", f"Role {plan.target} was not resolved.",
              "Preview the starter again.")
    envelope = {
        "version": 1,
        "kind": "run",
        "server_epoch": server_epoch,
        "workspace": {"path": plan.workspace,
                      "identity": plan.provenance.get("workspace_identity")},
        "operator": {"max_permission": max_permission},
        "run": {"target": plan.target, "role": role, "no_edits": no_edits,
                "workspace_mode": options.get("isolation", "shared"), "options": options,
                "lease_mode": "read-only" if no_edits and not plan.checks else "mutating",
                "checks": [{"definition_digest": check["definition_digest"],
                            "authority": check["authority"]} for check in plan.checks]},
        "capabilities": {**_capabilities(backend_available, approval_available),
                         "checks": "owned-acceptance" if plan.checks else "none",
                         **({"approvals": "durable-session-channel", "queue": "owned-worker"}
                            if options.get("bg") else {})},
    }
    return {"digest": digest(envelope), "can_start": not blockers,
            "envelope": envelope, "diagnostics": blockers}


def flow_authority(plan, context, *, max_permission: str, server_epoch: str,
                   backend_available: bool, approval_available: bool) -> dict:
    """Build the exact server policy a later Start request must match."""
    blockers: list[dict[str, str]] = []

    def block(code: str, message: str, fix: str) -> None:
        blockers.append({"code": code, "message": message, "fix": fix,
                         "level": "error"})

    if plan.kind != "flow" or context.kind != "flow" or context.flow is None:
        block("starter.launch_kind_mismatch",
              "This preview is not a flow starter.",
              "Preview the starter again.")
    _host_blockers(max_permission, backend_available, approval_available, block)

    roles = {}
    steps = []
    #: Whether an owned delegate step is admitted (``approvals.owned_delegate``, #1172).
    delegated = False
    #: Whether an orchestrate step is admitted (``flows.orchestrate``, #1242).
    orchestrated = False
    flow = context.flow or {"steps": []}
    checked = _checked(plan)
    shapes = _owned_shapes(context)
    _owned_shape_blockers(plan.target, flow, block, checked=checked, owned_shapes=shapes)
    # approvals.owned_shapes (#1207) is bound whenever it is on: besides the shapes
    # it admits (checked retries, parallel groups, on_result routes), it decides
    # whether a checked flow's steps get flows.protections' default retries, which
    # no flow definition names. Turning it on or off after a preview changes the
    # digest, so the start refuses; with it off the envelope is unchanged.
    shaped = shapes
    for index, step in enumerate(flow.get("steps", [])):
        if step.get("parallel") and not shapes:
            from garuda.flows.engine import PARALLEL_OWNED_REASON

            block("starter.parallel_ownership_unavailable",
                  f"Step {step.get('id')} is a parallel group, which a dashboard start "
                  f"runs only with approvals.owned_shapes: true: {PARALLEL_OWNED_REASON}.",
                  "Set approvals.owned_shapes: true in your user garuda.yaml, run "
                  f"`garuda flow run {plan.target}` from a terminal, or make the step "
                  "sequential.")
        if step.get("orchestrate"):
            orchestrated = _orchestrate_scope(plan, context, step, index, roles, steps,
                                              max_permission=max_permission,
                                              block=block) or orchestrated
            continue
        if step.get("delegate"):
            owned = _delegate_scope(plan, context, step, index, roles, steps,
                                    max_permission=max_permission, block=block)
            delegated = delegated or owned
            continue
        if step.get("check"):
            continue  # launches no agent; the flow is blocked as a branching flow above
        if step.get("signoff"):
            from garuda.flows.signoff import UNSUPPORTED_STOP

            block(UNSUPPORTED_STOP,
                  f"Step {step.get('id')} is a sign-off step, which a dashboard start cannot "
                  "pause on yet.",
                  f"Run `garuda flow run {plan.target}` from a terminal and answer it with "
                  "`garuda flow signoff`.")
            continue
        names = [step.get("role"), *step.get("parallel", [])]
        reviewer = step.get("review", {}).get("by")
        if reviewer:
            names.append(reviewer)
        for role in names:
            if not role or role not in context.role_plans:
                continue
            configured = context.resolved.config.get("roles", {}).get(role, {})
            no_edits = (step.get("write_policy") or configured.get("write_policy")) == "no-edits"
            if shapes and step.get("parallel"):
                no_edits = True  # an owned group's member always launches no-edits (#1207)
            roles[role] = _role_scope(context, role, no_edits=no_edits,
                                      max_permission=max_permission, block=block)
            steps.append({"index": index, "id": step.get("id"), "role": role,
                          "permission": roles[role]["permission"], "no_edits": no_edits})

    envelope = {
        "version": 1,
        "server_epoch": server_epoch,
        "workspace": {"path": plan.workspace,
                      "identity": plan.provenance.get("workspace_identity")},
        "operator": {"max_permission": max_permission},
        "flow": {"target": plan.target,
                 "source": plan.provenance.get("flow_source"),
                 "roles": {name: roles[name] for name in sorted(roles)},
                 "steps": steps,
                 # Bound into the digest only when admitted, so a start or resume
                 # refuses once the setting changed (#1172); unchanged otherwise.
                 **({"owned_delegate": True} if delegated else {}),
                 # An admitted editing delegate step (#1172 part 4) also binds
                 # approvals.parallel_edits, which it needs as from a terminal.
                 **({"parallel_edits": True} if delegated and any(
                     (s.get("delegate") or {}).get("mode") == "edit" for s in steps) else {}),
                 # ... and approvals.confined_copies when it is on (#1183): turning it
                 # off after a preview changes the digest, so the start refuses.
                 **({"confined_copies": True} if delegated and _confined(context) and any(
                     (s.get("delegate") or {}).get("mode") == "edit" for s in steps) else {}),
                 # Bound only when admitted (#1242), as owned_delegate above.
                 **({"orchestrate": True} if orchestrated else {}),
                 # Bound whenever it is on (#1207, see `shaped` above); absent when off.
                 **({"owned_shapes": True} if shaped else {})},
        "capabilities": _capabilities(backend_available, approval_available),
    }
    return {"digest": digest(envelope), "can_start": not blockers,
            "envelope": envelope, "diagnostics": blockers}


def _owned_shapes(context) -> bool:
    from garuda.config.garuda_yaml import owned_shapes_enabled

    return owned_shapes_enabled(getattr(getattr(context, "resolved", None), "config", None))


def _confined(context) -> bool:
    from garuda.config.garuda_yaml import confined_copies_enabled

    return confined_copies_enabled(getattr(getattr(context, "resolved", None), "config", None))


def _orchestrate_scope(plan, context, step: dict, index: int, roles: dict, steps: list, *,
                       max_permission: str, block) -> bool:
    """An orchestrate step of a dashboard start (#1242): admitted, or refused before
    admission as the engine would (:func:`garuda.flows.orchestrate.run_refusal`).

    It needs the user-level ``flows.orchestrate`` switch and refuses
    ``approvals.confined_copies``, whose lock this step does not have. Its lead and
    every agent role is scoped against the dashboard ceiling like any role's, and each
    is listed with its part and, for an agent, whether it may fetch from the web; so is
    its ``review.by`` reviewer. A lead or agent that is read-only on an
    external harness needs a confinement image and Docker (#1253), or is refused.
    """
    from garuda.flows import orchestrate

    if _confined(context):
        block(orchestrate.UNSUPPORTED_STOP,
              f"Step {step.get('id')} is an orchestrate step, whose agents cannot be locked to "
              "their copies yet, and approvals.confined_copies is on.",
              "Set approvals.confined_copies: false in your user garuda.yaml, or run "
              f"`garuda flow run {plan.target}` from a terminal without --check.")
        return False
    if not orchestrate.enabled():
        block(orchestrate.DISABLED_STOP,
              f"Step {step.get('id')} is an orchestrate step: {orchestrate.DISABLED_MESSAGE}.",
              f"Set {orchestrate.SWITCH}.")
        return False
    config = getattr(getattr(context, "resolved", None), "config", None) or {}
    found = orchestrate.owned_member(step, config, context.role_plans)
    if found is not None:
        part, role, why, fix = found
        how = f"run `garuda flow run {plan.target}` from a terminal without --check"
        block(orchestrate.UNSUPPORTED_STOP,
              orchestrate.OWNED_MEMBER_MESSAGE.format(step=step.get("id"), part=part, role=role,
                                                      why=why, fix=fix, how=how) + ".",
              f"{fix[0].upper()}{fix[1:]}, or {how}.")
        return False
    agents = step["orchestrate"]["agents"]
    for part, role in orchestrate.parts(step):
        if role not in context.role_plans:
            continue
        # A native role, or an external one with a confinement image (`owned_member`).
        no_edits = orchestrate.read_only(context.role_plans[role])
        roles[role] = _role_scope(context, role, no_edits=no_edits,
                                  max_permission=max_permission, block=block)
        name = part.removeprefix("agent ")
        steps.append({"index": index, "id": step.get("id"), "role": role,
                      "permission": roles[role]["permission"], "no_edits": no_edits,
                      "orchestrate": {"part": part} if part == "lead" else
                      {"part": part, "web": agents[name]["web"]}})
    reviewer = (step.get("review") or {}).get("by")
    if reviewer and reviewer in context.role_plans:
        # A reviewed step's reviewer (#1240) is scoped like any other's.
        no_edits = (config.get("roles", {}).get(reviewer) or {}).get("write_policy") == "no-edits"
        roles[reviewer] = _role_scope(context, reviewer, no_edits=no_edits,
                                      max_permission=max_permission, block=block)
        steps.append({"index": index, "id": step.get("id"), "role": reviewer,
                      "permission": roles[reviewer]["permission"], "no_edits": no_edits})
    return True


def _delegate_scope(plan, context, step: dict, index: int, roles: dict, steps: list, *,
                    max_permission: str, block) -> bool:
    """A delegate step of a dashboard start: admitted, or refused before admission.

    With ``approvals.owned_delegate: true`` in the user ``garuda.yaml`` (#1172 parts 3
    and 4) the step runs as owned workers (the engine's
    ``FlowRunner._owned_delegate_gate`` admits it): its lead, worker and citer roles
    are scoped against the dashboard ceiling like any role's, and the step is listed
    with them and its mode. A ``mode: edit`` step (part 4) also needs
    ``approvals.parallel_edits``, exactly as from a terminal: without it the start is
    refused with the engine's own ``flow.parallel_edits_disabled``; its lead and
    workers edit (their copies, combined into the admitted workspace), and its
    ``review.by`` reviewer is scoped like a reviewed step's. With the setting off the
    refusal is exactly today's.
    """
    from garuda.config.garuda_yaml import (
        is_edit_delegate,
        owned_delegate_enabled,
        parallel_edits_enabled,
    )
    from garuda.flows.engine import DELEGATE_OWNED_REASON, DELEGATE_OWNED_STOP

    resolved = getattr(context, "resolved", None)
    config = getattr(resolved, "config", None)
    if not owned_delegate_enabled(config):
        block(DELEGATE_OWNED_STOP,
              f"Step {step.get('id')} is a delegate step, which a dashboard start "
              f"runs only with approvals.owned_delegate: true: {DELEGATE_OWNED_REASON}.",
              "Set approvals.owned_delegate: true in your user garuda.yaml, or run "
              f"`garuda flow run {plan.target}` from a terminal.")
        return False
    edit = is_edit_delegate(step)
    if edit and not parallel_edits_enabled(config):
        from garuda.flows.delegate_edit import DISABLED_MESSAGE, DISABLED_STOP

        block(DISABLED_STOP,
              f"Step {step.get('id')} is a delegate step with mode: edit: {DISABLED_MESSAGE}.",
              "Set approvals.parallel_edits: true in your user garuda.yaml, as for "
              f"`garuda flow run {plan.target}`.")
        return False
    if edit and _confined(context):
        # Each session locked to its own copy (#1183): the engine's own refusal when
        # this host cannot confine one.
        from garuda.core.sessions import SessionStore
        from garuda.runtime import copy_confinement

        reason = copy_confinement.unavailable_reason()
        if reason is None:
            reason = copy_confinement.state_conflict(sorted(copy_confinement.HARNESS_STATE),
                                                     [SessionStore().root, plan.workspace])
        if reason is not None:
            block(copy_confinement.UNAVAILABLE,
                  f"Step {step.get('id')} is a delegate step with mode: edit: "
                  f"{copy_confinement.refusal_message(reason)}.",
                  "Run the dashboard on a Linux host with Landlock and unprivileged user "
                  "namespaces, keep the sessions root and the workspace apart from every "
                  "harness state directory, or set "
                  "approvals.confined_copies: false in your user garuda.yaml.")
            return False
    mode = "edit" if edit else "research"
    spec = step["delegate"]
    parts = [("lead", spec.get("lead")), ("worker", spec.get("worker"))]
    if spec.get("citer") and not edit:
        parts.append(("citer", spec["citer"]))
    for part, role in parts:
        if not role or role not in context.role_plans:
            continue
        roles[role] = _role_scope(context, role, no_edits=False,
                                  max_permission=max_permission, block=block)
        steps.append({"index": index, "id": step.get("id"), "role": role,
                      "permission": roles[role]["permission"], "no_edits": False,
                      "delegate": {"part": part, "mode": mode}})
    reviewer = (step.get("review") or {}).get("by") if edit else None
    if reviewer and reviewer in context.role_plans:
        configured = (config or {}).get("roles", {}).get(reviewer, {})
        no_edits = configured.get("write_policy") == "no-edits"
        roles[reviewer] = _role_scope(context, reviewer, no_edits=no_edits,
                                      max_permission=max_permission, block=block)
        steps.append({"index": index, "id": step.get("id"), "role": reviewer,
                      "permission": roles[reviewer]["permission"], "no_edits": no_edits})
    return True
