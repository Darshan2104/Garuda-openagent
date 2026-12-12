"""Shared foreground role-run setup and execution used by CLI and starters.

Legacy CLI rendering helpers remain in main; the setup and dispatch sequence
has one owner here, including runtime/role selection and native/ACP routing.
"""

from __future__ import annotations

import contextlib
import math
import os

from garuda.core.events import EventStore

#: Run modes whose completion gates exist only in the native loop. On an ACP
#: harness they would be silently dropped, so the CLI refuses them as the SDK
#: does (``sdk.options_unsupported``).
NATIVE_ONLY_MODES = ("eval", "rigorous")
#: The refusal code of a native-only ``--mode`` on an ACP runtime.
MODE_REFUSAL_CODE = "run.options_unsupported"


def acp_limit_refusal(args, runtime_id: str) -> str | None:
    """Why a run limit, option or mode cannot be enforced on the ACP runtime, else None.

    Shared by the foreground run and `--bg` admission (#712), so a queued
    run is refused immediately with the same message a foreground run gives.
    A native-only ``--mode`` (eval, rigorous) is refused with its own code,
    ``run.options_unsupported``, which leads the message.
    """
    mode = getattr(args, "mode", None)
    if mode in NATIVE_ONLY_MODES:
        # Run-mode gates (judge, acceptance contract, evidence) run in the native
        # loop only; the harness would run ungated while the run read as eval.
        return (f"{MODE_REFUSAL_CODE}: --mode {mode} cannot be applied on the ACP runtime "
                f"'{runtime_id}': run-mode gates exist only in the native loop. Use "
                "--runtime native (or a native role), or --mode interactive or readonly")
    if (getattr(args, "max_run_tokens", None), getattr(args, "max_run_cost_usd", None)) != (None, None):
        # The external agent makes its own model calls; Garuda cannot
        # admit or settle them, so a cap here would be a silent no-op.
        return (f"--max-run-tokens/--max-run-cost-usd cannot be enforced on the "
                f"ACP runtime '{runtime_id}'; they bound the native run tree only "
                "(use --runtime native)")
    if getattr(args, "max_turns", None) is not None:
        # One ACP prompt is one Garuda turn; the harness runs its own
        # tool loop, so a turn cap would be a silent no-op (#701).
        return (f"--max-turns cannot be enforced on the ACP runtime "
                f"'{runtime_id}'; the harness runs its own tool loop inside one "
                "Garuda turn (bound the run with --deadline-sec, or use --runtime native)")
    deadline = getattr(args, "deadline_sec", None)
    if deadline is not None and not (math.isfinite(deadline) and deadline > 0):
        return ("--deadline-sec must be a finite number of seconds > 0 on the "
                f"ACP runtime '{runtime_id}'")
    if getattr(args, "mcp_config", None):
        # The harness gets no MCP servers from Garuda, so an explicit config
        # (and any required server in it) would be dropped silently (#661),
        # as the SDK's `sdk.options_unsupported` refusal says.
        return (f"--mcp-config cannot be applied on the ACP runtime '{runtime_id}': "
                "Garuda does not forward MCP servers to an external harness. Configure "
                "them in the harness, use --runtime native, or leave it unset")
    return None


def acp_refusal_code(refusal: str) -> str:
    """The session code of an :func:`acp_limit_refusal` message."""
    if refusal.startswith(f"{MODE_REFUSAL_CODE}:"):
        return MODE_REFUSAL_CODE
    return "run.acp_limit_unenforceable"


def logged_out_message(catalog, runtime_id: str, role: str | None) -> str:
    """Why a run on a logged-out harness refuses, with its own login hint (#739)."""
    manifest = next((m for m in catalog.registry.manifests if m.runtime_id == runtime_id), None)
    hint = (manifest.login.instructions if manifest is not None else "") or \
        "log in with the harness's own CLI"
    subject = (f"role {role} runs on {runtime_id}, which is" if role
               else f"runtime {runtime_id} is")
    return f"{subject} not logged in. {hint}"


def login_refusal(catalog, runtime_id: str, role: str | None) -> str | None:
    """``harness.logged_out: ...`` when a fresh login check says so, else None.

    Background admission runs it so a queued run on a logged-out harness is
    refused at once, with the foreground's message (#739). Only the documented
    logged-out answer refuses; an unknown, failed or timed-out check does not.
    """
    from garuda.acp.login_probe import LoginState, probe_login

    manifest = next((m for m in catalog.registry.manifests if m.runtime_id == runtime_id), None)
    if manifest is None or manifest.auth_probe is None:
        return None
    if probe_login(manifest, cache_ttl=0) is not LoginState.LOGGED_OUT:
        return None
    return f"harness.logged_out: {logged_out_message(catalog, runtime_id, role)}"


def _settle_background_refusal(args, refusal: str,
                               code: str = "run.acp_limit_unenforceable") -> None:
    """Settle a background worker's session as refused, with the reason (#724).

    Admission refuses what it can resolve; a runtime chosen only when the
    worker runs (an enabled classifier), or a harness logged out after
    admission (#739), is refused here, and the queued session reads
    ``refused`` with the foreground's message instead of a bare ``failed``.
    A session another path already settled keeps its outcome; only a missing
    ``error_code`` is added.
    """
    session_id = getattr(args, "_session_id", None)
    store = getattr(args, "_store", None)
    if session_id is None or store is None or not getattr(args, "_queue_claim", False):
        return
    from garuda.runtime import session_state

    meta = store.load_meta(session_id) or {}
    update = {}
    if not meta.get("error_code"):
        update.update({"error_code": code, "error_detail": refusal[:500]})
    work = (meta.get("state") or {}).get("work") if isinstance(meta.get("state"), dict) else None
    if work in session_state.ACTIVE_WORK:
        state = session_state.validate(
            {**session_state.interrupted(), "work": "stopped", "outcome": "refused"})
        update.update({"status": "refused", "state": state,
                       "background_refusal": code, "refusal_reason": refusal})
    if update:
        store.update_meta(session_id, update)


def _fork_role_refusal(args):
    """The refusal for ``--fork`` with a role whose harness is not native (#1150).

    ``--fork`` continues on the native runtime, so the config resolver sees
    ``--runtime native`` and reports a conflict on a flag the user never typed.
    Name ``--fork`` instead, as ``fork.source_not_native`` does.
    """
    from garuda.config.garuda_yaml import GarudaConfigError, load_effective

    role = getattr(args, "role", None)
    harness = None
    try:
        resolved = load_effective(getattr(args, "workspace", "."), cli_role=role)
        harness = ((resolved.config.get("roles") or {}).get(role) or {}).get("harness")
    except GarudaConfigError:
        pass
    named = f"role {role} ({harness})" if harness else f"role {role}"
    return GarudaConfigError(
        "fork.role_not_native", "--fork",
        f"{named} runs a coding harness, and context forks work on native sessions only "
        "and continue on the native runtime; use a native role or drop --role")


async def run_task(args) -> int:
    import sys

    from garuda.config.garuda_yaml import GarudaConfigError
    from garuda.core.session_fork import validate_fork_request
    from garuda.interfaces.main import (
        TASK_REQUIRED,
        _accept_session,
        _apply_role,
        _enable_consults,
        _finish_no_edits,
        _no_edits_requested,
        _plan_resume,
        _print_consult_line,
        _print_worktree_note,
        _require_in_place,
        _session_record,
        _session_tags,
        agent_selection,
        apply_isolation_default,
        check_garuda_config,
        isolation_refusal,
        run_acp_command,
        run_agent_task,
        task_text,
    )
    from garuda.workspace.paths import workspace_refusal

    fork = getattr(args, "fork", None)
    validate_fork_request(fork=fork, fork_at=getattr(args, "fork_at", None),
                          resume=getattr(args, "resume", None),
                          isolation=getattr(args, "isolation", None) or "shared")
    runtime_typed = getattr(args, "runtime", None) is not None
    if fork is not None:
        if getattr(args, "as_runtime", None) or getattr(args, "runtime", None) not in (None, "native"):
            raise ValueError("context fork requires the native runtime")
        args.runtime = "native"
    try:
        task = task_text(args)
    except OSError as exc:
        print(f"Error: task.file_unreadable: {exc}", file=sys.stderr)
        return 2
    if task is None:
        print(f"Error: {TASK_REQUIRED}", file=sys.stderr)
        return 1
    if getattr(args, "workspace_kind", "local") == "local":
        refusal = workspace_refusal(getattr(args, "workspace", "."))
        if refusal:
            print(f"Error: {refusal}", file=sys.stderr)
            return 2
    from garuda.workspace.factory import container_options_refusal

    refusal = container_options_refusal(getattr(args, "workspace_kind", "local"),
                                        getattr(args, "container", None),
                                        getattr(args, "container_workdir", None))
    if refusal:
        print(f"Error: {refusal}", file=sys.stderr)
        return 2
    # Run-tree spend caps (#405) are validated by the gate that will enforce them,
    # before any runtime is selected: an invalid cap never reaches a run.
    spend_caps = (getattr(args, "max_run_tokens", None), getattr(args, "max_run_cost_usd", None))
    if spend_caps != (None, None):
        from garuda.core.spend import SpendGate

        try:
            SpendGate(max_tokens=spend_caps[0], max_cost_usd=spend_caps[1])
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
    # garuda.yaml is validated — a conflict or invalid file refuses — before
    # tags, runtimes, models or the workspace are touched (C.1).
    try:
        resolved_config = check_garuda_config(args)
    except GarudaConfigError as exc:
        if fork is not None and not runtime_typed and exc.path == "--runtime":
            raise _fork_role_refusal(args) from exc
        raise
    args._config = resolved_config
    # Its `mode: docker` checks run after the agent: refuse now, before any quota
    # is spent, when Docker or a check image is missing (each check asks again).
    from garuda.core.acceptance import (
        checks_with_authority,
        docker_check_images,
        docker_checks_refusal,
    )

    if (getattr(args, "workspace_kind", "local") == "container"
            and checks_with_authority(resolved_config)):
        # Acceptance checks run against the host workspace path, which is not
        # the attached container's tree: they would pass or fail the wrong files.
        print("Error: verification.workspace_unsupported: acceptance checks (--check, "
              "garuda.yaml checks) run on the host workspace, which an attached container "
              "does not share; verify with task_complete verification_commands, which run "
              "inside the container", file=sys.stderr)
        return 2
    images = docker_check_images(checks_with_authority(resolved_config))
    refused = docker_checks_refusal(images) if images else None
    if refused is not None:
        print(f"Error: {refused[0]}: {refused[1]}", file=sys.stderr)
        return 2
    # An omitted --isolation takes garuda.yaml `sessions.isolation`; a run that
    # refuses the flag refuses the configured value too, naming where it came from.
    apply_isolation_default(args, resolved_config)
    if fork is not None:
        try:
            validate_fork_request(fork=fork, fork_at=getattr(args, "fork_at", None),
                                  resume=getattr(args, "resume", None), isolation=args.isolation)
        except ValueError as exc:
            raise ValueError(isolation_refusal(args, str(exc))) from None
    if (getattr(args, "isolation_source", None) is not None
            and getattr(args, "workspace_kind", "local") != "local"):
        from garuda.workspace.worktrees import WorktreeError

        raise WorktreeError("worktree.unsupported_kind", isolation_refusal(
            args, f"--isolation {args.isolation} needs a local workspace"))
    if getattr(args, "no_edits", False):
        _require_in_place(args)
        args.permission_mode = "readonly"
    # Session tags are resolved — or refused — before any runtime, model,
    # workspace or prompt exists (B.7).
    attached = None if getattr(args, "starter_record", None) is not None else _session_tags(args, task)
    args._attached = attached

    # Resolve policy before constructing a model, toolkit, workspace, or
    # provider adapter. The selected id is then handed to the matching
    # executor below; the native default is not an implicit bypass.
    from garuda.agents.setup import (
        prepare_runtime_catalog,
        select_initial_runtime_async,
        select_runtime,
    )
    from garuda.eval.costs import estimate_cost
    from garuda.interfaces.runtime_cli import NativeStartupFallback

    # P2's explicit opt-in router may choose a policy target first. P1 then
    # resolves and explains the initial owner from the same trusted registry;
    # its selected id is the executor below, never merely an audit record.
    runtime_catalog = prepare_runtime_catalog(args.workspace)
    cli_agent_requested = (getattr(args, "agent", None) is not None
                           or getattr(args, "agent_file", None) is not None)
    role_plan = _apply_role(args, resolved_config, runtime_catalog)
    args._role_plan = role_plan
    if getattr(args, "agent", None) is None:
        args.agent = "build"
    # How a resumed session continues (B.7) is decided before selection: a
    # session of an ACP runtime continues on it — by the agent's own reload
    # when that is proven for the adapter, otherwise through a brief — and
    # `--as` continues on another runtime through a brief.
    resume_plan = _plan_resume(args, runtime_catalog)
    if resume_plan is not None:
        if resume_plan.mode != "native" or getattr(args, "as_runtime", None):
            args.runtime = resume_plan.runtime_id
        if resume_plan.mode != "native":
            args.resume = None
        if resume_plan.mode == "brief":
            from garuda.context.tags import with_resume_brief
            from garuda.core.sessions import SessionStore

            attached = with_resume_brief(
                SessionStore(), resume_plan, os.path.realpath(args.workspace), attached
            )
            args._attached = attached
    args._resume_plan = resume_plan
    # `None` means the flag was omitted. Naming a runtime, including `native`,
    # is an explicit choice that routing rules and the classifier never override.
    runtime_named = args.runtime is not None
    requested_runtime = args.runtime if runtime_named else "native"
    if requested_runtime != "native":
        # Resolve aliases and the global disabled gate before selection turns
        # an explicit request into a candidate id. This preserves the public
        # fail-closed error for a disabled alias and avoids treating aliases as
        # unconfigured runtime ids in the generic selector.
        requested_runtime = runtime_catalog.registry.get(
            requested_runtime
        ).runtime_id
    if runtime_named and requested_runtime == "native":
        routed_runtime = "native"
    else:
        routed_runtime = select_runtime(args.workspace, requested_runtime)
    explicit_native = runtime_named and routed_runtime == "native"
    # This catalog is passed through selection and launch. That prevents a
    # selection probe from observing different trusted registry facts than the
    # executor it chooses. When no explicit, profile, or rule source selects,
    # an enabled trusted classifier may recommend one revalidated candidate
    # (#80); it runs before any executor exists and cannot start a runtime.
    from garuda.runtime.selection import HarnessLoggedOut

    try:
        initial_plan = await select_initial_runtime_async(
            workspace=args.workspace,
            task=task,
            catalog=runtime_catalog,
            agent=args.agent,
            mode=getattr(args, "mode", None) or "",
            explicit_runtime=(
                routed_runtime if routed_runtime != "native" or explicit_native else None
            ),
            workspace_kind=getattr(args, "workspace_kind", "local"),
            permission_ceiling=getattr(args, "permission_mode", None) or "smart",
            available_runtime_ids=(
                # An explicit, registry-authorized runtime must select its ACP
                # executor even when discovery has already reported a missing
                # binary. The ACP launch path then emits its established loud
                # installation error; it must never silently become native.
                frozenset({routed_runtime}) if routed_runtime != "native" else None
            ),
            cost_estimator=estimate_cost,
        )
    except HarnessLoggedOut as exc:
        # A run bound to a logged-out harness refuses, typed, before any
        # session or runtime exists; it never falls back to native (#668,
        # #739). A role's own `fallback:` chain was already walked by
        # `_apply_role`, so reaching here means no candidate could be taken.
        from garuda.runtime.roles import RoleRefused

        raise RoleRefused("harness.logged_out", logged_out_message(
            runtime_catalog, exc.runtime_id,
            role_plan.role if role_plan is not None else None)) from exc
    args.runtime = initial_plan.selection.selected
    from garuda.runtime.selection.explain import with_role_fallback

    args._initial_selection = with_role_fallback(initial_plan.selection, role_plan)
    args._initial_plan = initial_plan
    fallback_store = getattr(args, "_store", None)
    fallback_events = None
    if getattr(args, "runtime", "native") != "native":
        # Resolved before constructing any model, tools, or workspace state,
        # preserving the fail-closed disabled/alias policy on `garuda run`.
        # An ACP selection launches through the ACP path with the same
        # catalog; an alias of the native loop continues below. A refused
        # selection raises `RegistryError`, which `main()` reports as a
        # message with exit status 2 (`_run_with_runtime_gate`).
        from garuda.runtime.protocol import RuntimeKind

        selected = runtime_catalog.registry.get(args.runtime)
        if selected.kind is RuntimeKind.ACP:
            if cli_agent_requested and role_plan is not None and (
                role_plan.kind != "acp" or role_plan.runtime_id != selected.runtime_id
            ):
                from garuda.runtime.roles import RoleRefused

                raise RoleRefused("config.conflict",
                                  f"role {role_plan.role} resolved to {role_plan.runtime_id}, "
                                  f"but the run selected {selected.runtime_id}")
            from garuda.runtime.roles import require_acp_workspace_kind

            # Refused before any session exists, not dropped: the harness would run on the host.
            require_acp_workspace_kind(args.runtime, getattr(args, "workspace_kind", "local"))
            refusal = acp_limit_refusal(args, args.runtime)
            if refusal is not None:
                _settle_background_refusal(args, refusal, acp_refusal_code(refusal))
                print(f"Error: {refusal}", file=sys.stderr)
                return 2
            try:
                return await run_acp_command(args, task, runtime_catalog)
            except NativeStartupFallback as fallback:
                # A failed ACP start may transfer exactly once to native only
                # after `run_acp_task` verified the workspace is unchanged.
                # Reuse its session trail so the explanation and both runtime
                # tenures remain one recoverable session.
                args.runtime = fallback.selection.selected
                args._initial_selection = fallback.selection
                fallback_store = fallback.store
                fallback_events = fallback.events
                # ACP may already have selected a worktree for this session.
                # Continue there without creating another branch/worktree.
                prior = fallback_store.load_meta(fallback_events.session_id)
                args.workspace = prior.get("workspace") or args.workspace
                if prior.get("isolation") == "worktree":
                    args.isolation = "shared"

    # Native selection still goes through the common trusted boundary before
    # any toolkit or workspace startup. ACP selection is resolved by
    # ``run_acp_command`` through the same trusted registry service.
    from garuda.agents.setup import prepare_agent_run

    runtime_catalog.select_for_native_facade(args.runtime)
    from garuda.config.agent_home import resolve_agents_dirs
    from garuda.model.config import ConfigError
    from garuda.model.factory import safe_model_identity

    agents_dir = resolve_agents_dirs(args.workspace, args.agents_dir)
    try:
        prepared = await prepare_agent_run(
            agent_selection(args),
            workspace=args.workspace,
            agents_dir=args.agents_dir,
            mcp_config_path=args.mcp_config,
            mode=args.mode,
            permission_mode=args.permission_mode,
            model=getattr(args, "model", None),
            reasoning_model=getattr(args, "reasoning_model", None),
            collection_model=getattr(args, "collection_model", None),
            no_collection=getattr(args, "no_collection", False),
            reasoning_effort=getattr(args, "reasoning_effort", None),
            thinking_budget_tokens=getattr(args, "thinking_budget", None),
            load_project_tools=getattr(args, "load_project_tools", None),
        )
    except (ConfigError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    config = prepared.config
    # Preset first, explicit flags after: every `if args.x` below is a narrower
    # statement of intent than the posture and must win over it.
    if args.max_turns is not None:
        config.max_turns = args.max_turns
    if getattr(args, "deadline_sec", None) is not None:
        config.deadline_sec = args.deadline_sec
    if getattr(args, "max_run_tokens", None) is not None:
        config.max_run_tokens = args.max_run_tokens
    if getattr(args, "max_run_cost_usd", None) is not None:
        config.max_run_cost_usd = args.max_run_cost_usd
    if args.no_verifier:
        config.enable_verifier = False
    if args.no_three_step_summary:
        config.enable_three_step_summary = False
    if getattr(args, "persistent_shell", False):
        config.persistent_shell = True
    if getattr(args, "no_post_edit_diagnostics", False):
        config.post_edit_diagnostics = False
    if getattr(args, "no_post_edit_lint", False):
        config.post_edit_lint = False
    if getattr(args, "no_bootstrap", False):
        config.bootstrap_environment = False
    _enable_consults(args, config)
    config.workspace_kind = args.workspace_kind
    config.docker_image = args.docker_image
    config.docker_host = args.docker_host
    config.container = getattr(args, "container", None)
    config.container_workdir = getattr(args, "container_workdir", None)
    config.sandbox_allow_network = getattr(args, "allow_network", False)
    config.sandbox_require = not getattr(args, "allow_unsandboxed", False)
    config.docker_network = "none" if getattr(args, "no_network", False) else "bridge"
    config.docker_memory = getattr(args, "docker_memory", "2g")
    config.docker_cpus = getattr(args, "docker_cpus", "2")
    from garuda.agents.compile import narrow_docker

    narrow_docker(config, prepared.profile)  # a definition can only narrow these (H.12a)

    model = prepared.reasoning
    permissions = prepared.permissions
    agent = prepared.agent
    tools = prepared.tools
    mcp_manager = prepared.mcp_manager
    if not args.json and not getattr(args, "quiet", False):
        print(
            f"[garuda] reasoning={safe_model_identity(model)} "
            f"({prepared.provenance['reasoning'].provenance.value})",
        )
        if prepared.collection is not None:
            print(
                f"[garuda] collection={safe_model_identity(prepared.collection)} "
                f"({prepared.provenance['collection'].provenance.value})",
            )
    events = fallback_events or EventStore(session_id=getattr(args, "_session_id", None))
    from garuda.workspace.no_edits import NoEditsGuard

    guard = NoEditsGuard(args.workspace) if _no_edits_requested(args) else None

    from garuda.interfaces.cli import live_terminal, stream_run_output
    from garuda.interfaces.tui import preview_terminal

    terminal = live_terminal(sys.stdout)
    stream = (terminal and not args.json and not getattr(args, "quiet", False)
              and not getattr(args, "no_stream", False) and guard is None)
    config.stream_subagent_deltas = bool(stream and preview_terminal())
    output = stream_run_output(events) if stream else contextlib.nullcontext(None)
    from garuda.plugins.hooks import HookConfigError

    try:
        with output as renderer:
            result = await run_agent_task(
                task=task,
                model=model,
                agent=agent,
                tools=tools,
                config=config,
                permissions=permissions,
                workspace=args.workspace,
                events=events,
                emit_json=args.json,
                workspace_kind=args.workspace_kind,
                docker_image=args.docker_image,
                docker_host=args.docker_host,
                mcp_manager=mcp_manager,
                agents_dir=agents_dir,
                resume=args.resume,
                resume_all_projects=getattr(args, "all_projects", False),
                fork=fork,
                fork_at=getattr(args, "fork_at", None),
                session_name=getattr(args, "name", None),
                isolation=getattr(args, "isolation", "shared"),
                context_attached=getattr(args, "_attached", None),
                session_record=_session_record(args),
                runtime_catalog=runtime_catalog,
                runtime_ref=args.runtime,
                initial_selection=args._initial_selection,
                store=fallback_store,
                collection_model=prepared.collection,
                collection_policy=prepared.collection_policy,
                **({"model_delta_consumer": renderer.on_model_delta} if renderer is not None else {}),
            )
    except HookConfigError as exc:
        # A malformed guard refuses the run rather than start with it missing (#1025).
        print(f"Error: run refused to start: {exc}", file=sys.stderr)
        return 2

    args._completed_session_id = events.session_id
    if args.trajectory:
        events.save(args.trajectory)
    if guard is not None and not _finish_no_edits(args, guard, events.session_id).unchanged:
        return 3  # outputs withheld; the changes stay for you to inspect
    _accept_session(args, events.session_id)
    if not args.json:
        if renderer is None or result.final_message.strip() not in renderer.rendered_assistant_text:
            print(result.final_message)
        if not getattr(args, "quiet", False):
            from garuda.runtime.session_state import finished

            state = finished(success=result.success,
                             completion_gate=result.metadata.get("completion_gate"))
            if state["self_check"] is not None:
                print(f"[garuda] self-check: {state['self_check']['status']}")
            if getattr(args, "isolation", "shared") != "shared" or args.resume:
                _print_worktree_note(fallback_store, events.session_id)
            _print_consult_line(fallback_store, events.session_id)
    return 0 if result.success else 1
