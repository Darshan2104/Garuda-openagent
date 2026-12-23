"""`garuda config check`: each role's options, checked before a run (#714).

For every role in the effective ``garuda.yaml``, and every entry of its
``fallback`` chain, the checks a launch makes before its first prompt are run
here instead, so a problem is reported before any run:

- without ``--probe`` nothing is executed: the harness must be known, the
  model allowed, the harness mode within the role's permissions, and the
  model, effort and mode settable on some proven adapter version;
- with ``--probe`` each ACP harness is launched once per role entry, without
  a prompt (:mod:`garuda.acp.options_probe`). Its reported version must be
  proven for the options, and the model, effort and the mode the role's
  permissions select must be offered for that model and taken. A model that
  is not offered only warns when a later ``fallback`` entry exists, because a
  run then moves on to it.

A read-only ACP role runs in its Docker confinement image, whose adapter is not
the host one, so it is not probed.

Design advice (#1208, :mod:`garuda.config.flow_advice`) about the flows of the
effective configuration follows the role rows. It is read from the definitions
and the role plans only, launches and probes nothing, and never changes the
exit code.
"""

from __future__ import annotations

from dataclasses import replace

OK, WARNING, ERROR, NOT_CHECKED = "ok", "warning", "error", "not-checked"


def _row(role: str, entry: str, plan, status: str, detail: str, code: str | None = None) -> dict:
    return {"role": role, "entry": entry,
            "harness": getattr(plan, "runtime_id", None), "model_id": getattr(plan, "model_id", None),
            "status": status, "code": code, "detail": detail}


def _read_only_detail(plan) -> str:
    """Where a read-only role on an external harness really runs (#1248). Wording only:
    the row's status is the same for every tier."""
    from garuda.workspace.confined_acp import readonly_tier, separated_unsupported

    tier = readonly_tier(plan.harness, plan.runtime_id)
    if tier == "docker":
        return "read-only: runs in its Docker confinement image, which is not probed"
    if tier == "separated":
        return ("read-only: runs without Docker, in a throwaway copy of the workspace "
                "(readonly_without_docker: copy): separated, not confined; checked and "
                "dashboard flows refuse it without a confinement image")
    why = separated_unsupported(plan.harness, plan.runtime_id) or "it has no confinement image"
    return (f"read-only: refused when it runs (workspace.readonly_unenforced): {why} "
            f"(harnesses.{plan.runtime_id}.confinement.image)")


def _check_entry(role: str, entry: str, plan, catalog, *, probe: bool, probe_plan) -> dict:
    from garuda.runtime.roles import RoleRefused, acp_options, acp_permission, check_provable, harness_mode

    if plan.kind != "acp":
        return _row(role, entry, plan, OK, "native runtime; nothing to probe")
    try:
        harness_mode(plan)
        manifest = catalog.registry.manifest_for(plan.runtime_id)
        if acp_permission(plan) == "readonly":
            check_provable(plan)
            return _row(role, entry, plan, NOT_CHECKED, _read_only_detail(plan))
        if not probe:
            if manifest.version_args:
                check_provable(plan)
            else:
                acp_options(plan, manifest.version)
            return _row(role, entry, plan, NOT_CHECKED,
                        "settable on a proven adapter; run with --probe to check what "
                        "the installed harness offers")
    except RoleRefused as exc:
        return _row(role, entry, plan, ERROR, str(exc), exc.code)
    records = [r for r in catalog.discover(only=frozenset({plan.runtime_id}))
               if r.runtime_id == plan.runtime_id]
    if not records or not records[0].available or not records[0].executable:
        return _row(role, entry, plan, ERROR, f"{plan.runtime_id} is not installed",
                    "harness.cli_missing")
    answer = probe_plan(manifest, records[0], plan)
    if answer is None:
        return _row(role, entry, plan, NOT_CHECKED,
                    f"{plan.runtime_id} did not answer the probe; checked again at launch")
    if answer.refusal is not None:
        return _row(role, entry, plan, ERROR, f"{plan.runtime_id} {answer.version}: "
                    f"{answer.refusal}", answer.refusal.code)
    options = acp_options(plan, answer.version)
    shown = ", ".join(f"{k}={v}" for k, v in sorted(options.items())) or "harness defaults"
    return _row(role, entry, plan, OK, f"{plan.runtime_id} {answer.version} offers {shown}")


def _load(workspace):
    """``(resolved, catalog)``, or ``None`` without a ``garuda.yaml``."""
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.config import garuda_yaml as gy

    resolved = gy.load_effective(workspace)
    if resolved is None:
        return None
    return resolved, prepare_runtime_catalog(workspace)


def _role_rows(resolved, catalog, *, probe: bool, probe_plan) -> tuple[list[dict], set[str]]:
    """The role rows, and the roles that may run on an external (ACP) harness.

    A role is external when its plan or any fallback entry is ``acp``; that is
    read from the plans alone, so it launches nothing.
    """
    from garuda.acp.catalog import RuntimeSettingsError
    from garuda.agents.fallbacks import candidates
    from garuda.runtime.registry import RegistryError
    from garuda.runtime.roles import RoleRefused, plan_role

    rows: list[dict] = []
    external: set[str] = set()
    for name in sorted(resolved.config.get("roles", {})):
        role_config = replace(resolved, role=name)
        try:
            plan = plan_role(role_config, catalog)
            chain = candidates(plan, role_config, catalog)
        except (RoleRefused, RegistryError, RuntimeSettingsError) as exc:
            rows.append({"role": name, "entry": "role", "harness": None, "model_id": None,
                         "status": ERROR, "code": getattr(exc, "code", None), "detail": str(exc)})
            continue
        if plan.kind == "acp" or any(entry.kind == "acp" for entry in chain):
            external.add(name)
        for index, entry in enumerate(chain):
            row = _check_entry(name, "role" if index == 0 else f"fallback {index}", entry,
                               catalog, probe=probe, probe_plan=probe_plan)
            if row["code"] == "role.model_unavailable" and index < len(chain) - 1:
                # A run skips this entry for the next one in the chain (#714).
                row["status"] = WARNING
                row["detail"] += "; a run moves on to the next fallback entry"
            rows.append(row)
    return rows, external


def check_roles(workspace, *, probe: bool = False, probe_plan=None) -> list[dict] | None:
    """One row per role entry; ``None`` when there is no ``garuda.yaml``.

    ``probe_plan(manifest, record, plan)`` answers like
    :func:`garuda.acp.options_probe.check_plan` (the default).
    """
    if probe_plan is None:
        from garuda.acp.options_probe import check_plan as probe_plan
    loaded = _load(workspace)
    if loaded is None:
        return None
    return _role_rows(*loaded, probe=probe, probe_plan=probe_plan)[0]


def flow_advice_rows(resolved, external_roles, *, protections_on: bool) -> list[dict]:
    """Design advice (#1208) for every flow of the effective configuration, by name."""
    from garuda.config import flow_advice
    from garuda.config.garuda_yaml import confined_copies_enabled

    flows = resolved.config.get("flows", {})
    roles = resolved.config.get("roles", {})
    checks = bool(resolved.config.get("checks"))
    found: list[dict] = []
    for name in sorted(flows):
        found += flow_advice.advise(name, flows[name], roles=roles, external_roles=external_roles,
                                    checks_configured=checks, protections_on=protections_on,
                                    confined_copies=confined_copies_enabled(resolved.config),
                                    harnesses=resolved.config.get("harnesses"))
    return found


def _advice_row(item: dict) -> dict:
    return {"role": None, "entry": None, "harness": None, "model_id": None, "status": "advice",
            "code": item["code"], "detail": item["detail"], "flow": item["flow"],
            "step": item["step"], "fix": item["fix"]}


def render(rows: list[dict]) -> list[str]:
    lines = []
    for row in rows:
        where = row["role"] + ("" if row["entry"] == "role" else f" ({row['entry']})")
        target = " ".join(str(v) for v in (row["harness"], row["model_id"]) if v)
        lines.append(f"[{row['status']}] {where}" + (f": {target}" if target else "")
                     + f" — {row['detail']}")
    return lines


def run(args) -> int:
    """`garuda config check [--probe] [--json]`: 0 when nothing refuses, 1 otherwise."""
    import json
    import sys

    from garuda.acp.options_probe import check_plan
    from garuda.config import flow_advice
    from garuda.config.garuda_yaml import GarudaConfigError

    try:
        loaded = _load(args.workspace)
        if loaded is None:
            print("No garuda.yaml (user or project). `garuda init` proposes one.")
            return 0
        resolved, catalog = loaded
        rows, external = _role_rows(resolved, catalog, probe=args.probe, probe_plan=check_plan)
    except GarudaConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    advice = flow_advice_rows(resolved, external, protections_on=flow_advice.protections_on())
    if args.json:
        print(json.dumps(rows + [_advice_row(item) for item in advice], indent=2))
    else:
        lines = render(rows) if rows else ["No roles to check."]
        print("\n".join(lines + [flow_advice.render(item) for item in advice]))
    return 1 if any(row["status"] == ERROR for row in rows) else 0
