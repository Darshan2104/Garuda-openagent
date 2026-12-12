"""`garuda init`, `garuda doctor` and `garuda config show` (plan task C.4, #158).

- ``doctor`` reports configuration (with provenance), the harnesses your
  roles use — executable, version, login and capabilities — and the leases,
  capacity slots and worktrees Garuda holds. It probes only harnesses a role
  or ``--runtime`` names: nothing is probed because another one is selected.
- ``init`` proposes ``scout``, ``planner``, ``coder`` and ``reviewer`` roles on
  harnesses whose executable is present (no probe runs), with models left
  unknown unless you name them, and the worst-case invocations of each
  packaged flow. It writes only after you confirm.
- ``init --project`` proposes checks from marker files (names only; nothing
  is opened or run) and, on confirmation in a terminal, writes the project
  file and its trust record in one step.
- ``config show`` prints the effective configuration and where each value
  came from.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from garuda.diagnostics import Diagnostic, diagnostic

#: marker file -> check proposed for it.
MARKER_CHECKS = (
    (("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini"), "pytest -q"),
    (("package.json",), "npm test"),
    (("cargo.toml",), "cargo test"),
    (("go.mod",), "go test ./..."),
    (("gemfile",), "bundle exec rake test"),
)

#: Worst-case invocations of each packaged flow (C.6b), per role.
FLOW_INVOCATIONS = {
    "plan-only": {"scout": 1, "planner": 1},
    "pair": {"coder": 3, "reviewer": 3},
    "plan-build-review": {"planner": 1, "coder": 3, "reviewer": 3},
    "scout-plan-build-review": {"scout": 1, "planner": 1, "coder": 3, "reviewer": 3},
    "reviewed-plan": {"scout": 1, "planner": 3, "reviewer": 3},
    # The plan, then once more for each of the two sign-off rejections (#1142).
    "gated-build": {"planner": 3, "coder": 3, "reviewer": 3},
}


# --- doctor ------------------------------------------------------------------------


def _global_settings_diagnostics() -> list[Diagnostic]:
    """Validate global settings with the same loaders/parsers as a run, without execution."""
    from garuda.acp.catalog import load_trusted_disabled, load_trusted_runtime_settings
    from garuda.agents.authority import project_ceiling
    from garuda.config.agent_home import global_settings_path, trust_flag
    from garuda.config.routing import parse_global_models, parse_model_bindings
    from garuda.lsp.config import parse_language_servers
    from garuda.model.config import parse_collection_policy
    from garuda.plugins.hooks import HookRegistry
    from garuda.plugins.reminders import load_reminders
    from garuda.runtime import keep_awake, managed_harnesses, tree_cleanup
    from garuda.runtime.capacity import CapacityError, configured_ceiling
    from garuda.runtime.registry import RegistryError, parse_global_manifests
    from garuda.runtime.selection.scoring import parse_global_selection
    from garuda.tools.browser import parse_browser_settings

    path = global_settings_path()
    source = f"global settings ({path})"
    out = []

    def problem(key, message):
        out.append(diagnostic("settings.invalid", f"{source} {key}: {message}",
                              level="error", file=path, path=key))

    def check(key, validate):
        try:
            return validate()
        except (ValueError, TypeError, AttributeError, OSError, CapacityError, RegistryError) as exc:
            problem(key, str(exc))
            return None

    try:
        # The shared loader treats a missing file as defaults. Distinguish an
        # existing non-file (including a dangling symlink) from that valid case.
        try:
            path.lstat()
        except FileNotFoundError:
            return out
        if not path.is_file():
            raise ValueError("settings must be a regular file")
        settings = load_trusted_runtime_settings()
    except (ValueError, OSError) as exc:
        problem("(file)", str(exc))
        return out

    capacity = settings.get("capacity")
    if capacity is not None:
        for key in capacity if isinstance(capacity, dict) else ("native",):
            check(f"capacity.{key}" if isinstance(capacity, dict) else "capacity",
                  lambda key=key: configured_ceiling(key, settings))
    check("routing", lambda: parse_global_selection(settings, source=source))
    for key in ("load_project_tools", "trust_project_hooks"):
        check(key, lambda key=key: trust_flag(settings, key, located=False))
    models = check("models", lambda: parse_global_models(settings.get("models"), source=source))
    check("model_bindings", lambda: parse_model_bindings(
        settings.get("model_bindings"), models or {}, source=source))
    check("collection", lambda: parse_collection_policy(settings.get("collection"), source=source))
    check("agents", lambda: project_ceiling(settings))
    check("runtimes", lambda: parse_global_manifests(settings.get("runtimes"), source=source))
    check("disabled_runtimes", lambda: load_trusted_disabled(settings))
    for message in parse_language_servers(settings.get("language_servers"))[1]:
        problem("language_servers", message)
    check("browser", lambda: parse_browser_settings(settings.get("browser")))
    from garuda.flows.notify import parse_notify_settings

    check("notify", lambda: parse_notify_settings(settings.get("notify")))
    from garuda.flows.branching import parse_flows_settings

    # One ``flows`` entry, two readers: each validates its own key and accepts the other's.
    flows = settings.get(keep_awake.SETTINGS_KEY)
    check("flows", lambda: (parse_flows_settings(flows), keep_awake.parse_settings(flows)))
    check("harnesses", lambda: managed_harnesses.parse_settings(
        settings.get(managed_harnesses.SETTINGS_KEY)))
    check("runtime", lambda: tree_cleanup.parse_settings(settings.get(tree_cleanup.SETTINGS_KEY)))
    # These loaders only construct rules and hook callbacks; they never fire
    # commands. Omit the workspace so project hooks/reminders are not loaded.
    check("reminders", lambda: load_reminders(strict=True))
    check("hooks", lambda: HookRegistry.from_config(path))
    return out


def _config_diagnostics(workspace) -> tuple[list[Diagnostic], object]:
    from garuda.config import garuda_yaml as gy

    out = []
    try:
        resolved = gy.load_effective(workspace)
    except gy.GarudaConfigError as exc:
        level = "error"
        out.append(diagnostic(exc.code, str(exc), level=level, path=exc.path or "(file)",
                              file="garuda.yaml"))
        return out, None
    if resolved is None:
        out.append(diagnostic("config.missing", f"no garuda.yaml ({gy.user_path()})"))
        return out, None
    roles = ", ".join(sorted(resolved.config.get("roles", {}))) or "none"
    out.append(diagnostic("config.ok", f"garuda.yaml read; roles: {roles}"))
    if resolved.withheld:
        out.append(diagnostic("config.project_untrusted",
                              f"withheld until trusted: {', '.join(resolved.withheld)}",
                              level="warning"))
    return out, resolved


def _harness_diagnostics(catalog, targets: set[str], *, login_run=None,
                         probe_timeout: float = 10.0,
                         fallback_only: frozenset[str] = frozenset()) -> list[Diagnostic]:
    """Check each harness in ``targets``.

    A harness in ``fallback_only`` is used only in a role's ``fallback:``
    chain: it is checked the same way, but a missing or logged-out one is a
    warning (that fallback can never be taken), not an error, because the
    role itself can still start.
    """
    from garuda.acp.catalog import probe_version
    from garuda.acp.login_probe import LoginState, probe_login
    from garuda.runtime import managed_harnesses

    managed = managed_harnesses.enabled()
    out = []
    for manifest in catalog.registry.manifests:
        rid = manifest.runtime_id
        if manifest.kind.value == "native":
            continue
        fallback = rid in fallback_only
        blocking = "warning" if fallback else "error"
        note = " (used only as a role fallback, which can never be taken)" if fallback else ""
        if rid not in targets:
            out.append(diagnostic("harness.not_checked", f"{rid}: not used by your roles",
                                  runtime=rid))
            continue
        if rid in catalog.registry.disabled_ids:
            out.append(diagnostic("harness.disabled", f"{rid}: disabled", level="warning",
                                  runtime=rid))
            continue
        record = next(r for r in catalog.discover(only=frozenset({rid}), cache_ttl=60.0)
                      if r.runtime_id == rid)  # discovery also lists built-in stubs
        if not record.available:
            out.append(diagnostic("harness.cli_missing", f"{rid}: executable not found{note}",
                                  level=blocking, setup=manifest.setup or "see its docs"))
            continue
        caps = ", ".join(record.capabilities) or "none declared"
        state = probe_login(manifest, timeout=probe_timeout, run=login_run)
        argv = " ".join(manifest.auth_probe.argv) if manifest.auth_probe else ""
        head = f"{rid} {record.version} at {record.executable} (capabilities: {caps})"
        if state is LoginState.AUTHENTICATED:
            out.append(diagnostic("harness.ok", f"{head}; logged in"))
        elif state is LoginState.LOGGED_OUT:
            out.append(diagnostic("harness.logged_out", f"{head}; logged out{note}", level=blocking,
                                  login=manifest.login.instructions or "see its docs"))
        elif state is LoginState.TIMEOUT:
            out.append(diagnostic("harness.login_timeout", f"{head}; login check timed out",
                                  level="warning", argv=argv, timeout=int(probe_timeout)))
        elif state is LoginState.FAILED:
            out.append(diagnostic("harness.login_probe_failed", f"{head}; login check failed",
                                  level="warning", argv=argv))
        elif state is LoginState.UNRECOGNIZED:
            out.append(diagnostic("harness.login_unrecognized",
                                  f"{head}; login check answered unexpectedly",
                                  level="warning", argv=argv))
        else:
            out.append(diagnostic("harness.login_unknown",
                                  f"{head}; no documented login check"))
        if managed and (note_line := managed_harnesses.path_diagnostic(
                manifest, record, probe_version)):
            out.append(note_line)  # which copy launches vs. the PATH copy (#1056)
    return out


def _state_diagnostics() -> list[Diagnostic]:
    import time

    from garuda.workspace.lease import LeaseStore

    out = []
    try:
        holders = LeaseStore().possibly_live_holders()
    except Exception as exc:  # a corrupt lease file is itself worth reporting
        holders = []
        out.append(diagnostic("lease.unreadable", str(exc), level="warning"))
    from garuda.runtime.ownership import owner_liveness

    now = time.time()
    for holder in holders:
        session = holder.session_id[:8]
        message = f"{holder.workspace} held by {session} ({holder.mode})"
        # Only a dead owner's lease can be released, so the advice follows the
        # owner's state rather than always pointing at recovery (#676).
        state = owner_liveness({"pid": holder.pid, "identity": holder.identity,
                                "pgid": holder.pgid})
        if state is True and not holder.is_stale(now):
            out.append(diagnostic("lease.held", message, session=session))
            continue
        code = ("lease.quarantined" if holder.quarantined else "lease.overdue" if state is True
                else "lease.stale" if state is False else "lease.unknown")
        out.append(diagnostic(code, message, level="warning", session=session, pid=holder.pid))
    out += _capacity_diagnostics(owner_liveness)
    out += _tree_cleanup_diagnostics()
    from garuda.workspace.worktrees import holds_unpublished_work, worktrees_root

    root = worktrees_root()
    if root.is_dir():
        for repo_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            for tree in sorted(p for p in repo_dir.iterdir() if p.is_dir()
                               and not p.name.startswith(".")):
                # Only a worktree holding work no merge published (a merged or
                # untouched one has nothing to lose).
                if holds_unpublished_work(tree, _source_head(tree.name)):
                    out.append(diagnostic("worktree.unpublished", f"worktree {tree}",
                                          session=tree.name[:8]))
    return out


def _tree_cleanup_diagnostics() -> list[Diagnostic]:
    """Processes `runtime.tree_cleanup` could not stop that may still run (#1055).

    Read-only: each recorded survivor is re-identified by pid plus start time;
    one that is gone or whose pid now names another process is not reported.
    """
    from garuda.runtime import tree_cleanup
    from garuda.runtime.recovery import _process_identity, _process_live, same_process

    try:
        survivors, bad = tree_cleanup.load_survivors()
    except Exception as exc:
        return [diagnostic("tree_cleanup.unreadable", f"survivor records unreadable: {exc}",
                           level="warning", pid="?", session="?")]
    out = [diagnostic("tree_cleanup.unreadable", f"survivor record {name} unreadable",
                      level="warning", pid="?", session=name.removesuffix(".json")[:8])
           for name in bad]
    for item in survivors:
        pid, session = item.get("pid"), str(item.get("session_id", ""))[:8]
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
            continue
        recorded = item.get("identity")
        if not recorded:  # its identity was never readable
            if _process_live(pid) is not False:
                out.append(diagnostic(
                    "tree_cleanup.unreadable",
                    f"pid {pid} left by step session {session} could not be identified",
                    level="warning", pid=pid, session=session))
            continue
        try:
            current = _process_identity(pid)
        except Exception:
            out.append(diagnostic(
                "tree_cleanup.unreadable",
                f"pid {pid} left by step session {session} could not be identified",
                level="warning", pid=pid, session=session))
            continue
        if current is not None and same_process(recorded, current):
            out.append(diagnostic(
                "tree_cleanup.survivor",
                f"pid {pid} left by step session {session} is still running",
                level="warning", pid=pid, session=session))
    return out


def _source_head(session_id: str) -> str | None:
    """The commit a worktree session started from, from its session record if readable."""
    from garuda.core.sessions import SessionStore

    try:
        head = SessionStore().load_meta(session_id).get("source_head")
    except Exception:  # no record, or an unreadable one: the worktree is reported
        return None
    return head if isinstance(head, str) else None


def _capacity_diagnostics(liveness) -> list[Diagnostic]:
    """Reserved runtime capacity slots, so a leaked slot is visible (#703)."""
    from garuda.runtime.capacity import CapacityStore

    out = []
    try:
        slots = CapacityStore().all_slots()
    except Exception as exc:
        return [diagnostic("capacity.unreadable", str(exc), level="warning")]
    for slot in slots:
        holder = slot["holder"]
        session = holder.split(":", 1)[0][:8]
        owner = slot.get("owner") or {}
        message = f"{slot['key']} capacity slot reserved by {holder}"
        state = liveness(owner)
        if slot.get("quarantined"):
            out.append(diagnostic("capacity.retained", message, level="warning",
                                  session=session, reason="quarantined by its owner"))
        elif state is True:
            out.append(diagnostic("capacity.held", message, pid=owner.get("pid")))
        elif "queue" in slot or "loan" in slot:
            out.append(diagnostic("capacity.retained", message, level="warning", session=session,
                                  reason="queue-bound" if "queue" in slot else "loaned"))
        elif state is False:
            out.append(diagnostic("capacity.stale", message, level="warning", session=session))
        else:
            out.append(diagnostic("capacity.retained", message, level="warning", session=session,
                                  reason="its owner's liveness cannot be determined"))
    return out


def _requested_runtimes(catalog, runtimes, targets: set[str]) -> tuple[list[Diagnostic], set[str]]:
    """Resolve each `--runtime` ref as `garuda run --runtime` does (#777).

    An alias checks the harness it names. An unknown ref is an error carrying
    the same refusal `run` prints, never a silent no-op.
    """
    from garuda.runtime.registry import RegistryError

    out: list[Diagnostic] = []
    resolved = set(targets) - set(runtimes)
    known = ", ".join(m.runtime_id for m in catalog.registry.manifests) or "none"
    for ref in dict.fromkeys(runtimes):
        try:
            resolved.add(catalog.registry.resolve_id(ref))
        except RegistryError as exc:
            out.append(diagnostic("harness.unknown", f"runtime selection refused: {exc}",
                                  level="error", known=known))
    return out, resolved


def doctor_report(workspace, *, runtimes=(), login_run=None) -> list[Diagnostic]:
    """Every check `garuda doctor` runs, as diagnostics."""
    from garuda.agents.setup import prepare_runtime_catalog

    out = _global_settings_diagnostics()
    if out:
        # Invalid trust settings must not turn into a default/empty catalog and
        # authorize probes. State diagnostics remain safe and useful.
        return out + _state_diagnostics()
    config, resolved = _config_diagnostics(workspace)
    out += config
    targets = set(runtimes)
    fallbacks: set[str] = set()
    if resolved is not None:
        roles = resolved.config.get("roles", {}).values()
        targets |= {r["harness"] for r in roles}
        targets |= set(resolved.config.get("harnesses", {}))
        # A role's fallback harnesses are used too (#680).
        fallbacks = {c["harness"] for r in roles for c in r.get("fallback", [])} - targets
        targets |= fallbacks
    catalog = prepare_runtime_catalog(str(workspace))
    unknown, targets = _requested_runtimes(catalog, runtimes, targets)
    out += unknown
    out += _harness_diagnostics(catalog, targets, login_run=login_run,
                                fallback_only=frozenset(fallbacks))
    if resolved is not None:
        out += readonly_tier_diagnostics(resolved.config.get("harnesses", {}))
    out += _notify_diagnostics()
    out.append(_keep_awake_diagnostic())
    out += _state_diagnostics()
    return out


def readonly_tier_diagnostics(harnesses: dict) -> list[Diagnostic]:
    """Which read-only tier each harness that sets ``readonly_without_docker`` would
    use (#1137); a harness without the setting reports nothing new."""
    from garuda.workspace.confined_acp import readonly_tier

    out = []
    for name, spec in sorted((harnesses or {}).items()):
        if not isinstance(spec, dict) or "readonly_without_docker" not in spec:
            continue
        tier = readonly_tier(spec, name)
        if tier == "docker":
            out.append(diagnostic("readonly.docker", f"{name}: read-only steps run in Docker "
                                  "confinement (readonly_without_docker is ignored)", harness=name))
        elif tier == "separated":
            out.append(diagnostic("readonly.separated", f"{name}: read-only flow steps run "
                                  "separated on a throwaway copy of the workspace, not confined",
                                  harness=name))
        else:
            out.append(diagnostic("readonly.separated_unsupported",
                                  f"{name}: readonly_without_docker is not supported; read-only "
                                  "steps refuse without a confinement image", level="warning",
                                  harness=name))
    return out


def _notify_diagnostics() -> list[Diagnostic]:
    """Whether flow notifications are on (#1048): sink names only, never the URL."""
    from garuda.flows.notify import load_settings

    try:
        settings = load_settings(strict=True)
    except Exception:
        return []  # reported as settings.invalid by the global settings check
    if settings is None:
        return [diagnostic("notify.off", "notify: not configured (flows notify nobody)")]
    return [diagnostic("notify.configured",
                       f"notify: {' and '.join(settings.sinks)} configured; "
                       "`garuda notify test` sends a test event")]


def _keep_awake_diagnostic() -> Diagnostic:
    """Whether a sleep inhibitor for ``flows.keep_awake`` is on PATH; info only."""
    import sys

    from garuda.runtime import keep_awake

    state = "on" if keep_awake.enabled() else "off"
    found = keep_awake.tool()
    if found:
        return diagnostic("keep_awake.available",
                          f"sleep inhibitor {found} found; flows.keep_awake is {state}")
    wanted = ("caffeinate" if sys.platform == "darwin"
              else "systemd-inhibit" if sys.platform.startswith("linux") else None)
    message = (f"no sleep inhibitor ({wanted}) on PATH; flows.keep_awake is {state}" if wanted
               else f"no sleep inhibitor is supported on {sys.platform}; flows.keep_awake is {state}")
    return diagnostic("keep_awake.unavailable", message, tool=wanted or "a supported inhibitor")


# --- init ---------------------------------------------------------------------------


def available_harnesses(catalog) -> list[str]:
    """Harnesses whose executable is on PATH; a name lookup, never a probe."""
    found = []
    for manifest in catalog.registry.manifests:
        if manifest.kind.value == "native":
            continue
        if manifest.runtime_id in catalog.registry.disabled_ids or not manifest.command:
            continue
        binary = manifest.command[0]
        if (os.path.isabs(binary) and os.access(binary, os.X_OK)) or shutil.which(binary):
            found.append(manifest.runtime_id)
    return found


#: The commands a read-only role on Claude Code may run without asking when no
#: confinement image is configured. Exact commands, not globs, for git: a
#: pattern cannot exclude ``git diff --output=FILE`` (which writes) or
#: ``git grep -O CMD`` (which runs a program); ``ls`` and ``grep`` have neither.
#: Everything else asks, and inside a flow nobody answers, so it is denied.
GUARDRAIL_ALLOW = ("git status", "git status --short", "git diff", "git diff --stat",
                   "git diff --cached", "git log --oneline", "git show --stat", "ls", "ls *",
                   "grep *")
#: Where building and naming a confinement image is described.
CONFINEMENT_DOCS = ("https://darshan2104.github.io/Garuda-openagent/workflows/roles/"
                    "#read-only-roles-run-in-docker")
_NO_EDITS_ROLES = ("scout", "planner", "reviewer")
#: The roles ``garuda init`` proposes.
_PROPOSED_ROLES = frozenset({*_NO_EDITS_ROLES, "coder"})


def _guardrail_flows() -> dict:
    """The packaged flows that have ``write_policy: no-edits`` steps, without it.

    A no-edits step on an external harness runs only in Docker confinement, so
    without an image those packaged flows could not start; these copies run the
    read-only roles under the ask-first guardrail instead. A packaged flow with
    no no-edits step (``research``, whose roles init does not propose) is not
    copied: it needs no copy. Nor is one that names a role init does not propose
    (``dual-review`` and ``team-build`` name ``second-reviewer``, ``qa`` or
    ``lead``, #1135, and ``split-build-review`` names ``lead``): a copy naming
    undefined roles would make the proposed file invalid. Nor is one that needs
    a setting that is off by default (:func:`garuda.flows.packaged.needed_settings`):
    a ``signoff`` step (``gated-build``, #1142) or a ``delegate`` step with
    ``mode: edit`` (``split-build-review``, #1136). A copy is refused while
    ``approvals.signoff_steps`` or ``approvals.parallel_edits`` is off
    (``config.signoff_disabled``, ``config.parallel_edits_disabled``), so it too
    would make the proposed file invalid.
    """
    from garuda.flows.packaged import FLOWS, needed_settings, required_roles

    return {name: {**flow, "steps": [{k: v for k, v in step.items() if k != "write_policy"}
                                     for step in flow["steps"]],
                   "description": f"{flow['description']} Read-only steps are a guardrail here, "
                                  "not Docker confinement."}
            for name, flow in FLOWS.items()
            if any(step.get("write_policy") == "no-edits" for step in flow["steps"])
            and set(required_roles(flow)) <= _PROPOSED_ROLES
            and not needed_settings(flow, None)}


def init_proposal(catalog, *, models: dict[str, str] | None = None,
                  existing: dict | None = None) -> tuple[dict, list[str]]:
    """The proposed user garuda.yaml and the lines that explain it.

    Every role is on Claude Code when it is installed. Its read-only roles
    (scout, planner, reviewer) are confined ``no-edits`` roles when ``existing``
    (the current user file) names a confinement image for it; otherwise they
    take the guardrail shape that runs unconfined: Claude Code's ``default``
    mode, which asks before every edit or command outside a short read-only
    ``approvals.allow`` list, and the packaged flows without no-edits steps.
    Without Claude Code, roles are spread over the harnesses found, as before.
    """
    from garuda.config import garuda_yaml as gy

    harnesses = available_harnesses(catalog)
    models = models or {}
    notes = []
    if "claude" in harnesses:
        builder = thinker = "claude"
    else:
        builder = next((h for h in ("codex", "claude") if h in harnesses), None) or (
            harnesses[0] if harnesses else "native")
        thinker = next((h for h in ("claude", "codex") if h in harnesses), None) or builder
        notes.append("note: Claude Code (claude-agent-acp) was not found on PATH, so the roles "
                     "use the harnesses that were; install it and run `garuda init` again to "
                     "put every role on Claude")
    harness_config = ((existing or {}).get("harnesses") or {}).get(thinker) or {}
    guardrail = thinker == "claude" and "confinement" not in harness_config
    if guardrail:
        def read_only() -> dict:
            return {"harness": thinker, "permissions": "smart", "harness_mode": "default",
                    "approvals": {"allow": list(GUARDRAIL_ALLOW)}}

        roles = {"scout": read_only(), "planner": read_only(), "coder": {"harness": builder},
                 "reviewer": read_only()}
    else:
        roles = {
            "scout": {"harness": thinker, "permissions": "readonly", "write_policy": "no-edits"},
            "planner": {"harness": thinker, "permissions": "smart", "write_policy": "no-edits"},
            "coder": {"harness": builder},
            "reviewer": {"harness": thinker, "permissions": "smart", "write_policy": "no-edits"},
        }
    for role in roles.values():
        if models.get(role["harness"]):
            role["model_id"] = models[role["harness"]]
    proposal: dict = {"version": 1, "defaults": {"role": "coder"}}
    if harness_config and "confinement" in harness_config:
        # Keep the image the confined roles need; writing without it would refuse them.
        proposal["harnesses"] = {thinker: harness_config}
    proposal["roles"] = roles
    if guardrail:
        proposal["flows"] = _guardrail_flows()
    doc = gy.parse(proposal)
    lines = [f"harnesses found: {', '.join(harnesses) or 'none (native only)'}"]
    for name, role in roles.items():
        lines.append(f"role {name}: {role['harness']}, model "
                     f"{role.get('model_id', 'unknown (the harness default)')}")
    for flow, counts in FLOW_INVOCATIONS.items():
        parts = ", ".join(f"{role} ×{n}" for role, n in counts.items())
        lines.append(f"flow {flow}: at most {sum(counts.values())} invocations ({parts}); "
                     "cost unknown")
    if guardrail:
        lines.append(
            f"note: {', '.join(_NO_EDITS_ROLES)} are read-only by a guardrail, NOT by Docker "
            "confinement: they run in Claude Code's default mode, which asks before every edit "
            "and every command outside approvals.allow, and nobody answers inside a flow, so "
            "those asks are denied. The packaged flows with no-edits steps are copied here "
            "without `write_policy: no-edits`, which needs confinement. For enforced read-only roles, "
            "build an image with Claude Code installed and logged in, set "
            "harnesses.claude.confinement.image in this file, and run `garuda init` again "
            f"(see {CONFINEMENT_DOCS})")
    elif "confinement" in harness_config:
        lines.append(f"note: {', '.join(_NO_EDITS_ROLES)} are no-edits roles confined by "
                     f"{harness_config['confinement']['image']} (harnesses.{thinker}.confinement)")
    else:
        # A no-edits role on an external (ACP) harness runs read-only, which Garuda
        # enforces only inside a Docker confinement image; without one it is refused
        # at launch (workspace.readonly_unenforced). Say so before the first run does.
        kinds = {m.runtime_id: m.kind.value for m in catalog.registry.manifests}
        for harness in dict.fromkeys(role["harness"] for role in roles.values()):
            confined = [name for name, role in roles.items() if role["harness"] == harness
                        and role.get("write_policy") == "no-edits"]
            if confined and kinds.get(harness) == "acp":
                lines.append(f"note: {', '.join(confined)} are no-edits roles; on {harness} they run "
                             f"only with a Docker confinement image (harnesses.{harness}.confinement"
                             ".image), otherwise they are refused at launch")
    return doc, lines + notes


def project_proposal(workspace) -> tuple[dict, list[str]]:
    """Checks proposed from marker files; nothing is opened or run."""
    from garuda.config import garuda_yaml as gy
    from garuda.runtime.selection.constraints import detect_repo_traits

    markers = tuple(name for names, _ in MARKER_CHECKS for name in names)
    traits = detect_repo_traits(workspace, markers=markers)
    found = set(traits.marker_files)
    checks, lines = [], []
    for names, check in MARKER_CHECKS:
        hit = next((n for n in names if n in found), None)
        if hit and check not in checks:
            checks.append(check)
            lines.append(f"check `{check}` (from {hit})")
    return gy.parse({"version": 1, **({"checks": checks} if checks else {})}), lines


# --- config show ----------------------------------------------------------------------


def config_show(workspace) -> list[str]:
    from garuda.config import garuda_yaml as gy

    resolved = gy.load_effective(workspace)
    if resolved is None:
        return ["No garuda.yaml (user or project). `garuda init` proposes one."]
    lines = [gy.dump(resolved.config).rstrip(), "", "# where each value came from"]
    lines += [f"# {key}: {source}" for key, source in sorted(resolved.provenance.items())]
    if resolved.withheld:
        lines.append(f"# withheld until trusted: {', '.join(resolved.withheld)}")
    return lines


def config_show_json(workspace) -> dict:
    """``garuda config show --json``: the same effective config as ``config_show``."""
    from garuda.config import garuda_yaml as gy

    resolved = gy.load_effective(workspace)
    if resolved is None:
        return {"config": None, "provenance": {}, "withheld": []}
    return {"config": resolved.config, "provenance": dict(sorted(resolved.provenance.items())),
            "withheld": list(resolved.withheld)}


def write_file(path: Path, text: str) -> Path | None:
    """Write ``text`` to ``path`` atomically; returns the backup made, if any."""
    import datetime as _dt

    backup = None
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        backup.write_bytes(path.read_bytes())
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return backup
