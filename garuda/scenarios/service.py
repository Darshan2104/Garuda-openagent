"""Pure starter library, readiness and preview; execution is a separate owner."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from garuda.acp.catalog import RuntimeSettingsError
from garuda.acp.login_probe import cached_login
from garuda.config import garuda_yaml as gy
from garuda.context.redact import redact_text
from garuda.core import setup_view
from garuda.core.acceptance import checks_with_authority
from garuda.core.sessions import SessionStore
from garuda.flows import review
from garuda.runtime.registry import RegistryError
from garuda.runtime.roles import RoleRefused, acp_options, acp_permission, check_provable, harness_mode
from garuda.scenarios.catalog import CHECKED_FLOW_STARTERS, load_catalog, selects_flow
from garuda.scenarios.compile import LaunchContext, compile_with_context, resolve_launch, workspace_path
from garuda.scenarios.inputs import validate_inputs
from garuda.scenarios.types import LaunchPlan, StarterError
from garuda.workspace.confined_acp import CODE as READONLY_UNENFORCED

RESOLUTION_ERRORS = (StarterError, gy.GarudaConfigError, RegistryError, RoleRefused, RuntimeSettingsError)
INDEPENDENCE_LIMIT = (
    "Configured preflight only: execution rechecks identities actually launched or consulted. "
    "Primary, fallback and consulted runtime aliases use the role's trusted canonical registry. "
    "Unresolved identity evidence cannot prove required independence.")


def _diagnostic(code, message, fix, *, level="warning"):
    return {"code": code, "message": redact_text(str(message))[0], "fix": fix, "level": level}


def _refusal(exc) -> dict:
    code = getattr(exc, "code", "starter.resolution_not_checked")
    status = "not-checked" if isinstance(exc, (RegistryError, RuntimeSettingsError, RoleRefused)) else "needs-setup"
    fix = ("`garuda config show` prints your roles." if code == "starter.missing_roles"
           else "Review `garuda config show` and rerun `garuda init`.")
    return {"status": status, "can_run": False, "review_label": "not checked",
            "reviews": [], "bindings": {}, "remedies": [], "runtime_evidence": {},
            "diagnostics": [_diagnostic(code, str(exc), fix, level="error")]}


def _independence_remedies(target: str) -> list[dict]:
    return [
        {"id": "second-harness", "title": "Connect a second harness", "command": "garuda init",
         "description": "Connect an independent reviewer with its own CLI, then rerun Garuda setup."},
        {"id": "build-and-check", "title": "Build and check", "starter": "run-with-role", "role": "coder",
         "review_label": "no review", "description": "Use the existing role run and trusted/explicit acceptance checks; this performs no review."},
        {"id": "user-waiver", "title": "Review that is not independent",
         "command": f"garuda config show --flow {target}", "review_label": "review not independent",
         "description": "Copy the effective flow into your garuda.yaml and explicitly author review.independent: false. Garuda never creates this waiver for you."},
    ]


def _step_uses(flow: dict | None, role: str) -> list[bool]:
    """One no-edits flag per step that launches ``role``, as the engine decides
    confinement: a role or parallel step takes the step's write policy; a
    delegate session is never confined."""
    uses = []
    for step in (flow or {}).get("steps", []):
        no_edits = step.get("write_policy") == "no-edits"
        if "delegate" in step:
            members = [step["delegate"].get(key) for key in ("lead", "worker", "citer")]
            uses += [False] * members.count(role)
        elif "orchestrate" in step:
            # Its lead and agents run in their own copies, never confined (#1234).
            from garuda.flows.orchestrate import step_roles

            uses += [False] * step_roles(step).count(role)
        else:
            uses += [no_edits] * list(step.get("parallel") or (step.get("role"),)).count(role)
    return uses


def readiness(context: LaunchContext, *, starter_id: str, owned: bool = False) -> dict:
    """Configured prerequisites, with separately labelled unprobed runtime facts."""
    diagnostics, blockers, unchecked, evidence = [], [], [], {}
    registry = context.catalog.registry
    entry = load_catalog()[starter_id]
    for name, plan in context.role_plans.items():
        manifest = registry.manifest_for(plan.runtime_id)
        declared = registry.get(context.resolved.config["roles"][name]["harness"]).capabilities
        row = {"runtime_id": plan.runtime_id, "model_id": plan.model_id,
               "model_label": plan.model_id or "harness default", "identity": "configured",
               "capabilities": {"declared": sorted(declared.names), "observed": "not checked"},
               "version": "not checked", "login": "not checked"}
        if plan.kind == "native":
            row["availability"] = "in-process"
        else:
            run_no_edits = bool(context.kind == "run" and entry.launch.get("no_edits"))
            # Confinement is decided per step, as the engine does: a role with
            # both a confined and an unconfined step needs the image and the host CLI.
            uses = _step_uses(context.flow, name) or [False]
            modes = {acp_permission(plan, no_edits=run_no_edits or no_edits) == "readonly" for no_edits in uses}
            confined, needs_host = True in modes, False in modes
            row["availability"] = ("image runtime; not checked" if not needs_host else
                                   "present" if manifest.command and shutil.which(manifest.command[0]) else "missing")
            if row["availability"] == "missing" and not (owned and name in context.fallback_plans):
                blockers.append("harness.cli_missing")
                diagnostics.append(_diagnostic("harness.cli_missing", f"{name}: executable unavailable for {plan.runtime_id}",
                                               manifest.setup or "Install the harness's official CLI and rerun `garuda init`.", level="error"))
            if confined:
                from garuda.workspace.confined_acp import Confinement

                confinement = Confinement.from_config(plan.harness)
                row["confinement"] = "configured; runtime preflight not checked" if confinement else "missing image"
                if confinement is None or not shutil.which("docker"):
                    blockers.append(READONLY_UNENFORCED)
                    diagnostics.append(_diagnostic(
                        READONLY_UNENFORCED,
                        f"{name}: read-only ACP requires a configured confinement image and Docker executable",
                        "Configure harnesses.<runtime>.confinement.image in your user garuda.yaml and install Docker; runtime preflight must still prove confinement.",
                        level="error"))
            try:
                harness_mode(plan, no_edits=run_no_edits)
                # A probed version is known only at launch, which refuses an
                # unproven one before anything is prompted; here only what no
                # proven version could set refuses.
                if manifest.version_args:
                    check_provable(plan)
                else:
                    acp_options(plan, manifest.version, no_edits=run_no_edits)
            except RoleRefused as exc:
                unchecked.append(exc.code)
                diagnostics.append(_diagnostic(exc.code, str(exc), "Use a proven adapter or remove unsupported model/effort options.", level="error"))
            try:
                cached = cached_login(manifest)
            except (TypeError, ValueError):
                cached = None
            if cached:
                row["login"] = {"last_recorded": cached[0].value, "at": cached[1], "current": False}
            diagnostics.append(_diagnostic("harness.not_checked", f"{name}: version, offered options and current login checked only at launch",
                                           f"Run `garuda doctor --runtime {plan.runtime_id}` for an explicit check.", level="info"))
        evidence[name] = row

    for step in gy.effective_flow_steps(context.flow or {"steps": []}):  # ids are optional
        plan = context.role_plans.get(step.get("role"))
        if plan is None or plan.kind != "acp" or step.get("write_policy") != "no-edits":
            continue
        try:  # a no-edits step admits only a harness mode that cannot write
            harness_mode(plan, no_edits=True)
        except RoleRefused as exc:
            blockers.append(exc.code)
            diagnostics.append(_diagnostic(exc.code, f"step {step['id']}: {exc}",
                                           "Name a mode that cannot write on this role, or "
                                           "remove its harness_mode.", level="error"))

    for code, message, fix in long_run_blockers(context):
        blockers.append(code)
        diagnostics.append(_diagnostic(code, message, fix, level="error"))
    if selects_flow(entry):
        for role in context.project_roles:
            blockers.append("starter.project_role")
            diagnostics.append(_diagnostic(
                "starter.project_role",
                f"{role}: the project's garuda.yaml chooses this role's harness, model, agent, "
                "mode or effort; a selected flow runs only roles you configured",
                f"Define {role} in your user garuda.yaml, or remove its definition from the "
                "project file.", level="error"))
        origin = context.flow_origin or {}
        if origin.get("source") == "project":
            diagnostics.append(_diagnostic(
                "flow.project_source",
                "This flow is defined by the project's garuda.yaml, not your own "
                "configuration" + ("" if origin.get("trusted") else
                                   ", and that file is not trusted") + ".",
                "Review its steps before starting."))

    reviews = []
    for step in (context.flow or {}).get("steps", []):
        if "review" not in step:
            continue
        spec = step["review"]
        reviewer = spec["by"]
        # An editing delegate step (#1136) has no role: its reviewer must be independent
        # of its lead and its worker, as the engine checks (#1172 part 4). Neither has an
        # orchestrate step (#1240): its reviewer must differ from its lead and every agent.
        delegate = step.get("delegate") if isinstance(step.get("delegate"), dict) else None
        if "orchestrate" in step:
            from garuda.flows.orchestrate import step_roles

            reviewed_roles = step_roles(step)
        else:
            reviewed_roles = ([delegate.get("lead"), delegate.get("worker")] if delegate
                              else [step["role"]])
        for reviewed in dict.fromkeys(reviewed_roles):
            if reviewed not in context.role_plans or reviewer not in context.role_plans:
                continue
            reason = review.check_independent(context.resolved.config, reviewed, context.role_plans[reviewed],
                                              reviewer, context.role_plans[reviewer])
            required = spec.get("independent", True)
            reviews.append({"reviewed": reviewed, "reviewer": reviewer,
                            "policy": "required" if required else "waived",
                            "decision": "not_independent" if reason else "independent", "reason": reason,
                            "label": "review not independent" if not required else "review needs setup" if reason else "independent review configured",
                            "scope": INDEPENDENCE_LIMIT})
            if required and reason:
                blockers.append("flow.review_not_independent")
                diagnostics.append(_diagnostic("flow.review_not_independent", reason,
                                               "Connect a second harness, use Build and check, or author an explicit flow override.", level="error"))
    label = "review not independent" if any(r["policy"] == "waived" for r in reviews) else (
        "review needs setup" if any(r["decision"] == "not_independent" for r in reviews) else
        "independent review configured" if reviews else "no review")
    trusted_checks = checks_with_authority(context.resolved)
    if context.kind == "flow":
        verification = ("from-acceptance-receipt"
                        if starter_id in CHECKED_FLOW_STARTERS and trusted_checks
                        and sys.platform == "linux" else "unavailable")
    else:
        verification = "from-acceptance-receipt"
    if starter_id in {"build-review", "run-with-role", "run-flow"} and not trusted_checks:
        diagnostics.append(_diagnostic("verification.no_trusted_check", "No trusted or explicitly requested checks are configured.",
                                       "Run `garuda init --project` to propose checks, or `garuda config trust` for a changed project file."))
    if (starter_id in CHECKED_FLOW_STARTERS and trusted_checks and sys.platform != "linux"):
        blockers.append("flow.verification_unavailable")
        diagnostics.append(_diagnostic(
            "verification.unsupported_supervisor",
            "Flow checks are unavailable because this host has no supported check supervisor.",
            "Run the reviewed flow on Linux to execute its configured checks.",
            level="error"))
    if starter_id == "ask-role":
        diagnostics.append(_diagnostic("starter.live_checkout", "This no-edits question uses the live checkout. Another writer can cause output withholding.",
                                       "Prefer an idle checkout for a stable answer."))
    if context.resolved.withheld:
        diagnostics.append(_diagnostic("config.project_untrusted", "Project settings are withheld until their exact bytes are trusted.",
                                       "Review `garuda config trust`."))
    remedies = (_independence_remedies(context.target)
                if blockers and set(blockers) == {"flow.review_not_independent"} and not unchecked else [])
    return {"status": "needs-setup" if blockers else "not-checked" if unchecked else "ready",
            "can_run": not (blockers or unchecked), "review_label": label, "reviews": reviews,
            "bindings": {name: plan.record() for name, plan in context.role_plans.items()},
            "remedies": remedies, "diagnostics": diagnostics, "runtime_evidence": evidence,
            "verification": verification, "check_count": len(trusted_checks)}


def flow_checks(plan: LaunchPlan) -> tuple[str, ...] | None:
    """The ``checks`` a flow starter's start passes to the flow service.

    ``None`` runs no checks. A checked starter passes its explicit
    ``options.checks`` (already part of its resolved configuration) or ``()``,
    so the effective checks run at flow finalization, as ``garuda flow run``
    with the same ``--check`` options does.
    """
    if plan.kind != "flow" or plan.starter_id not in CHECKED_FLOW_STARTERS:
        return None
    return tuple(plan.options.get("checks", ()))


def pipeline_view(plan: LaunchPlan, context: LaunchContext) -> dict:
    """``{"pipeline": ...}`` for a selecting flow starter's preview, else ``{}``.

    The five listed starters' previews stay exactly as they were.
    """
    if plan.kind != "flow" or not selects_flow(load_catalog()[plan.starter_id]):
        return {}
    from garuda.scenarios.pipeline import project

    return {"pipeline": project(context)}


def long_run_blockers(context: LaunchContext) -> list[tuple[str, str, str]]:
    """A ``long_run`` step on a non-ACP role, which the engine stops mid-run."""
    out = []
    for step in gy.effective_flow_steps(context.flow or {"steps": []}):
        role = step.get("role")
        plan = context.role_plans.get(role)
        if "long_run" in step and plan is not None and plan.kind != "acp":
            out.append(("flow.long_run_unsupported",
                        f"step {step['id']} sets long_run, but its role {role} is "
                        "not an ACP harness; the turn loop runs ACP steps only",
                        "Bind the role to an ACP harness, or remove the step's long_run."))
    return out


def readiness_refusal(state: dict, message: str) -> tuple[str, str]:
    """Preserve the confinement refusal code when readiness blocks a start."""
    for item in state["diagnostics"]:
        if item["code"] == READONLY_UNENFORCED:
            return item["code"], item["message"]
    return "starter.not_ready", message


class StarterService:
    """List and preview without subprocesses, discovery, admission or store writes."""

    def __init__(self, store: SessionStore | None = None):
        self.store = store or SessionStore()

    def validate_record(self, record: dict, task: str, workspace: str | Path) -> None:
        """Revalidate a frozen starter request immediately before queue dispatch."""
        if not isinstance(record, dict) or not isinstance(record.get("inputs"), dict):
            raise StarterError("starter.plan_invalid", "queued starter metadata is unreadable")
        current, context = compile_with_context(
            record.get("starter_id"), record["inputs"], workspace, store=self.store,
            allow_cross_project_context=record.get("context_grant") == "user-request")
        if current.launch_metadata() != record or current.task != task:
            raise StarterError("starter.preview_changed", "queued starter inputs, sources or configuration changed")
        state = readiness(context, starter_id=current.starter_id)
        if not state["can_run"]:
            raise StarterError(*readiness_refusal(state, "queued starter readiness changed"))

    async def start(self, plan: LaunchPlan) -> dict:
        """Recompile before dispatch; a cached task never authorizes a launch."""
        from garuda.flows.service import FlowExecutionService

        if not isinstance(plan, LaunchPlan):
            raise StarterError("starter.plan_invalid", "compile a starter before starting it")
        current, context = compile_with_context(
            plan.starter_id, plan.inputs, plan.workspace, store=self.store,
            allow_cross_project_context=plan.provenance.get("context_grant") == "user-request")
        if current.digest != plan.digest:
            raise StarterError("starter.preview_changed", "starter inputs, sources or configuration changed; preview again")
        state = readiness(context, starter_id=plan.starter_id)
        if not state["can_run"]:
            raise StarterError(*readiness_refusal(
                state, "resolve the starter's readiness diagnostics before starting"))
        if current.kind == "flow":
            result = await FlowExecutionService(self.store).run(
                current.target, current.task, current.workspace,
                starter_record=current.launch_metadata(),
                checks=flow_checks(current))
            return {"session_id": result.flow.flow_session,
                    "exit_code": 0 if result.flow.completed else 3}
        from garuda.agents.requests import execute_role_request

        return await execute_role_request(current, self.store)

    def result(self, session_id: str, *, workspace: str | Path | None = None, limit: int = 50, offset: int = 0) -> dict:
        from garuda.core.read_model import starter_result

        if workspace is not None:
            import re

            from garuda.context.tags import TagError

            if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', session_id):
                # The resolver `garuda sessions show` uses: a name, a unique id
                # prefix or `latest`, scoped to this project, read-only.
                try:
                    session_id = self.store.resolve(session_id, workspace=workspace_path(workspace),
                                                    read_only=True)
                except (OSError, ValueError) as exc:
                    raise TagError("session.tag_unknown", str(exc)) from None
        return starter_result(self.store, session_id, limit=limit, offset=offset)

    def list(self, workspace: str | Path) -> list[dict]:
        root = workspace_path(workspace)
        rows = []
        for entry in load_catalog().values():
            if selects_flow(entry):
                continue  # reachable by id through preview and start; never listed
            launch = entry.launch
            try:
                context = resolve_launch(entry, {}, root)
                state = readiness(context, starter_id=entry.id)
                if context.kind == "run" and context.target != launch.get("role"):
                    # The role a start that names none runs (``defaults.role`` before
                    # the manifest's), so the form's hint is the role readiness checked.
                    launch = {**launch, "role": context.target}
            except RESOLUTION_ERRORS as exc:
                state = _refusal(exc)
            rows.append({"id": entry.id, "title": entry.title, "launch": launch,
                         "fields": entry.fields, "readiness": state})
        return rows

    def preview(self, entry_id: str, inputs: dict, workspace: str | Path, *,
                allow_cross_project_context: bool = False) -> dict:
        plan, context = compile_with_context(entry_id, inputs, workspace, store=self.store,
                                             allow_cross_project_context=allow_cross_project_context)
        return {"plan": plan.to_dict(), "readiness": readiness(context, starter_id=entry_id),
                "configuration": setup_view.configuration(context.resolved),
                **pipeline_view(plan, context)}

    def build_and_check(self, inputs: dict, workspace: str | Path, *, checks: list[str] | None = None,
                        allow_cross_project_context: bool = False) -> dict:
        """Compile an explicitly selected remedy; never launch or add a waiver."""
        original = validate_inputs(load_catalog()["build-review"], inputs)
        if original.get("variant") == "pair":
            raise StarterError("starter.plan_required", "Build and check cannot discard a selected plan handoff; validated handoff is follow-on work")
        selected = {key: value for key, value in original.items() if key != "variant"}
        selected["role"] = "coder"
        if checks is not None:
            selected["options"] = {"checks": checks}
        return self.preview("run-with-role", selected, workspace,
                            allow_cross_project_context=allow_cross_project_context)
