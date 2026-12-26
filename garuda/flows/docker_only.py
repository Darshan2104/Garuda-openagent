"""Refuse a flow unless everything it launches runs in Docker (#1280).

For work on files that somebody you do not know wrote: a pull request from a fork.
:func:`require_docker` runs before the first step, on the very configuration the
flow then runs with, and proves each image with the same preflight a read-only
step uses. What it cannot prove it refuses.

The only steps Garuda runs in Docker are read-only ones on an external harness with
a confinement image (:mod:`garuda.workspace.confined_acp`). So a flow with a step
that edits, a native role, a ``delegate`` or ``orchestrate`` step, a ``check`` step or
a check on the host is refused whole.
"""

from __future__ import annotations

from garuda.workspace.confined_acp import Confinement, ConfinementRefused, preflight, readonly_tier

CODE = "flow.docker_required"
_NO_AGENT = "signoff"


def require_docker(runner, request) -> None:
    """Raise ``flow.docker_required`` unless every step and check of ``runner`` is
    confined. ``request`` is the flow's frozen check request, or None."""
    from garuda.flows.engine import FlowStopped

    def refuse(why: str, step: str | None = None):
        raise FlowStopped(CODE, "this flow may run only in Docker (it works on a pull request "
                          f"from a fork), but {why}", step=step)

    for check in request.checks if request is not None else ():
        if check.mode != "docker":
            refuse("one of its checks runs on this computer; set `mode: docker` on every check")
    images: dict[Confinement, str] = {}
    for step in runner.steps:
        name = step["id"]
        if _NO_AGENT in step:
            continue  # a person's answer: nothing is launched
        kind = next((key for key in ("role", "parallel") if step.get(key)), None)
        if kind is None or any(key in step for key in ("check", "delegate", "orchestrate")):
            refuse(f"step {name} is of a kind that runs on this computer", name)
        for role in step["parallel"] if kind == "parallel" else [step["role"]]:
            images[_image(runner, step, role, refuse)] = name
    for confinement, name in images.items():
        try:
            preflight(runner.workspace, confinement)
        except ConfinementRefused as exc:
            refuse(exc.message, name)


def _image(runner, step: dict, role: str, refuse) -> Confinement:
    from garuda.runtime.roles import acp_permission

    name = step["id"]
    if (runner.resolved.config.get("roles", {}).get(role) or {}).get("fallback"):
        refuse(f"role {role} has a fallback, so it is not certain what would run", name)
    plan = runner._role_plan(role, step=name, acp_only=True)
    if plan is None:
        refuse(f"role {role} runs on this computer (harness: native)", name)
    if acp_permission(plan, no_edits=runner._no_edits(step, role)) != "readonly":
        refuse(f"role {role} may edit files, and only read-only steps run in Docker", name)
    if readonly_tier(plan.harness, plan.runtime_id) != "docker":
        refuse(f"harnesses.{plan.runtime_id}.confinement.image is not set in your user "
               "garuda.yaml", name)
    return Confinement.from_config(plan.harness)
