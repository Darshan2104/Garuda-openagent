"""Who a flow will ask to do each step, recorded when it starts (#1270).

The flow's record names its steps; its receipts say who ran each one, but only once it has
run. The dashboard's flow picture also draws the steps still to come, and the configuration
it could read by then may have changed. So the flow writes its plan into its own record
(``flow_plan``) at the start, as its configuration names it::

    {"version": 1, "steps": [{"id", "kind": "role" | "parallel" | "delegate" | "orchestrate"
                                          | "signoff" | "check",
                              "members": [{"part": str | None, "role", "runtime", "model"}]}]}

``part`` is ``lead``, ``worker``, ``citer`` or ``agent NAME`` in a step with several parts.
``model`` is None when the role leaves the choice to its harness. This is a plan, not
evidence: a fallback may run a step on another harness, and the receipt then says so.
"""

from __future__ import annotations

from typing import Any

VERSION = 1


def _parts(step: dict) -> tuple[str, list[tuple[str | None, Any]]]:
    if isinstance(step.get("delegate"), dict):
        return "delegate", [(part, step["delegate"][part]) for part in ("lead", "worker", "citer")
                            if step["delegate"].get(part)]
    if isinstance(step.get("orchestrate"), dict):
        from garuda.flows.orchestrate import parts

        return "orchestrate", list(parts(step))
    for kind in ("signoff", "check"):
        if kind in step:
            return kind, []
    if "parallel" in step:
        return "parallel", [(None, role) for role in step["parallel"]]
    return "role", [(None, step.get("role"))]


def step_plan(steps: list[dict], config: dict) -> dict:
    """The flow's ``flow_plan`` record. Reads the resolved configuration only: it plans no
    runtime, probes nothing and never raises (a step it cannot read has no members)."""
    roles = config.get("roles") if isinstance(config.get("roles"), dict) else {}
    out = []
    for step in steps:
        try:
            kind, parts = _parts(step)
        except (KeyError, TypeError, AttributeError):
            kind, parts = None, []
        members = []
        for part, role in parts:
            spec = roles.get(role) if isinstance(role, str) else None
            spec = spec if isinstance(spec, dict) else {}
            members.append({"part": part, "role": role, "runtime": spec.get("harness"),
                            "model": spec.get("model_id")})
        out.append({"id": step.get("id"), "kind": kind, "members": members})
    return {"version": VERSION, "steps": out}
