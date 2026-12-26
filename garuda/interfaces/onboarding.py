"""`garuda init`, `garuda doctor` and `garuda config show` (plan task C.4, #158).

- ``doctor`` reports configuration (with provenance), the harnesses your
  roles use — executable, version, login and capabilities — and the leases,
  capacity slots and worktrees Garuda holds. It probes only harnesses a role
  or ``--runtime`` names: nothing is probed because another one is selected.
- ``init`` proposes ``scout``, ``planner``, ``coder`` and ``reviewer`` roles on
  harnesses whose executable is present (no probe runs), with models left
  unknown unless you name them, and the worst-case invocations of each
  packaged flow. It writes only after you confirm.
- ``init --flows NAME[,NAME...]`` (or ``all``) adds every role and opt-in setting
  the chosen packaged flows need, with each reviewer on another harness or model
  than the roles it reviews when what is installed allows it (#1173).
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
    from garuda.triggers import settings as triggers

    check("triggers", triggers.load)
    from garuda.flows import orchestrate, protections
    from garuda.flows.branching import parse_flows_settings

    # One ``flows`` entry, four readers: each validates its own key and accepts the others'.
    flows = settings.get(keep_awake.SETTINGS_KEY)
    check("flows", lambda: (parse_flows_settings(flows), keep_awake.parse_settings(flows),
                            protections.parse_settings(flows), orchestrate.parse_settings(flows)))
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


#: How long `garuda doctor` waits for a login check that first finishes a login refresh. It
#: exits after one check, so it cannot read a late answer at the next one (#1257).
REFRESH_WAIT_SEC = 30.0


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
    from garuda.acp.login_probe import LoginState, cached_reason, probe_login
    from garuda.acp.login_refresh import can_refresh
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
        refreshes = manifest.auth_probe is not None and can_refresh(manifest.auth_probe.argv)
        wait = max(probe_timeout, REFRESH_WAIT_SEC) if refreshes else probe_timeout
        state = probe_login(manifest, timeout=wait, run=login_run)
        argv = " ".join(manifest.auth_probe.argv) if manifest.auth_probe else ""
        head = f"{rid} {record.version} at {record.executable} (capabilities: {caps})"
        if state is LoginState.AUTHENTICATED:
            out.append(diagnostic("harness.ok", f"{head}; logged in"))
        elif state is LoginState.LOGGED_OUT:
            out.append(diagnostic("harness.logged_out", f"{head}; logged out{note}", level=blocking,
                                  login=manifest.login.instructions or "see its docs"))
        elif state is LoginState.TIMEOUT:
            out.append(diagnostic("harness.login_timeout", f"{head}; login check timed out",
                                  level="warning", argv=argv, timeout=int(wait)))
        elif state is LoginState.FAILED:
            out.append(diagnostic("harness.login_probe_failed", f"{head}; login check failed",
                                  level="warning", argv=argv))
        elif state is LoginState.UNRECOGNIZED:
            out.append(diagnostic("harness.login_unrecognized",
                                  f"{head}; login check answered unexpectedly",
                                  level="warning", argv=argv))
        elif state is LoginState.CANNOT_TELL:
            why = cached_reason(manifest) or "its login may be being refreshed"
            out.append(diagnostic("harness.login_unknown", f"{head}; login not checked: {why}",
                                  level="warning"))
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
    out += _trigger_diagnostics(workspace)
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


def _trigger_diagnostics(workspace) -> list[Diagnostic]:
    """Whether triggers are on and their timer really runs (#1279)."""
    from garuda.triggers import view
    from garuda.triggers.store import default_root

    try:
        return view.diagnostics(workspace, default_root())
    except Exception as exc:  # a report never stops the other checks
        return [diagnostic("triggers.timer_broken", f"triggers cannot be checked: {exc}",
                           level="error")]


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
    would make the proposed file invalid. So would ``orchestrate`` (#1241) while
    ``flows.orchestrate`` is off (``config.orchestrate_disabled``).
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


def _thinker_builder(harnesses: list[str]) -> tuple[str, str]:
    """The harness of the read-only roles and of the coder: both Claude Code when it is
    found, otherwise spread over the harnesses that were (``native`` with none)."""
    if "claude" in harnesses:
        return "claude", "claude"
    builder = next((h for h in ("codex", "claude") if h in harnesses), None) or (
        harnesses[0] if harnesses else "native")
    thinker = next((h for h in ("claude", "codex") if h in harnesses), None) or builder
    return thinker, builder


def _guardrail_role(harness: str) -> dict:
    """A read-only role by the ask-first guardrail: Claude Code's ``default`` mode with
    the short read-only ``approvals.allow`` list."""
    return {"harness": harness, "permissions": "smart", "harness_mode": "default",
            "approvals": {"allow": list(GUARDRAIL_ALLOW)}}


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
    thinker, builder = _thinker_builder(harnesses)
    if "claude" not in harnesses:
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


# --- init --flows (#1173) --------------------------------------------------------------

#: Every role a packaged flow names, in the order ``init --flows`` proposes them.
_FLOW_ROLE_ORDER = ("scout", "planner", "coder", "reviewer", "lead", "researcher", "citer",
                    "second-reviewer", "qa")
#: The roles of the ``research`` delegate step: ``claude`` roles with ``permissions:
#: smart`` only (``flow.delegate_role_unsupported``).
_RESEARCH_ROLES = ("lead", "researcher", "citer")
#: The comment written above each opt-in setting a chosen flow needs.
SETTING_COMMENTS = {
    "approvals.signoff_steps": (
        "Turns on sign-off steps: gated-build stops after the plan and waits for your "
        "yes (`garuda flow signoff`) before the build spends any quota."),
    "approvals.parallel_edits": (
        "Turns on parallel editing: split-build-review's lead splits the task, coders edit "
        "their own copies of the workspace at once, and Garuda combines their changes."),
    # In the user-level settings.yaml, which init never writes: named, not set.
    "flows.orchestrate": (
        "It turns on orchestrate steps and goes in your user-level settings.yaml "
        "(~/.agent/settings.yaml) as `flows: {orchestrate: true}`; init does not write that "
        "file."),
}


class FlowsRefused(ValueError):
    """``init --flows`` cannot propose what was asked; ``code`` names why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def parse_flows(value: str) -> list[str]:
    """The packaged flows ``--flows`` names, in packaged order; ``all`` is every one.

    Raises :class:`FlowsRefused` (``init.flows_unknown``) for a name that is not a
    packaged flow, listing the valid names."""
    from garuda.flows.packaged import FLOWS

    names = [name.strip() for name in value.split(",") if name.strip()]
    valid = f"valid: {', '.join(FLOWS)}, or all"
    if not names:
        raise FlowsRefused("init.flows_unknown", f"--flows names no flow ({valid})")
    unknown = [name for name in names if name != "all" and name not in FLOWS]
    if unknown:
        raise FlowsRefused("init.flows_unknown", f"--flows names {', '.join(unknown)}, which "
                           f"{'is not a packaged flow' if len(unknown) == 1 else 'are not packaged flows'} "
                           f"({valid})")
    return [name for name in FLOWS if "all" in names or name in names]


def _reviews(flows: list[str]) -> list[tuple[str, str, str]]:
    """``(flow, reviewer, reviewed)`` for every required review of the chosen flows: the
    reviewer is the flow's last step's role, as the engine resolves it; an editing
    delegate step is reviewed as its lead and its worker, an orchestrate step as its
    lead and every agent."""
    from garuda.flows.orchestrate import step_roles
    from garuda.flows.packaged import FLOWS

    out = []
    for name in flows:
        steps = FLOWS[name]["steps"]
        for step in steps:
            review = step.get("review")
            if not review or not review.get("independent", True):
                continue
            spec = step.get("delegate") or {}
            reviewed = ([step["role"]] if "role" in step
                        else step_roles(step) if "orchestrate" in step
                        else [r for r in (spec.get("lead"), spec.get("worker")) if r])
            out += [(name, steps[-1]["role"], role) for role in reviewed]
    return out


def _identity(role: dict) -> tuple[str, str | None]:
    return role["harness"], role.get("model_id")


def _shown(identity: tuple[str, str | None]) -> str:
    harness, model = identity
    return f"{harness} · {model}" if model else f"{harness} (its default model)"


def _read_only_spec(role: dict) -> bool:
    return role.get("permissions") == "readonly" or role.get("write_policy") == "no-edits"


def _flow_copy(flow: dict, roles: dict) -> dict | None:
    """A copy of a packaged flow whose ``no-edits`` steps run guardrail roles, without
    their ``write_policy``; ``None`` when no step changes. A step whose role is not a
    guardrail role keeps ``no-edits`` (and so needs confinement)."""
    def guarded(step):
        return roles.get(step.get("role"), {}).get("harness_mode") == "default"

    steps = [{k: v for k, v in step.items() if k != "write_policy" or not guarded(step)}
             for step in flow["steps"]]
    if steps == flow["steps"]:
        return None
    return {**flow, "steps": steps,
            "description": f"{flow['description']} Read-only steps are a guardrail here, "
                           "not Docker confinement."}


def flows_proposal(catalog, flows: list[str], *, models: dict[str, list[str]] | None = None,
                   existing: dict | None = None) -> tuple[dict, list[str], str]:
    """``garuda init --flows``: :func:`init_proposal` plus every role, opt-in setting
    and independent reviewer the chosen packaged flows need (#1173).

    Returns the proposed document, the lines that explain it and the text to write
    (the document with a comment on each opt-in setting and, when no independent
    reviewer can be found, the ``independent: false`` waiver as a commented-out hint).
    ``models`` maps a harness to up to two model ids: the second, when given, is the
    reviewer's. Raises :class:`FlowsRefused` for a flow that cannot run on any
    harness found.
    """
    from garuda.config import garuda_yaml as gy
    from garuda.flows.packaged import FLOWS, SETTINGS_YAML, needed_settings, required_roles

    models = {h: list(dict.fromkeys(ids)) for h, ids in (models or {}).items() if ids}
    first = {h: ids[0] for h, ids in models.items()}
    harnesses = available_harnesses(catalog)
    if "research" in flows and "claude" not in harnesses:
        raise FlowsRefused("init.flow_unsupported", "research runs its lead, researcher and citer "
                           "only as claude roles, and Claude Code (claude-agent-acp) was not "
                           "found on PATH; install it and run init again, or leave research out")
    if "split-build-review" in flows and not harnesses:
        raise FlowsRefused("init.flow_unsupported", "split-build-review runs its lead and coders "
                           "only on a harness (ACP), and none was found on PATH; install one and "
                           "run init again, or leave split-build-review out")
    base, base_lines = init_proposal(catalog, models=first, existing=existing)
    thinker, builder = _thinker_builder(harnesses)
    images = {h: spec for h, spec in ((existing or {}).get("harnesses") or {}).items()
              if isinstance(spec, dict) and "confinement" in spec}
    guardrail = thinker == "claude" and thinker not in images
    roles = {name: dict(role) for name, role in base["roles"].items()}
    parallel_members = {role for name in flows for step in FLOWS[name]["steps"]
                        for role in step.get("parallel") or ()}

    def with_model(role: dict, model: str | None = None) -> dict:
        model = model or first.get(role["harness"])
        return {**role, "model_id": model} if model else role

    needed = {role for name in flows for role in required_roles(FLOWS[name])}
    for name in _FLOW_ROLE_ORDER:
        if name not in needed or name in roles:
            continue
        if name == "lead":
            role = (_guardrail_role(thinker) if guardrail else
                    {"harness": "claude" if "research" in flows else thinker,
                     "permissions": "smart"})
        elif name in _RESEARCH_ROLES:
            role = {"harness": "claude", "permissions": "smart"}
        else:  # second-reviewer, qa: members of a parallel group
            role = {"harness": thinker, "permissions": "readonly"}
        roles[name] = with_model(role)
    if "reviewer" in parallel_members and not guardrail:
        # A parallel member on an external harness must be permissions: readonly.
        roles["reviewer"] = {**roles["reviewer"], "permissions": "readonly"}

    def moved(name: str, harness: str) -> dict:
        """``name`` as a role on ``harness``, which is never a guardrail harness here."""
        if name == "coder":
            role = {"harness": harness}
        elif name == "lead":
            role = {"harness": harness, "permissions": "smart"}
        else:
            role = {"harness": harness, "write_policy": "no-edits",
                    "permissions": "readonly" if name in parallel_members else "smart"}
        return with_model(role)

    # Review independence: each reviewer must run as another harness or model than
    # every role it reviews (flow.review_not_independent).
    reviews = _reviews(flows)
    lines = [base_lines[0]]
    waived: list[tuple[str, str, str]] = []
    for reviewer in dict.fromkeys(r for _, r, _ in reviews):
        reviewed = list(dict.fromkeys(rd for _, r, rd in reviews if r == reviewer))
        mine = _identity(roles[reviewer])
        if all(_identity(roles[rd]) != mine for rd in reviewed):
            continue
        harness = mine[0]
        others = [h for h in dict.fromkeys([builder, "codex", "claude", *harnesses])
                  if h in harnesses and h != harness]
        if len(models.get(harness, [])) > 1:
            # A second model on the same harness: the reviewer's (`--model H=A --model H=B`).
            roles[reviewer] = {**roles[reviewer], "model_id": models[harness][1]}
        elif others:
            # The reviewed roles move to another harness, unless one of them must stay on
            # Claude (research's lead): then the reviewer moves instead.
            other = others[0]
            if any(rd in _RESEARCH_ROLES and "research" in flows for rd in reviewed):
                roles[reviewer] = moved(reviewer, other)
            else:
                for rd in reviewed:
                    if _identity(roles[rd]) == mine:
                        roles[rd] = moved(rd, other)
        if any(_identity(roles[rd]) == _identity(roles[reviewer]) for rd in reviewed):
            # One harness and one model: no independent reviewer can be proposed.
            waived += [(f, r, rd) for f, r, rd in reviews if r == reviewer]

    settings = {}
    for name in flows:
        for setting in needed_settings(FLOWS[name], None):
            settings.setdefault(setting, []).append(name)
    #: Settings init cannot write (they are in settings.yaml) that are off now.
    elsewhere = {setting: names for setting, names in settings.items() if setting in SETTINGS_YAML}
    settings = {setting: names for setting, names in settings.items() if setting not in elsewhere}
    off = {setting: names for setting, names in elsewhere.items()
           if not all(needed_settings(FLOWS[name], None)[setting] for name in names)}
    not_copied = {name for names in off.values() for name in names}

    proposal: dict = {"version": 1, "defaults": {"role": "coder"}}
    used = {role["harness"] for role in roles.values()}
    kept = {h: spec for h, spec in images.items() if h in used}
    if kept:
        proposal["harnesses"] = kept
    if settings:
        proposal["approvals"] = {key.split(".", 1)[1]: True for key in settings}
    proposal["roles"] = {name: roles[name] for name in _FLOW_ROLE_ORDER if name in roles}
    copies = {}
    if guardrail:
        wanted = set(_guardrail_flows()) | set(flows)
        for name, flow in FLOWS.items():
            # A copy of a flow whose settings.yaml switch is off makes the file invalid.
            if name in wanted and name not in not_copied \
                    and (copy := _flow_copy(flow, roles)) is not None:
                copies[name] = copy
        proposal["flows"] = copies
    doc = gy.parse(proposal)

    lines.append(f"flows: {', '.join(flows)}")
    for name, role in doc["roles"].items():
        lines.append(f"role {name}: {role['harness']}, model "
                     f"{role.get('model_id', 'unknown (the harness default)')}")
    for reviewer in dict.fromkeys(r for _, r, _ in reviews):
        if any(r == reviewer for _, r, _ in waived):
            continue
        reviewed = list(dict.fromkeys(rd for _, r, rd in reviews if r == reviewer))
        lines.append(f"independent review: {reviewer} runs as {_shown(_identity(roles[reviewer]))}; "
                     + "; ".join(f"{rd} as {_shown(_identity(roles[rd]))}" for rd in reviewed))
    for setting, names in settings.items():
        lines.append(f"setting {setting}: true (for {', '.join(names)}). "
                     f"{SETTING_COMMENTS[setting]}")
    for setting, names in off.items():
        lines.append(f"NOT SET {setting}: true (for {', '.join(names)}). "
                     f"{SETTING_COMMENTS[setting]} Set it, then run init again with the same "
                     "--flows")
    # The base lines after its role lines: the invocations and the notes, less the
    # per-harness confinement note, which is written again below for every role.
    lines += [line for line in base_lines[1:] if not line.startswith("role ")
              and "run only with a Docker confinement image" not in line]
    if waived:
        harness = sorted({roles[r]["harness"] for _, r, _ in waived})[0]
        lines.append(
            f"NOT INDEPENDENT: only one harness ({harness}) and one model were found, so "
            "the reviewer would run as the same harness and model as the roles it reviews in "
            f"{', '.join(dict.fromkeys(f for f, _, _ in waived))}; those flows stop before any "
            "session (flow.review_not_independent). Install a second harness, or name a "
            f"second model for the reviewer (`--model {harness}=MODEL --model {harness}="
            "REVIEWER_MODEL`), and run init again. The documented `independent: false` "
            "waiver is at the end of the file, commented out: nothing is waived unless you "
            "add it yourself")
    kinds = {m.runtime_id: m.kind.value for m in catalog.registry.manifests}
    readonly_steps = {step.get("role") for name in flows
                      for step in (copies.get(name) or FLOWS[name])["steps"]
                      if step.get("write_policy") == "no-edits"}
    for harness in dict.fromkeys(role["harness"] for role in doc["roles"].values()):
        if harness in kept or kinds.get(harness) != "acp":
            continue
        confined = [name for name, role in doc["roles"].items() if role["harness"] == harness
                    and role.get("harness_mode") != "default"
                    and (_read_only_spec(role) or name in readonly_steps)]
        if confined:
            lines.append(f"note: {', '.join(confined)} {'runs' if len(confined) == 1 else 'run'} "
                         f"read-only on {harness}, which needs a Docker confinement image "
                         f"(harnesses.{harness}.confinement.image); without one, a flow that "
                         f"uses {'it' if len(confined) == 1 else 'them'} is refused before any "
                         "session (workspace.readonly_unenforced)")
            if guardrail and harness != thinker:
                lines.append(f"note: to keep {', '.join(confined)} on {thinker} instead, name "
                             f"a second model for the reviewer (`--model {thinker}=MODEL "
                             f"--model {thinker}=REVIEWER_MODEL`) and run init again")
    shown_flows = "all" if flows == list(FLOWS) else ",".join(flows)
    if guardrail and parallel_members & set(doc["roles"]):
        guarded_member = "reviewer" in parallel_members and (
            doc["roles"]["reviewer"].get("harness_mode") == "default")
        lines.append(
            f"note: {' and '.join(n for n in ('dual-review', 'team-build') if n in flows)} "
            f"{'runs its' if len([n for n in ('dual-review', 'team-build') if n in flows]) == 1 else 'run their'} "
            "parallel members as permissions: readonly roles, which need Docker confinement"
            + ("; in dual-review that includes reviewer, which is a guardrail role here"
               if guarded_member else "")
            + ": set harnesses.claude.confinement.image in this file and run `garuda init "
            f"--flows {shown_flows}` again")

    text = gy.dump(doc)
    for setting in settings:
        key = setting.split(".", 1)[1]
        comment = "".join(f"  # {part}\n" for part in _wrap(SETTING_COMMENTS[setting]))
        text = text.replace(f"\n  {key}: true\n", f"\n{comment}  {key}: true\n", 1)
    if waived:
        text += _waiver_hint(waived)
    return doc, lines, text


def _wrap(text: str, width: int = 84) -> list[str]:
    import textwrap

    return textwrap.wrap(text, width)


def _waiver_hint(waived: list[tuple[str, str, str]]) -> str:
    """The documented ``independent: false`` waiver, as comments only."""
    from garuda.flows.packaged import FLOWS

    out = ["",
           "Review independence is not possible with the harnesses and models found: each",
           "reviewer below would run as the same harness and model as the roles it reviews,",
           "and these flows stop before any session (flow.review_not_independent). To run one",
           "anyway, with its review labelled not independent, copy the flow into `flows:`",
           "(`garuda config show --flow NAME`, unless it is already in this file) and add",
           "`independent: false` to its review, for example:"]
    for name in dict.fromkeys(f for f, _, _ in waived):
        for index, step in enumerate(FLOWS[name]["steps"]):
            review = step.get("review")
            if review:
                waiver = ", ".join(f"{k}: {v}" for k, v in {**review, "independent": "false"}.items())
                out.append(f"  flows.{name}.steps[{index}] ({step['id']}): review: {{{waiver}}}")
    return "".join(f"# {line}\n" if line else "\n" for line in out)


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
