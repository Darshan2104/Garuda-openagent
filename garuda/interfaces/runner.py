import asyncio
import json
import logging
import os
from contextlib import ExitStack
from datetime import datetime, timezone

from garuda.context.manager import ContextManager
from garuda.core.events import EventStore
from garuda.core.permissions import PermissionEngine
from garuda.core.run_state import reserved_output_tokens
from garuda.core.sessions import SessionStore
from garuda.model.streaming import DeltaConsumer
from garuda.plugins.hooks import HookRegistry, build_hook_registry
from garuda.runtime.native import NativeGarudaRuntime
from garuda.types import AgentConfig, AgentResult, Message, Role
from garuda.workspace.attached import AttachedContainerWorkspace
from garuda.workspace.docker import DockerWorkspace
from garuda.workspace.evidence import (
    begin_session_evidence,
    finish_session_evidence,
    record_end_state,
    record_startup_refusal,
)
from garuda.workspace.factory import create_workspace
from garuda.workspace.protocol import Environment
from garuda.workspace.remote import RemoteWorkspace
from garuda.workspace.sandbox_policy import DockerLimits, SandboxPolicy
from garuda.workspace.tmux import TmuxEnvironment

logger = logging.getLogger(__name__)


def _sandbox_policy_from_config(config: AgentConfig | None) -> SandboxPolicy | None:
    if config is None:
        return None
    return SandboxPolicy(
        allow_network=config.sandbox_allow_network,
        require_sandbox=config.sandbox_require,
    )


def _docker_limits_from_config(config: AgentConfig | None) -> DockerLimits | None:
    if config is None:
        return None
    return DockerLimits(
        memory=config.docker_memory,
        cpus=config.docker_cpus,
        network=config.docker_network,
    )


async def resolve_environment(
    workspace_kind: str,
    workspace_root: str,
    docker_image: str,
    docker_host: str | None = None,
    config: AgentConfig | None = None,
) -> tuple[Environment, object | None]:
    workspace = await create_workspace(
        workspace_kind,
        workspace_root,
        docker_image=docker_image,
        docker_host=docker_host,
        sandbox_policy=_sandbox_policy_from_config(config),
        docker_limits=_docker_limits_from_config(config),
        container=getattr(config, "container", None),
        container_workdir=getattr(config, "container_workdir", None),
    )
    if isinstance(workspace, (DockerWorkspace, RemoteWorkspace, AttachedContainerWorkspace)):
        return workspace.get_environment(), workspace
    return workspace, workspace


async def cleanup_workspace(handle: object | None) -> None:
    if handle is None:
        return
    if isinstance(handle, (DockerWorkspace, RemoteWorkspace, AttachedContainerWorkspace)):
        await handle.stop()  # an attached container is only detached, never stopped
    elif isinstance(handle, TmuxEnvironment):
        await handle.stop()


def update_session_meta(store: SessionStore, session_id: str, updates: dict) -> None:
    """Merge extra fields into a session's meta.json (SessionStore.begin has a
    fixed schema, so resume provenance and failure states are patched in here).

    Delegates to the store so this writer and ``finish()`` contend on the same
    lock; two independent read-modify-write cycles used to drop each other's
    fields. Still never raises — losing provenance must not fail a completed run.
    """
    try:
        store.update_meta(
            session_id, {**updates, "updated_at": datetime.now(timezone.utc).isoformat()}
        )
    except OSError:
        pass


def _record_mcp_states(store: SessionStore, session_id: str, mcp_manager) -> None:
    """Patch the MCP manager's per-server status into meta.json as ``mcp_servers``."""
    states = getattr(mcp_manager, "server_states", None)
    if not callable(states):
        return
    try:
        snapshot = states()
    except Exception:
        logger.debug("MCP server status unavailable", exc_info=True)
        return
    if isinstance(snapshot, list):
        update_session_meta(store, session_id, {"mcp_servers": snapshot})


def _with_current_system_prompt(messages: list[Message], system_prompt: str) -> list[Message]:
    """Replace the replayed history's leading system message with the current one.

    Only the first system message is touched; everything else — including the
    conversation's own structure and tool_call pairing — is preserved. When the
    history has no system message, one is prepended.
    """
    updated = list(messages)
    for index, message in enumerate(updated):
        if message.role == Role.SYSTEM:
            updated[index] = Message(role=Role.SYSTEM, content=system_prompt)
            return updated
    return [Message(role=Role.SYSTEM, content=system_prompt), *updated]


def build_resumed_context(
    store: SessionStore,
    resumed_session_id: str,
    task: str,
    model,
    config: AgentConfig,
    *,
    messages: list[Message] | None = None,
) -> ContextManager:
    """Seed a ContextManager with a prior session's messages plus the new task."""
    if messages is None:
        messages = store.load_messages(resumed_session_id)
    # Replay the conversation but not its stale system prompt. The saved messages
    # carry the prompt from the original run, so skills added since, an edited
    # AGENTS.md, or a changed profile were all silently ignored on resume — the
    # session kept obeying instructions the workspace no longer has.
    if config.system_prompt:
        messages = _with_current_system_prompt(messages, config.system_prompt)
    context = ContextManager(
        model=model,
        max_output_bytes=config.max_output_bytes,
        proactive_threshold=config.proactive_summarize_threshold,
        max_context_tokens=config.max_context_tokens,
        enable_three_step_summary=config.enable_three_step_summary,
        task=task,
        condenser=config.condenser,
        reserved_output_tokens=reserved_output_tokens(config),
        safety_margin_tokens=config.context_safety_margin_tokens,
        adaptive_output=config.enable_adaptive_output,
        min_output_bytes=config.min_output_bytes,
    )
    context.seed(messages)
    context.append(Message(role=Role.USER, content=task))
    return context


async def _recover_resumed_context(store, source_records, resumed_from, lease, context, task, model, config):
    # Recover the retained session before resuming it (resume only; a
    # fresh run has nothing to recover): a live owner or lease holder
    # refuses, prepared switches roll back (marked failed), orphans
    # whose persisted identity still matches are reaped, ambiguous
    # trails refuse, and a session an external runtime owns (an
    # acknowledged handoff) is never taken back. Fail-closed.
    from garuda.runtime.recovery import recover, require_native_resumable

    # Off the loop: probes shell out to `ps` and reaping polls for death.
    recovery_task = asyncio.create_task(asyncio.to_thread(
        recover, store, resumed_from, leases=lease.leases, source_reader=source_records,
    ))
    try:
        report = await asyncio.shield(recovery_task)
    except asyncio.CancelledError as cancelled:
        from garuda.workspace.settlement import settle_task

        try:
            await settle_task(recovery_task)
        except BaseException as settlement_error:
            raise cancelled from settlement_error
        raise
    require_native_resumable(report)
    if source_records.load_meta(resumed_from).get("session_id") != resumed_from:
        raise ValueError("resumed source identity conflicts with its selected directory")
    if context is None:
        context = build_resumed_context(source_records, resumed_from, task, model, config)
    # Restore pack facts through the same selected source binding.
    try:
        initial_state = source_records.load_state(resumed_from) or None
    except Exception:
        logger.warning("Failed to load persisted working state", exc_info=True)
        initial_state = None
    return context, initial_state


async def run_agent_task(
    task: str,
    model,
    agent,
    tools,
    config: AgentConfig,
    permissions: PermissionEngine,
    workspace: str,
    events: EventStore,
    emit_json: bool = False,
    workspace_kind: str = "local",
    docker_image: str = "ubuntu:22.04",
    docker_host: str | None = None,
    hooks: HookRegistry | None = None,
    mcp_manager=None,
    agents_dir=None,
    context: ContextManager | None = None,
    close_mcp: bool = True,
    resume: str | None = None,
    resume_all_projects: bool = False,
    session_name: str | None = None,
    isolation: str = "shared",
    context_attached=None,
    session_record: dict | None = None,
    external_approvals: bool = False,
    lease_capability=None,
    capacity_loan=None,
    store: SessionStore | None = None,
    runtime_catalog=None,
    runtime_ref: str = "native",
    initial_selection=None,
    collection_model=None,
    collection_policy=None,
    model_delta_consumer: DeltaConsumer | None = None,
    fork: str | None = None,
    fork_at: int | None = None,
) -> AgentResult:
    from garuda.core.session_fork import prepare_context_fork, validate_fork_request

    validate_fork_request(fork=fork, fork_at=fork_at, resume=resume, context=context, isolation=isolation)
    # Selection happens before sessions, leases, environments, hooks, tools, or
    # prompts. A disabled runtime must therefore be unable to cause even a
    # partial launch. ACP execution is introduced by the ACP adapter work; until
    # then only the native runtime may cross this facade.
    if runtime_catalog is not None:
        runtime_catalog.select_for_native_facade(runtime_ref)
    # Callers that read sessions back from a specific root must be able to write to that
    # same root. The dashboard's `--sessions-dir` is the case: without this, a run it
    # launched would persist to the default location and be invisible in the list that
    # launched it — a silent divergence, not an error.
    store = store or SessionStore()
    # Where this session edits (B.5): the workspace itself, or its own linked
    # worktree. Decided before the lease so the lease, baseline and delta all
    # bind to the directory actually being changed. A resumed session goes
    # back to the worktree it ran in.
    from garuda.interfaces import session_service

    if fork is not None and store.session_dir(events.session_id).exists():
        raise ValueError("context fork requires a new session identity")
    source_ref = fork if fork is not None else resume
    fork_plan = None
    resumed_from: str | None = None
    run_scope = ExitStack()
    source_scope = run_scope.enter_context(ExitStack())
    source_records = source_binding = None
    try:
        if source_ref:
            from garuda.core.artifact_read_model import MAX_ARTIFACT_SOURCE_BYTES
            from garuda.core.session_records import BoundedSessionRecords

            source_records = BoundedSessionRecords(store.root, byte_budget=MAX_ARTIFACT_SOURCE_BYTES)
            resumed_from = source_records.resolve_for_resume(
                source_ref, workspace=workspace, all_projects=resume_all_projects,
            )
            source_binding = source_scope.enter_context(source_records.selected_session(resumed_from))
        workspace, workspace_plan = session_service.choose_workspace(
            source_records if resume else store, workspace, events.session_id, isolation, workspace_kind,
            resume=resumed_from if fork is None else None, resume_all_projects=resume_all_projects,
        )
        # Every native run — CLI, SDK, server, web — executes through the
        # NativeGarudaRuntime boundary (P0.7). The bridge owns the unified session
        # record and the normalized event log; execution below is unchanged.
        runtime = NativeGarudaRuntime(
            agent=agent,
            model=model,
            tools=tools,
            config=config,
            permissions=permissions,
            store=store,
            events=events,
            workspace=os.path.realpath(workspace),
            session_name=session_name,
        )

        # One mutating session owns a workspace (P0.16). Acquired before any
        # environment is resolved — and before restart recovery below — so a
        # refused run burns nothing and another live Garuda on this workspace is
        # refused before recovery may touch its processes. Held for the whole
        # facade call and released last in `finally`. A live foreign mutating
        # lease — including a second concurrent `run_agent_task` on this
        # workspace — fails here instead of interleaving mutations. Fail-closed:
        # `LeaseConflictError`/`LeaseError` propagate, never degrade to unlocked.
        from garuda.interfaces.run_guard import install_session_broker, lease_mode_for

        # Native runs share one capacity pool ("native"), limited only when the
        # user sets `capacity.native` in global settings.
        lease = session_service.acquire_lease(
            workspace, events.session_id, capacity_key="native", worktree_plan=workspace_plan,
            capability=lease_capability, capacity_loan=capacity_loan,
            # A read-only posture shares the workspace with other readers (B.4).
            mode=lease_mode_for(getattr(config, "permission_mode", None)),
        )
    except BaseException:
        run_scope.close()
        raise

    resumed_buffer = None
    initial_state: dict | None = None
    if source_ref:
        try:
            source_binding.check()
            if fork is not None:
                fork_plan = prepare_context_fork(source_records, resumed_from, fork_at)
                context = build_resumed_context(
                    source_records, resumed_from, task, model, config, messages=fork_plan.messages,
                )
                from garuda.context.state_card import WorkingState

                initial_state = fork_plan.initial_state
                context.append(Message(role=Role.USER, content=WorkingState.from_dict(initial_state).render()))
            else:
                context, initial_state = await _recover_resumed_context(
                    store, source_records, resumed_from, lease, context, task, model, config,
                )
                # A crashed run never reached its own end: settle its usage now that
                # recovery has proved it is not running (idempotent, never raises).
                from garuda.observability import usage as usage_ledger

                await asyncio.to_thread(usage_ledger.settle, store, resumed_from)
        except BaseException as exc:
            try:
                run_scope.__exit__(type(exc), exc, exc.__traceback__)
            finally:
                await lease.release()
            raise

    try:
        if fork is not None:
            store.session_dir(events.session_id).mkdir(exist_ok=False)
        if initial_selection is not None:
            # NativeGarudaRuntime.start() merges this initial session record
            # rather than replacing it. Persist after the lease exists but
            # before the runtime starts, so a later start refusal remains
            # auditable without creating an unlocked session artifact.
            store.begin(
                events.session_id,
                task=task,
                model=getattr(model, "model_name", str(model)),
                agent=getattr(agent, "profile_name", "agent"),
                workspace=os.path.realpath(workspace),
                name=session_name,
            )
            from garuda.runtime.selection import record_initial_selection

            record_initial_selection(store, events.session_id, initial_selection)
    except BaseException:
        try:
            run_scope.close()
        finally:
            await lease.release()
        raise

    # One approval path for every run through this facade (P0.17): the engine's
    # ASK responder becomes the session broker, so native tool approvals and
    # ACP-side decisions share parking, timeout/disconnect denial, and the
    # persisted audit — CLI headless, SDK, and server jobs traverse it alike.
    # A caller-supplied interactive handler is not bypassed; it becomes the
    # broker's answerer. With no handler, asks deny immediately (audited)
    # instead of hanging until timeout.
    try:
        lease.start_heartbeat()
        from garuda.config.garuda_yaml import park_timeout_sec

        # A background run's parked asks wait `approvals.park_timeout_sec` (#834).
        install_session_broker(permissions, store, events.session_id, external=external_approvals,
                               timeout_sec=park_timeout_sec(workspace) if external_approvals else None)
        # Persist the trusted routing decision before the runtime is started.
        # The caller has already resolved any automatic selection, so this
        # pin protects the executor actually being launched.
        try:
            from garuda.agents.setup import resolve_and_record_routing

            resolve_and_record_routing(
                workspace=workspace,
                store=store,
                session_id=events.session_id,
                pin=runtime_ref,
            )
        except Exception:
            logger.warning("Runtime routing failed", exc_info=True)
            raise
        await runtime.start(task=task, session_id=events.session_id)
        if session_record:
            update_session_meta(store, events.session_id, session_record)
            from garuda.observability import usage as usage_ledger

            usage_ledger.record_fallback_start(store, events.session_id)
        if context_attached is not None:
            # Tagged sessions' briefs (B.7): both sides record the link, and a
            # cross-project grant writes its receipt, before the first prompt.
            from garuda.context.tags import record_links

            record_links(store, events.session_id, context_attached)
        if workspace_plan is not None:
            update_session_meta(store, events.session_id, session_service.plan_meta(workspace_plan))
        # This is before environment setup, hooks, or a model prompt.  A
        # host-backed run which cannot persist its immutable start state must
        # not mutate and later pretend its delta is attributable.  The shared
        # boundary also records explicit unsupported (non-repo / non-local)
        # state instead of silently skipping it.  On resume the prior
        # session's baseline carries forward when it provably still applies,
        # so prior-session work is not misread as preexisting dirt.
        workspace_delta_loader = begin_session_evidence(
            store, events.session_id, workspace, workspace_kind, inherit_from=resumed_from if fork is None else None
        )
        events_path = store.events_path(events.session_id)
        events.attach_persistence(events_path)
        from garuda.observability import usage as usage_ledger

        usage_ledger.attach(events, store)
        update_session_meta(store, events.session_id, {"workspace_kind": workspace_kind})
        agent_digest = getattr(config, "agent_digest", None)
        if agent_digest:
            update_session_meta(store, events.session_id, {"agent_digest": agent_digest})
        # Which MCP servers this run started with, including optional failures.
        _record_mcp_states(store, events.session_id, mcp_manager)
        if resumed_from:
            if fork_plan is not None:
                store.update_meta(events.session_id, fork_plan.record)
                store.checkpoint_state(events.session_id, initial_state)
            else:
                update_session_meta(store, events.session_id, {"resumed_from": resumed_from})
            # The definition may have changed since the session being resumed
            # started. The old run is never altered: this is a new, identified
            # segment, recorded so it can be told apart afterwards (H.8).
            source_meta = source_records.load_meta(resumed_from) or {}
            if config.spend_gate is None and fork_plan is None:
                # Fresh runs start at zero; a resumed run continues the source's
                # tree spend (#407), or records that it is unknown. A context
                # fork is a new run tree (#415): it starts at zero like a fresh
                # run and never inherits the source's spend.
                from garuda.core.spend import gate_for

                if gate_for(config) is not None:
                    update_session_meta(store, events.session_id, {
                        "spend_inherited": config.spend_gate.inherit(source_meta.get("spend_gate"))})
            before = source_meta.get("agent_digest")
            if before and agent_digest and before != agent_digest:
                update_session_meta(store, events.session_id, {"agent_segment": {
                    "previous_digest": before, "digest": agent_digest,
                    "reason": "the agent definition changed since the resumed session"}})
                logger.warning("Resuming %s with a changed agent definition (%s -> %s)",
                               resumed_from, before[:12], agent_digest[:12])
            # Authorization/recovery above selected a settled source. Its owner
            # copies bytes and commitments; retained messages acquire the new
            # storage binding without changing producer lineage or integrity.
            from garuda.core.session_artifact_resume import inherit_session_artifacts

            resumed_buffer = inherit_session_artifacts(
                store, resumed_from, events.session_id, context,
                threshold_bytes=config.buffer_threshold_bytes,
                source_records=source_records, source_binding=source_binding,
            )
            if fork_plan is not None:
                fork_plan.check_source(source_records, source_binding)
                store.checkpoint_messages(events.session_id, context.get_messages())
            source_scope.close()

        if (session_record or {}).get("origin") != "consult":
            from garuda.core.spend import gate_for

            gate = gate_for(config)
            if gate is not None and gate.checkpoint is None:
                # Persist before any model call, using the same gate that resume
                # inherited above and prepare_run will reuse. Children keep the
                # asker's sink; a write failure must propagate, never be swallowed.
                run_scope.callback(setattr, gate, "checkpoint", None)
                gate.checkpoint = lambda snap: store.update_meta(events.session_id, {"spend_gate": snap})
                gate.checkpoint(gate.snapshot())

        if hooks is None:
            hooks = build_hook_registry(workspace)

        # Single-writer pack publisher for this session (P0.9, B.3). The
        # generated files live in the session's own directory, never in the
        # workspace: two sessions in one repository each keep their own, and a
        # run no longer writes into the tree it is changing. Best-effort: every
        # sync failure is caught inside RunState.
        pack_manager = None
        pack_git_evidence = ""
        try:
            from pathlib import Path as _Path

            from garuda.context.pack import ContextPackManager, collect_git_evidence

            pack_root = _Path(store.session_dir(events.session_id))
            pack_manager = ContextPackManager(pack_root)
            from garuda.workspace.evidence import host_backed

            # The host path is the agent's tree only for host-backed kinds; for
            # `remote`/`container` its git status would describe the wrong tree.
            if workspace and host_backed(workspace_kind):
                pack_git_evidence = collect_git_evidence(workspace)
        except Exception:
            logger.debug("Context pack manager unavailable for workspace", exc_info=True)
            pack_manager = None
            pack_git_evidence = ""

        env, handle = await resolve_environment(
            workspace_kind, workspace, docker_image, docker_host=docker_host, config=config
        )
        if isinstance(handle, AttachedContainerWorkspace):
            update_session_meta(store, events.session_id, {"workspace_container": handle.describe()})
        result: AgentResult | None = None
        await hooks.on_session_start(task=task, session_id=events.session_id)

        async def _driver(*, task: str, turn: int, trail: EventStore):
            try:
                return await _run_agent(task=task, trail=trail)
            finally:
                if config.spend_gate is not None and (session_record or {}).get("origin") != "consult":
                    # The tree's settled spend, children included: what a resume continues from.
                    try:
                        store.update_meta(events.session_id, {
                            "spend_gate": config.spend_gate.snapshot(),
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        })
                    except Exception:
                        logger.warning("Spend final checkpoint failed", exc_info=True)

        async def _run_agent(*, task: str, trail: EventStore):
            return await agent.run(
                task=task,
                model=model,
                env=env,
                tools=tools,
                config=config,
                events=trail,
                permissions=permissions,
                hooks=hooks,
                agents_dir=agents_dir,
                context=context,
                checkpoint=lambda msgs: store.checkpoint_messages(events.session_id, msgs),
                state_checkpoint=lambda state: store.checkpoint_state(events.session_id, state),
                pack_manager=pack_manager,
                pack_source_runtime="native",
                pack_git_evidence=pack_git_evidence,
                initial_state=initial_state,
                workspace_delta_loader=workspace_delta_loader,
                collection_model=collection_model,
                collection_policy=collection_policy,
                **({"model_delta_consumer": model_delta_consumer} if model_delta_consumer is not None else {}),
                **({"buffer": resumed_buffer} if resumed_buffer is not None and config.buffer_tool_output else {}),
            )

        runtime.install_driver(_driver)
    except BaseException as exc:
        # `BaseException`, not `Exception`: a job cancelled mid-startup (a
        # docker pull, a slow session-start hook) raises `CancelledError`, and
        # skipping the release would leave the heartbeat holding the
        # workspace for the life of the process.
        # `runtime.start` has created the durable session by this point.  Mark a
        # baseline/startup refusal failed when the store is still writable; the
        # original error remains authoritative if it is not.
        try:
            record_startup_refusal(store, events.session_id)
            try:
                await runtime.close()
            except Exception:
                logger.warning("Failed to close refused runtime", exc_info=True)
        finally:
            try:
                run_scope.__exit__(type(exc), exc, exc.__traceback__)
            finally:
                await lease.release()
        raise
    survivors: list[str] = []
    try:
        # The prompt races the lease heartbeat: a lost lease cancels the turn,
        # and cancelling this call cancels the turn before teardown.
        from garuda.context.tags import prompt_with

        await lease.race(runtime.prompt(prompt_with(context_attached, task)))
        result = runtime.last_result
    except asyncio.CancelledError:
        try:
            from garuda.runtime.recovery import record_cancel

            record_cancel(store, events.session_id, boundary="turn", reason="task cancelled")
        except Exception:
            logger.warning("Failed to record task cancellation", exc_info=True)
        result = None
        raise
    except Exception:
        result = None
        raise
    finally:
        try:
            # Kill any background tasks this session left running before tearing down
            # the workspace (essential for the local env, where nothing else reaps them).
            try:
                from garuda.agents.setup import reap_owned_processes

                survivors = await reap_owned_processes(events.session_id, env)
            except Exception:
                survivors = []
            # Close a persistent shell if the local env opened one.
            if hasattr(env, "aclose"):
                try:
                    await env.aclose()
                except Exception:
                    logger.warning("Failed to close persistent shell", exc_info=True)
            # Each teardown step is guarded individually: a failure to stop a container
            # or close an MCP server must not skip the two things that follow, or the
            # session stays marked "running" in the index forever and no session-end
            # hook ever fires — the state you most need after a crash.
            try:
                await cleanup_workspace(handle)
            except Exception:
                logger.warning("Workspace cleanup failed", exc_info=True)
            # Before close, so a reconnect or failure during the run stays visible.
            _record_mcp_states(store, events.session_id, mcp_manager)
            if close_mcp and mcp_manager is not None:
                try:
                    await mcp_manager.close()
                except Exception:
                    logger.warning("MCP manager close failed", exc_info=True)
            if result is not None:
                # Persist final workspace evidence before the result.  A failed
                # read/write is a failed run rather than a successful result with a
                # warning-only hole in the evidence trail.
                try:
                    result.metadata["workspace_delta"] = await asyncio.to_thread(
                        finish_session_evidence, store, events.session_id, workspace
                    )
                except Exception as exc:
                    result.success = False
                    result.final_message = (
                        "Run failed: authoritative workspace delta could not be "
                        f"recorded ({type(exc).__name__})."
                    )
                    result.metadata["workspace_delta_error"] = type(exc).__name__
                store.finish(events.session_id, result)
                summary = {
                    "session_id": events.session_id,
                    "success": result.success,
                    "turns": result.turns,
                    "final_message": result.final_message[:2000],
                }
            else:
                # Interrupted runs are the ones most often resumed: record the
                # tree they left (after teardown) so a resume can prove it.
                await asyncio.to_thread(
                    record_end_state, store, events.session_id, workspace
                )
                from garuda.runtime.session_state import interrupted

                update_session_meta(
                    store, events.session_id, {"status": "failed", "state": interrupted()}
                )
                summary = {"session_id": events.session_id, "success": False, "turns": 0}
            # Records the ledger observer could not write are taken from the persisted log.
            from garuda.observability import usage as usage_ledger

            await asyncio.to_thread(usage_ledger.settle, store, events.session_id)
            try:
                await runtime.close()
            except Exception:
                logger.warning("Runtime close failed", exc_info=True)
            await hooks.on_session_end(summary)
        finally:
            # Release the mutating lease last even if session persistence or a
            # lifecycle hook fails. Otherwise the heartbeat task can outlive
            # this call and hold the workspace indefinitely. Background
            # processes not proven dead quarantine the session instead (B.6).
            try:
                run_scope.close()
            finally:
                if survivors:
                    await session_service.quarantine(store, events.session_id, lease, survivors)
                else:
                    await lease.release()
    if emit_json:
        for event in events.get_all():
            print(json.dumps(event))
    return result
