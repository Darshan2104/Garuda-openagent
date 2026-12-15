import asyncio
import contextlib
import json
import os
import sys

from garuda.core.sessions import SessionStore
from garuda.interfaces.runner import resolve_environment
from garuda.interfaces.session import AgentSession
from garuda.interfaces.terminal_approval import TerminalApprover
from garuda.interfaces.tui import ChatRenderer, preview_terminal
from garuda.model.factory import safe_model_identity
from garuda.model.streaming import PARENT_CLEARS_CHILDREN
from garuda.plugins.hooks import HookConfigError, build_hook_registry
from garuda.types import AgentResult
from garuda.workspace import evidence


def live_terminal(stream) -> bool:
    """Whether a human output stream supports interactive rendering."""
    try:
        return stream.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def resolved_model_name(session: AgentSession) -> str:
    """The event-safe resolved reasoning identity every entry point logs."""
    return safe_model_identity(session.model)


def _drain_events(
    renderer: ChatRenderer,
    events,
    offset: int,
    *,
    render: bool,
    emit_json: bool,
    live: bool = False,
) -> int:
    """Push events appended since ``offset`` to the renderer and/or JSONL stdout.

    Called repeatedly while a turn runs so tool calls and results surface live.
    Returns the new offset.
    """
    all_events = events.get_all()
    for event in all_events[offset:]:
        if emit_json:
            print(json.dumps(event, default=str))
        if render:
            _render_event(renderer, event, live=live)
    return len(all_events)


def _render_event(renderer: ChatRenderer, event: dict, *, live: bool = False) -> None:
    etype = event.get("type")
    payload = event.get("payload") or {}
    if live and payload.get("accounting") == "auxiliary":
        return
    if etype == "model_response":
        content = payload.get("content")
        if live:
            # The loop may also emit a metadata-only truncation event.
            if "content" in payload:
                renderer.on_assistant_response(content)
        elif content:
            renderer.on_assistant_delta(content)
    elif live and etype == "model_call_failed":
        renderer.discard_assistant()
    elif etype == "tool_call":
        name = payload.get("name", "")
        args = payload.get("arguments") or {}
        if name == "todo":
            renderer.on_todo(args.get("todos") or [])
        else:
            renderer.on_tool_call(name, args)
    elif etype == "tool_result":
        name = payload.get("name", "")
        if name == "todo":
            return  # already shown as a todo panel from the tool_call
        renderer.on_tool_result(
            name, payload.get("content", ""), bool(payload.get("is_error"))
        )


def route_child_events(renderer, parent_events):
    """Retire child previews at call boundaries; parent progress retires all."""
    def observe(event, source):
        if source is parent_events:
            if event.get("type") in PARENT_CLEARS_CHILDREN:
                renderer.clear_children()
        else:
            renderer.on_child_event(source.session_id, event)
    return observe


@contextlib.contextmanager
def stream_run_output(events):
    """Attach the run's renderer without rendering inherited child/auxiliary events."""
    renderer = ChatRenderer()
    active = True

    route = route_child_events(renderer, events)

    def render(event, source):
        if active:
            route(event, source)
            if source is events:
                _render_event(renderer, event, live=True)

    events.add_observer(render)
    try:
        yield renderer
    finally:
        active = False
        renderer.discard_assistant()


def confirm_cross_project(brief) -> bool:
    """Interactive grant for one cross-project brief (B.7); headless never asks."""
    try:
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            return False
    except (AttributeError, ValueError):
        return False
    print(f"[garuda] share session {brief.label} from another project with this one?",
          file=sys.stderr)
    print(f"  fields: {', '.join(brief.fields())}", file=sys.stderr)
    print(f"  task: {brief.task[:200]}", file=sys.stderr)
    print("Share it? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        return input().strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _chat_tags(args, store, session_id: str, text: str, *, pinned, human):
    """A turn's tags: the startup ``--with``/``--with-id`` ones on the first
    turn (``pinned``), plus ``@name`` mentions on any turn, in one budget."""
    import os

    from garuda.context.tags import brief_tags, resolve

    workspace = os.path.realpath(args.workspace)
    tags = list(pinned)
    for tag in resolve(store, workspace, text=text, exclude=session_id):
        if all(t.session_id != tag.session_id for t in tags):
            tags.append(tag)
    if not tags:
        return None
    attached = brief_tags(store, tags, workspace)
    for line in attached.echo_lines():
        print(f"[garuda] {line}", file=human)
    return attached


async def chat_loop(args) -> int:
    from garuda.config.agent_home import resolve_agents_dirs
    from garuda.config.garuda_yaml import GarudaConfigError

    try:
        from garuda.interfaces.main import check_garuda_config

        check_garuda_config(args)
    except GarudaConfigError as exc:
        print(f"Error: chat refused to start: {exc}", file=sys.stderr)
        return 1

    agents_dir = resolve_agents_dirs(args.workspace, args.agents_dir)
    from garuda.agents.setup import resolve_profile
    from garuda.interfaces.main import agent_selection

    selection = agent_selection(args)
    profile = resolve_profile(selection, args.workspace, agents_dir)
    # In JSONL mode stdout carries one JSON event per line and nothing else, so
    # every human-facing write — prompts, header, status, final message, "Bye." —
    # goes to stderr instead. A consumer piping stdout to a parser must never see
    # decoration.
    human = sys.stderr if args.json else sys.stdout
    approval = (
        TerminalApprover(human)
        if profile.permission_mode == "smart"
        else None
    )

    from garuda.model.config import ConfigError

    try:
        session = await AgentSession.create(
            agent_name=selection,
            model=getattr(args, "model", None),
            reasoning_model=getattr(args, "reasoning_model", None),
            collection_model=getattr(args, "collection_model", None),
            no_collection=getattr(args, "no_collection", False),
            workspace=args.workspace,
            agents_dir=agents_dir,
            mcp_config_path=getattr(args, "mcp_config", None),
            # None, not a literal mode: a fallback value here would override the
            # profile's own `mode` for any caller whose args lack the attribute.
            mode=getattr(args, "mode", None),
            permission_mode=getattr(args, "permission_mode", None),
            approval_handler=approval,
            workspace_kind=getattr(args, "workspace_kind", "local"),
            docker_image=getattr(args, "docker_image", "ubuntu:22.04"),
            docker_host=getattr(args, "docker_host", None),
        )
    except ConfigError as exc:
        # Before any session or model call: an unknown alias, a refused model, or a model
        # with no usable credential (`model.credential_missing`) names the fix.
        print(f"Error: chat refused to start: {exc}", file=sys.stderr)
        return 2

    store = SessionStore()
    # `--with`/`--with-id` are resolved — or refused — before the session
    # opens (B.7); they are attached to the first turn.
    from garuda.context.brief import BriefBudgetExceeded
    from garuda.context.tags import TagError, prompt_with, record_links, resolve

    try:
        pinned = resolve(
            store, os.path.realpath(args.workspace),
            with_refs=getattr(args, "with_sessions", None) or [],
            with_ids=getattr(args, "with_ids", None) or [],
            allow_cross_project=getattr(args, "allow_cross_project_context", False),
            confirm=confirm_cross_project, exclude=session.events.session_id,
        )
    except TagError as exc:
        await session.close()
        print(f"Error: chat refused to start: {exc}", file=human)
        return 1
    # One session lifecycle with `garuda run`, the dashboard and the SDK (B.6):
    # capacity and the workspace lease, then the session record, the baseline,
    # the approval broker and the environment — or a refusal with nothing held.
    from garuda.interfaces import session_service
    from garuda.interfaces.run_guard import lease_mode_for

    recorded: dict[str, str] = {}

    def begin(workspace: str) -> None:
        recorded["events_path"] = store.begin(
            session_id=session.events.session_id,
            task="(interactive chat)",
            model=resolved_model_name(session),
            agent=session.profile.name,
            workspace=workspace,
        )

    try:
        live = await session_service.open_session(
            store,
            session.events.session_id,
            args.workspace,
            workspace_kind=session.config.workspace_kind,
            permissions=getattr(session, "permissions", None),
            lease_mode=lease_mode_for(getattr(session.config, "permission_mode", None)),
            docker_image=getattr(session.config, "docker_image", "ubuntu:22.04"),
            docker_host=getattr(session.config, "docker_host", None),
            begin=begin,
            resolve_env=resolve_environment,
        )
    except session_service.SessionRefused as exc:
        await session.close()
        print(f"Error: chat refused to start: {exc}", file=human)
        return 1
    env = live.env
    events_path = recorded["events_path"]
    session.events.attach_persistence(events_path)
    from garuda.observability import usage as usage_ledger
    usage_ledger.attach(session.events, store)
    try:
        hooks = build_hook_registry(live.workspace)
    except HookConfigError as exc:
        # A malformed guard refuses the chat rather than run with it missing (#1025).
        evidence.record_startup_refusal(store, session.events.session_id)
        await session.close()
        await live.close()
        print(f"Error: chat refused to start: {exc}", file=human)
        return 1

    # JSONL mode must keep stdout machine-readable, so rich rendering is off there.
    render = not args.json
    renderer = ChatRenderer(use_rich=render, stream=human)
    streaming = render and not getattr(args, "no_stream", False) and live_terminal(human)
    active = True
    route = route_child_events(renderer, session.events)

    def observe(event, source):
        if active:
            route(event, source)

    if streaming:
        session.events.add_observer(observe)
    renderer.header(
        model=resolved_model_name(session),
        agent=session.profile.name,
        workspace=session.config.workspace_kind,
        session_id=session.events.session_id,
    )

    await hooks.on_session_start(task="(interactive chat)", session_id=session.events.session_id)
    last_result: AgentResult | None = None
    cancelled = False
    offset = len(session.events.get_all())
    try:
        while True:
            print("task> ", end="", flush=True, file=human)
            try:
                task = await asyncio.to_thread(input)
            except EOFError:
                print(file=human)
                break
            if not task.strip():
                break

            try:
                attached = _chat_tags(args, store, live.session_id, task.strip(),
                                      pinned=pinned, human=human)
            except (TagError, BriefBudgetExceeded) as exc:
                renderer.on_error(str(exc))
                continue
            pinned = []
            if attached is not None:
                record_links(store, live.session_id, attached)
            prompt = prompt_with(attached, task.strip())
            context = session.prepare_context(prompt)
            session.config.stream_subagent_deltas = bool(streaming and preview_terminal())
            # A conversation: a plain reply answers the user and ends the turn (no nudge).
            session.config.reply_ends_turn = True
            run_task = asyncio.create_task(
                live.turn(session.agent.run(
                    task=prompt,
                    model=session.model,
                    env=env,
                    tools=session.tools,
                    config=session.config,
                    events=session.events,
                    permissions=session.permissions,
                    hooks=hooks,
                    agents_dir=session.agents_dir,
                    context=context,
                    workspace_delta_loader=live.delta_loader,
                    collection_model=getattr(session, "collection", None),
                    collection_policy=getattr(session, "collection_policy", None),
                    **({"model_delta_consumer": renderer.on_model_delta} if streaming else {}),
                ))
            )
            # Run the turn in the background and drain events as they arrive so
            # tool calls/results render live under a "thinking" spinner.
            status = renderer.thinking() if render else contextlib.nullcontext()
            try:
                with status:
                    while not run_task.done():
                        offset = _drain_events(
                            renderer, session.events, offset, render=render,
                            emit_json=args.json, live=streaming,
                        )
                        await asyncio.sleep(0.05)
                result = await run_task
            except BaseException as exc:
                run_task.cancel()
                with contextlib.suppress(BaseException):
                    await run_task
                offset = _drain_events(
                    renderer, session.events, offset, render=render,
                    emit_json=args.json, live=streaming,
                )
                renderer.discard_assistant()
                # A failed turn is not a failed session. Ctrl-C and cancellation
                # end the chat as a cancelled session (the user meant those); an
                # ordinary error — a provider 500, a bad tool argument — is reported
                # and the prompt comes back, because losing the whole conversation
                # to one bad turn is a worse outcome than the error itself.
                if isinstance(exc, Exception):
                    renderer.on_error(f"{type(exc).__name__}: {exc}")
                    continue
                cancelled = True
                raise
            offset = _drain_events(
                renderer, session.events, offset, render=render,
                emit_json=args.json, live=streaming,
            )
            renderer.discard_assistant()
            last_result = result
            renderer.on_done(result.final_message)
    except (KeyboardInterrupt, asyncio.CancelledError) as exc:
        # Under `asyncio.run` Ctrl-C arrives as a cancellation of this task. Take
        # it back so the cleanup below runs and the chat ends with "Bye." and a
        # saved session instead of a traceback (#1158).
        task = asyncio.current_task()
        if isinstance(exc, asyncio.CancelledError) and task is not None and task.cancelling():
            task.uncancel()
        print(file=human)
    finally:
        active = False
        renderer.discard_assistant()
        await session.close()

        async def finish() -> None:
            persisted = await _persist_chat_session(store, session, last_result, live.workspace,
                                                    cancelled=cancelled)
            await hooks.on_session_end(
                {
                    "session_id": session.events.session_id,
                    "success": persisted.success,
                    "turns": persisted.turns,
                }
            )

        # Reaps background processes and tears the environment down, saves the
        # session, then releases the lease last (or quarantines).
        await live.close(finish)
    print("Bye.", file=human)
    # 130 like `garuda run`: a turn interrupted by Ctrl-C leaves a cancelled session.
    return 130 if cancelled else 0


async def _persist_chat_session(
    store: SessionStore,
    session: AgentSession,
    last_result: AgentResult | None,
    workspace: str,
    *,
    cancelled: bool = False,
) -> AgentResult:
    """Save the chat conversation so it can be listed and resumed later.

    The final workspace delta is persisted first, from the baseline recorded
    when the chat opened; if it cannot be, the session is saved as failed.
    A chat whose last turn was cancelled is saved as ``cancelled``, keeping the
    earlier turns' messages and the usage already recorded.
    """
    if last_result is not None:
        result = last_result
        if session.context is not None:
            # The shared context holds every turn, not just the final run's view.
            result = AgentResult(
                success=last_result.success,
                final_message=last_result.final_message,
                messages=session.context.get_messages(),
                turns=last_result.turns,
                metadata=dict(last_result.metadata),
            )
    else:
        messages = session.context.get_messages() if session.context else []
        result = AgentResult(success=True, final_message="", messages=messages, turns=0)
    if cancelled:
        result.success = False
    evidence_failed = False
    try:
        result.metadata["workspace_delta"] = await asyncio.to_thread(
            evidence.finish_session_evidence, store, session.events.session_id, workspace
        )
    except Exception as exc:
        evidence_failed = True
        result.success = False
        result.final_message = (
            "Chat failed: authoritative workspace delta could not be recorded "
            f"({type(exc).__name__})."
        )
        result.metadata["workspace_delta_error"] = type(exc).__name__
    try:
        store.finish(session.events.session_id, result)
        if cancelled and not evidence_failed:
            # As for a cancelled SDK or dashboard conversation (ConversationRecord).
            from garuda.runtime.session_state import interrupted

            store.update_meta(session.events.session_id,
                              {"status": "cancelled", "state": interrupted(cancelled=True)})
    except OSError:
        pass
    # Records the ledger observer could not write are taken from the persisted log,
    # as at the end of every other native run (never raises).
    from garuda.observability import usage as usage_ledger

    await asyncio.to_thread(usage_ledger.settle, store, session.events.session_id)
    if cancelled:
        # The cancelled turn wrote no terminal event; without one the trail's last
        # `session_end` is the earlier turn's success, which traces would report.
        from garuda.core.events import EventType

        session.events.append(EventType.SESSION_END, {
            "success": False, "turns": result.turns, "reason": "cancelled"})
    return result
