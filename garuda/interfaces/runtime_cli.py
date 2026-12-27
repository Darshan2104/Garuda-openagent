"""CLI runtime selection, handoff, resume, and recovery commands (P1.6, issue #37).

`garuda runtime list|inspect` renders discovery; `garuda run --runtime`
selects the executor (native default, unchanged); `garuda runtime handoff`
previews by default and executes the handoff transaction only with
`--confirm`; `garuda runtime resume` continues a persisted session through the
real run lifecycle (which classifies first); `garuda runtime recover`
classifies and recovers sessions. Text by default, JSON with `--json`, and
no switch ever happens without explicit confirmation.

Every path resolves through one trusted catalog
(`garuda.agents.setup.build_runtime_catalog`). ACP launches bind the exact
executable one discovery accepted, hold the workspace lease, persist a
unified session with the runtime segment and child record, record the
workspace baseline before the first prompt, and park approvals in the P0.17
broker (`garuda.interfaces.run_guard`).

A confirmed handoff is one-shot: pause → checkpoint → capture → start target
→ acknowledge (ownership and the target segment persisted together, child
recorded) → close the source → deliver the package as the target's first
prompt → close the target and record `target_state: closed`. The session then
stays owned by the target runtime: `recover` reports it `external`, and native
resume refuses instead of silently taking ownership back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from functools import partial
from typing import Any

from garuda.acp.catalog import (
    adapter_for_discovered,
    adapter_for_manifest,
    discover,
    discover_for_launch,
    health_of,
)
from garuda.runtime.recovery import recover, report_to_dict
from garuda.runtime.registry import RuntimeRegistry

logger = logging.getLogger(__name__)

RUNTIME_API_VERSION = "1"


#: Upper bound on the target's first (package-delivery) turn in a CLI handoff.
#: A hung target must not keep the command, its lease, and the process alive.
HANDOFF_DELIVERY_TIMEOUT_SEC = 600.0


class NativeStartupFallback(RuntimeError):
    """Signal that an ACP pre-start failure can safely continue natively."""

    def __init__(self, *, store, events, selection):
        super().__init__("ACP startup fallback selected the native executor")
        self.store = store
        self.events = events
        self.selection = selection


def configured_catalog(
    workspace: str = ".",
    *,
    disabled=None,
    global_settings: dict | None = None,
    project_settings: dict | None = None,
):
    """The one trusted runtime catalog for CLI discovery and execution.

    A thin input adapter over `build_runtime_catalog`: by default it reads the
    strict global trust anchor and the workspace's project settings exactly
    like `prepare_runtime_catalog`. Explicit mappings are the test seam.
    """
    from garuda.agents.setup import build_runtime_catalog, prepare_runtime_catalog

    if global_settings is None and project_settings is None and disabled is None:
        return prepare_runtime_catalog(workspace)
    if global_settings is None:
        from garuda.acp.catalog import load_trusted_runtime_settings

        global_settings = load_trusted_runtime_settings()
    if project_settings is None:
        from garuda.config.agent_home import resolve_agent_home

        project_settings = getattr(resolve_agent_home(workspace), "settings", None) or {}
    return build_runtime_catalog(
        global_settings=global_settings,
        project_settings=project_settings,
        disabled=disabled,
    )


def configured_registry(
    workspace: str = ".",
    *,
    disabled=None,
    global_settings: dict | None = None,
    project_settings: dict | None = None,
) -> RuntimeRegistry:
    """The registry of `configured_catalog` (same builder, same gates)."""
    return configured_catalog(
        workspace,
        disabled=disabled,
        global_settings=global_settings,
        project_settings=project_settings,
    ).registry


def load_configured_manifest_dicts(global_settings: dict | None = None) -> list[dict]:
    """Compatibility list for callers that need the trusted global manifests."""
    from garuda.acp.catalog import builtin_manifest_dicts, load_trusted_runtime_settings

    settings = global_settings if global_settings is not None else load_trusted_runtime_settings()
    extras = settings.get("runtimes", [])
    if not isinstance(extras, list):
        raise ValueError("global settings 'runtimes' must be a list of manifests")
    return [
        {
            "runtime_id": "native",
            "kind": "native",
            "version": "builtin",
            "description": "The in-process Garuda loop.",
        },
        *builtin_manifest_dicts(),
        *extras,
    ]


def acp_adapter_for_workspace(
    workspace: str,
    runtime_name: str,
    *,
    argv_override: list[str] | None = None,
    disabled=None,
    policy=None,
    global_settings: dict | None = None,
    project_settings: dict | None = None,
    store=None,
    persist_dir: str | None = None,
    approval_handler=None,
):
    """Resolve one configured ACP target before constructing its adapter.

    ``approval_handler`` answers the harness's ``session/request_permission``
    asks (see `run_guard.broker_approval_handler`); without one, asks wait for
    an explicit `permission_response`.
    """
    from garuda.acp.catalog import AcpUnavailableError
    from garuda.runtime import RegistryError
    from garuda.runtime.protocol import RuntimeKind
    from garuda.runtime.registry import UnknownRuntime

    workspace = os.path.abspath(workspace)
    catalog = configured_catalog(
        workspace,
        disabled=disabled,
        global_settings=global_settings,
        project_settings=project_settings,
    )
    try:
        catalog.registry.resolve_id(runtime_name)
    except RegistryError as exc:
        raise UnknownRuntime(
            f"Cannot use runtime {runtime_name!r} ({exc})",
            known=[m.runtime_id for m in catalog.registry.manifests]) from exc
    try:
        if argv_override is None:
            manifest, discovered = acp_launch_target(catalog, runtime_name)
            adapter = adapter_for_discovered(
                manifest,
                discovered,
                policy=policy,
                cwd=workspace,
                store=store,
                approval_handler=approval_handler,
                persist_dir=persist_dir,
            )
        else:
            resolved = catalog.registry.get(runtime_name)
            if resolved.kind is not RuntimeKind.ACP:
                raise ValueError(f"Cannot use runtime {runtime_name!r}: not an ACP runtime")
            manifest = catalog.registry.manifest_for(runtime_name)
            adapter = adapter_for_manifest(
                manifest,
                argv_override=list(argv_override),
                policy=policy,
                cwd=workspace,
                store=store,
                approval_handler=approval_handler,
                persist_dir=persist_dir,
            )
    except RegistryError as exc:
        if "disabled by user configuration" in str(exc):
            raise
        raise ValueError(f"Cannot use runtime {runtime_name!r} ({exc})") from exc
    except AcpUnavailableError as exc:
        raise RegistryError(f"runtime {runtime_name!r} is not launchable: {exc}") from exc
    return catalog.registry, adapter


def attach_acp_segment(store, session_id: str, adapter) -> None:
    """Persist one ACP tenure in the session's unified runtime history."""
    from garuda.runtime.session import RuntimeSegment

    unified = store.load_unified(session_id)
    if (
        unified.active.kind == "acp"
        and unified.active.runtime_id == adapter.runtime_id
        and unified.active.native_session_id == adapter.native_session_id
    ):
        return

    authority = adapter.authority
    capabilities = (
        frozenset(set(authority.owners) | set(authority.to_snapshot()))
        if authority is not None
        else frozenset()
    )
    store.attach_runtime_segment(
        session_id,
        RuntimeSegment(
            runtime_id=adapter.runtime_id,
            kind="acp",
            native_session_id=adapter.native_session_id,
            # The adapter's version, never the ACP protocol int (#654).
            version=getattr(adapter, "adapter_version", None) or "unknown",
            capabilities=capabilities,
        ),
    )


def acp_launch_target(catalog, runtime_ref: str):
    """Resolve and discover one ACP runtime for launch: `(manifest, record)`.

    Unknown, disabled, native, and not-installed targets refuse here, before
    any session, lease, or process exists. The returned record's absolute
    executable is what `adapter_for_discovered` launches — no second lookup.
    """
    from garuda.acp.catalog import AcpUnavailableError
    from garuda.runtime.protocol import RuntimeKind

    resolved = catalog.registry.get(runtime_ref)
    if resolved.kind is not RuntimeKind.ACP:
        raise AcpUnavailableError(
            resolved.runtime_id, "not an ACP runtime; use `--runtime native`"
        )
    return discover_for_launch(catalog.registry, runtime_ref)


def cmd_list(
    manifests, *, as_json: bool = False, disabled=None, project_disabled=frozenset()
) -> str:
    found = discover(
        manifests, disabled=disabled or frozenset(), project_disabled=project_disabled
    )
    if as_json:
        return json.dumps([health_of(d) for d in found], indent=2)
    lines = []
    for entry in found:
        lines.extend(entry.describe())
    return "\n".join(lines) + "\n"


def cmd_list_registry(
    registry: RuntimeRegistry, *, as_json: bool = False, project_disabled=frozenset()
) -> str:
    return cmd_list(
        registry.manifests,
        as_json=as_json,
        disabled=registry.disabled_ids,
        project_disabled=project_disabled,
    )


def cmd_inspect(
    manifests,
    runtime_id: str,
    *,
    as_json: bool = False,
    disabled=None,
    project_disabled=frozenset(),
) -> str:
    found = {
        d.runtime_id: d
        for d in discover(
            manifests, disabled=disabled or frozenset(), project_disabled=project_disabled
        )
    }
    if runtime_id not in found:
        raise KeyError(f"unknown runtime {runtime_id!r}")
    entry = found[runtime_id]
    if as_json:
        return json.dumps(health_of(entry), indent=2)
    return "\n".join([*entry.describe(), *entry.describe_auth()]) + "\n"


def cmd_inspect_registry(
    registry: RuntimeRegistry,
    runtime_id: str,
    *,
    as_json: bool = False,
    project_disabled=frozenset(),
) -> str:
    return cmd_inspect(
        registry.manifests,
        runtime_id,
        as_json=as_json,
        disabled=registry.disabled_ids,
        project_disabled=project_disabled,
    )


class HandoffRefused(ValueError):
    """A handoff the preview and ``--confirm`` both refuse before anything moves."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _require_native_source(unified, session_id: str) -> None:
    """Only a natively owned session can be handed off.

    A session an external runtime already owns is refused up front, by the
    preview and by ``--confirm`` alike, with the ways it can actually continue.
    """
    active = unified.active
    if active.kind != "native":
        raise HandoffRefused(
            "runtime.handoff_external_source",
            f"session {session_id} is owned by external runtime {active.runtime_id!r}; "
            "`garuda runtime handoff` hands off native sessions only. Continue it on "
            f"another runtime with `garuda run --resume {session_id} --as <runtime> -t ...`, "
            f"or, once its harness has stopped, `garuda runtime reclaim --session {session_id}`",
        )


def _refuse_native_target(target_id: str) -> None:
    """The native runtime is never a handoff target; resuming is the native path."""
    if target_id == "native":
        raise HandoffRefused(
            "runtime.handoff_native_target",
            "the target is the native runtime itself; resume the session instead "
            "(`garuda runtime resume`)",
        )


def _require_external_target(catalog, target_id: str):
    """Resolve the handoff target through the trusted catalog; only ACP runtimes qualify.

    Shared by the preview and ``--confirm`` so both refuse the same targets:
    the native runtime (:class:`HandoffRefused`), an unknown or disabled id
    (``RegistryError`` from the registry, unchanged), and any resolved runtime
    that is not external. Discovery of the executable is left to ``--confirm``.
    """
    from garuda.runtime.protocol import RuntimeKind

    _refuse_native_target(target_id)
    resolved = catalog.registry.get(target_id)  # unknown/disabled fail closed here
    if resolved.kind is not RuntimeKind.ACP:
        raise HandoffRefused(
            "runtime.handoff_not_external",
            f"{resolved.runtime_id!r} is not an external runtime; resume the session "
            "instead (`garuda runtime resume`)",
        )
    return resolved


def session_record_refusal(store, session_id: str) -> str | None:
    """A one-line ``session.unreadable`` refusal, or None when the record loads.

    ``runtime recover|reclaim|handoff`` need the session's ``meta.json`` as a
    unified session record; a torn, missing or non-record file is refused here
    so the user gets one line instead of a traceback (#1037).
    """
    from garuda.runtime.session import UnifiedSessionError
    from garuda.runtime.strict_store import StorageError

    try:
        meta = store.load_meta(session_id)
        if not isinstance(meta, dict):
            reason = "meta.json is not a session record"
        else:
            store.load_unified(session_id)
            return None
    except FileNotFoundError:
        reason = "meta.json is missing"
    except json.JSONDecodeError:
        reason = "meta.json is not valid JSON"
    except (OSError, ValueError, UnifiedSessionError, StorageError) as exc:
        reason = str(exc) or type(exc).__name__
    return unreadable_session_line(session_id, reason)


def unreadable_session_line(session_id: str, reason: object) -> str:
    """The single ``Error: session.unreadable: ...`` line for a damaged record."""
    reason = " ".join(str(reason).split()) or "unknown error"
    return f"Error: session.unreadable: session {session_id} metadata is unreadable ({reason})"


def cmd_handoff_preview(
    store, session_id: str, target_id: str, *, workspace: str | None = None, catalog=None
) -> str:
    """Show what a switch would do. Reads only; changes nothing.

    Refuses what ``--confirm`` refuses before anything moves, in the same
    order: the native target and a non-native source raise
    :class:`HandoffRefused`; an unknown or disabled target raises
    ``RegistryError``; a target that is not external raises
    :class:`HandoffRefused`. The target is resolved through ``catalog`` or,
    without one, the configured catalog of ``workspace`` (else the session's
    recorded absolute workspace, else the current directory).
    """
    _refuse_native_target(target_id)
    unified = store.load_unified(session_id)
    _require_native_source(unified, session_id)
    if catalog is None:
        if workspace is None:
            recorded = store.load_meta(session_id).get("workspace")
            workspace = recorded if isinstance(recorded, str) and os.path.isabs(recorded) else "."
        catalog = configured_catalog(os.path.abspath(workspace))
    _require_external_target(catalog, target_id)
    lines = [
        f"handoff preview: {session_id} -> {target_id}",
        f"  source runtime: {unified.active.runtime_id} "
        f"(native session {unified.active.native_session_id})",
        f"  changed files: {len(unified.legacy.get('changed_files', [])) or 'see diff'}",
        f"  handoff state: {unified.handoff.get('state', 'none')}",
        "  no switch happens without --confirm",
    ]
    return "\n".join(lines) + "\n"


async def _record_handoff_evidence(
    store, session_id: str, workspace: str
) -> tuple[str, str | None]:
    """Record the session's workspace delta after the handoff target closed.

    Runs before the session is settled, as `run_acp_task` records its delta
    before settling (#928). Returns ``(note, error)``: a one-line note for the
    command output and, when recording failed, the exception type name, which
    settles the session `failed`. Never raises. A non-attributable workspace
    is not an error: `run --runtime` settles it `completed` too.

    Only the delta fields change. The recorded end state stays the native
    segment's: the session's self-check and verification ran on that tree, so
    the brief must keep judging them stale against the target's changes, and
    a native resume after `garuda runtime recover` keeps refusing to carry the
    baseline over a workspace the target changed.
    """
    from garuda.workspace.evidence import FINAL_STATE_KEY, finish_session_evidence

    try:
        prior = store.load_meta(session_id)
        keep: dict = {FINAL_STATE_KEY: prior.get(FINAL_STATE_KEY)}
        if prior.get("workspace_delta_error") is not None:
            keep["workspace_delta_error"] = None  # a fresh delta supersedes it
        evidence = await asyncio.to_thread(
            finish_session_evidence, store, session_id, workspace, extra_meta=keep
        )
    except Exception as exc:
        logger.warning("Handoff workspace evidence failed for %s", session_id, exc_info=True)
        return f"unavailable ({type(exc).__name__})", type(exc).__name__
    if "changed" not in evidence:
        return f"not attributable ({evidence.get('attribution', 'unknown')})", None
    return f"{len(evidence['changed'])} changed file(s) since the session baseline", None


def _settle_after_handoff(
    meta: dict, reply: str = "", *, evidence_error: str | None = None
) -> dict[str, Any]:
    """`record_target_outcome` arguments that settle a cleanly handed-off session.

    The target's turn ended normally and it closed cleanly, so the session's
    terminal status is the target's (`completed`, no verification claimed, as
    for `garuda run --runtime`), not the native source's (#654). Its final
    message is the target's reply, bounded as `garuda run --runtime` stores
    it, so a `completed` session (and a brief of it) never leads with the
    native run's last words. The source's own terminal facts, its final
    message included, stay visible as `source_outcome` in the handoff record.

    When the session's workspace delta could not be recorded
    (``evidence_error``), the session settles `failed` instead, as
    `garuda run --runtime` does (#928), with the error as its final message
    and `workspace_delta_error`.
    """
    from garuda.runtime.session_state import finished

    state = meta.get("state") if isinstance(meta.get("state"), dict) else {}
    source = {"status": meta.get("status"), "outcome": state.get("outcome")}
    stale = ("stop_reason", "error_code", "error_detail")
    source.update({key: meta.get(key) for key in (*stale, "final_message")})
    updates: dict[str, Any] = {
        "status": "completed",
        "verified": False,
        "state": finished(success=True),
    }
    # The source's error fields would otherwise read as this session's error.
    updates.update({key: None for key in stale if meta.get(key) is not None})
    if evidence_error is not None:
        updates.update(
            status="failed",
            state=finished(success=False),
            workspace_delta_error=evidence_error,
            final_message=(
                "Handoff failed: authoritative workspace delta could not be "
                f"recorded ({evidence_error})."
            ),
        )
    elif reply:
        updates["final_message"] = reply[-2000:]
    elif meta.get("final_message") is not None:
        updates["final_message"] = None
    return {
        "source_outcome": {key: value for key, value in source.items()
                           if value is not None and value != ""},
        "session_updates": updates,
    }


async def cmd_handoff_confirm(
    store,
    session_id: str,
    target_id: str,
    *,
    workspace: str | None = None,
    pack_manager=None,
    state=None,
    catalog=None,
    target_argv_override: list[str] | None = None,
    approval=None,
    delivery_timeout: float = HANDOFF_DELIVERY_TIMEOUT_SEC,
) -> str:
    """Execute the handoff transaction against real runtimes (one-shot).

    Resolves and discovers the target through the trusted catalog first
    (unknown, disabled, or missing targets refuse before anything moves), then
    resumes the source — which runs recovery and refuses a session another
    runtime already owns — and takes the workspace lease. The transaction
    acknowledges before delivery: ownership and the target segment are
    persisted, the source closes, and only then is the package sent as the
    target's first prompt (bounded by `delivery_timeout`, approvals via the
    broker; `approval=None` denies every ask, audited). A delivery failure is
    a target failure, never a rollback over the target's changes. The target
    is closed when the command ends and `target_state: closed` is recorded.
    After a clean close the session's workspace delta (cumulative from its
    start baseline) is recorded first, so its changed files include the
    target's; then a delivered turn settles the session `completed`
    (unverified) when that delta was recorded or is honestly not attributable,
    and `failed` when recording it failed, as `garuda run --runtime` does. The
    source's own result stays in `handoff.source_outcome` either way. A failed
    delivery or close records no new evidence.

    ``catalog`` and ``target_argv_override`` are test seams: the override
    replaces the discovered argv for the protocol fixture only.
    """
    from garuda.context.pack import compile_handoff
    from garuda.context.state_card import WorkingState
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard, broker_approval_handler
    from garuda.runtime.handoff import execute_handoff, record_target_outcome
    from garuda.runtime.native import NativeGarudaRuntime

    _refuse_native_target(target_id)
    # The same refusal the preview gives, before any catalog, lease or runtime work.
    _require_native_source(store.load_unified(session_id), session_id)
    if workspace is None:
        recorded = store.load_meta(session_id).get("workspace")
        # A relative record (native sessions store ".") names whatever
        # directory the command happens to run in; guessing would lease,
        # diff, and hand over the wrong tree.
        if not isinstance(recorded, str) or not os.path.isabs(recorded):
            raise ValueError(
                f"session {session_id} records no absolute workspace; "
                "pass --workspace explicitly"
            )
        workspace = recorded
    workspace = os.path.abspath(workspace)
    if catalog is None:
        catalog = configured_catalog(workspace)
    resolved = _require_external_target(catalog, target_id)
    launch = None
    if target_argv_override is None:
        # One discovery, checked now, launched later: the factory below binds
        # this record's absolute executable, so a PATH change after the check
        # cannot substitute a different binary.
        launch = acp_launch_target(catalog, target_id)
    unified = store.load_unified(session_id)
    if state is None:
        try:
            state = WorkingState.from_dict(store.load_state(session_id))
        except Exception:
            state = WorkingState(task=unified.legacy.get("task", session_id))
        if not state.task:
            state.task = unified.legacy.get("task", session_id)
    handoff_body: list[str] = []

    def _checkpoint() -> None:
        doc, body = compile_handoff(
            state,
            source_runtime=unified.active.runtime_id,
            session_id=session_id,
            native_session_id=unified.active.native_session_id or "",
        )
        handoff_body[:] = [body]
        if pack_manager is not None:
            pack_manager.write_handoff(doc, body)

    source = NativeGarudaRuntime(
        agent=None, model=None, tools=[], config=None, permissions=None, store=store
    )
    # Classifies first: prepared switches roll back, ambiguous trails refuse,
    # and a session an external runtime owns is never taken back natively.
    await source.resume(native_session_id=session_id)
    lease = WorkspaceLeaseGuard(workspace, session_id, capacity_key=resolved.runtime_id)
    lease.acquire()
    try:
        lease.start_heartbeat()
        handler, _broker = broker_approval_handler(
            store, session_id, resolved.runtime_id, handler=approval
        )

        def _target_factory():
            # Store-less at start: the target binds its segment and child
            # record once the acknowledgement makes it the active owner.
            if launch is None:
                return adapter_for_manifest(
                    resolved,
                    argv_override=target_argv_override,
                    cwd=workspace,
                    approval_handler=handler,
                    persist_dir=str(store.session_dir(session_id)),
                )
            manifest, record = launch
            return adapter_for_discovered(
                manifest,
                record,
                cwd=workspace,
                approval_handler=handler,
                persist_dir=str(store.session_dir(session_id)),
            )

        delivered: dict[str, Any] = {}

        async def _deliver(target) -> None:
            if not handoff_body:
                raise RuntimeError("handoff package was not generated")
            delivered["turn"] = await lease.race(
                target.prompt(handoff_body[0], timeout=delivery_timeout)
            )
            events, _ = await target.poll_events(0)
            delivered["reply"] = "".join(
                str(event.payload.get("chunk", ""))
                for event in events
                if event.turn == delivered["turn"] and "chunk" in event.payload
            )

        tx, target = await execute_handoff(
            session_id=session_id,
            source=source,
            target_factory=_target_factory,
            store=store,
            checkpoint=_checkpoint,
            deliver=_deliver,
            workspace=workspace,
        )
        # One-shot command: the target is closed (child reaped and retired)
        # and the session records how its owner ended.
        close_error: Exception | None = None
        try:
            await target.close()
        except Exception as exc:
            close_error = exc
        # The target's turn is over and its process is gone: record the
        # session's workspace delta before settling, as `run_acp_task` does
        # after close (#928). A failed close records no evidence and no status.
        # An evidence failure settles the session `failed` and is reported,
        # never raised: ownership and the handoff transaction are unchanged.
        settle: dict[str, Any] = {}
        evidence_note = "not recorded"
        evidence_error: str | None = None
        if close_error is None:
            try:
                evidence_note, evidence_error = await _record_handoff_evidence(
                    store, session_id, workspace
                )
            except BaseException:
                # Interrupted (cancelled) mid-evidence: the target is closed, so
                # keep `target_state` durable; no status is claimed, as
                # `run_acp_task` claims none when cancelled at this step.
                record_target_outcome(
                    store, session_id, tx, "closed", delivered_turn=delivered.get("turn")
                )
                raise
            if delivered.get("turn") is not None:
                settle = _settle_after_handoff(
                    store.load_meta(session_id),
                    delivered.get("reply", ""),
                    evidence_error=evidence_error,
                )
        record_target_outcome(
            store,
            session_id,
            tx,
            "closed" if close_error is None else "failed",
            delivered_turn=delivered.get("turn"),
            **({"reason": f"close: {type(close_error).__name__}"} if close_error else {}),
            **settle,
        )
        if close_error is not None:
            raise close_error
    finally:
        await lease.release()
    reply = " ".join(delivered.get("reply", "").split())
    if len(reply) > 500:
        reply = reply[:240] + " ... " + reply[-240:]
    return (
        f"handoff acknowledged: {session_id} -> {resolved.runtime_id} "
        f"(phase={tx.phase.value}; package delivered as target turn "
        f"{delivered.get('turn')}; target closed)\n"
        f"  target reply: {reply or '(none)'}\n"
        f"  workspace evidence: {evidence_note}\n"
        + (
            "  session failed: authoritative workspace delta could not be "
            f"recorded ({evidence_error})\n"
            if evidence_error is not None
            else ""
        )
        + f"  ownership stays with {resolved.runtime_id}; native resume of this "
        "session is refused (see `garuda runtime recover`)\n"
    )


async def cmd_resume(
    *,
    store,
    session_id: str,
    task: str,
    model,
    agent,
    tools,
    config,
    permissions,
    workspace: str,
    **runner_kwargs,
) -> str:
    """Resume a persisted session through the real run lifecycle.

    Classification runs first (prepared switches roll back, ambiguous trails
    refuse); the restored working state and conversation then continue as a
    new session. Returns a human-readable summary naming both sessions.
    """
    from garuda.core.events import EventStore
    from garuda.interfaces.runner import run_agent_task

    events = EventStore()
    result = await run_agent_task(
        task=task,
        model=model,
        agent=agent,
        tools=tools,
        config=config,
        permissions=permissions,
        workspace=workspace,
        events=events,
        store=store,
        resume=session_id,
        **runner_kwargs,
    )
    return (
        f"resumed {session_id} as {events.session_id}: "
        f"{'success' if result.success else 'failed'} "
        f"in {result.turns} turns\n"
    )


def cmd_recover(store, session_id: str, *, as_json: bool = False) -> str:
    # The operator's explicit recovery also releases leases and capacity slots
    # whose owner is proved dead with no surviving descendants (#676, #703).
    report = recover(store, session_id, release_dead_owner=True)
    from dataclasses import replace

    from garuda.acp.approval_channel import withdraw_dead_session_approvals

    # A dead run's parked approvals are withdrawn so nothing can answer them (#807).
    report = replace(report, notes=(*report.notes,
                                    *withdraw_dead_session_approvals(store, report.session_id)))
    if as_json:
        return json.dumps(report_to_dict(report), indent=2)
    lines = [
        f"session {report.session_id}: {report.state.value}",
        f"  resume: {report.resume_session_id}",
    ]
    lines.extend(f"  note: {note}" for note in report.notes)
    return "\n".join(lines) + "\n"


def cmd_reclaim(store, session_id: str, *, leases=None) -> str:
    """Return a handed-off session to its native tenure (see `reclaim_native`)."""
    from garuda.runtime.recovery import reclaim_native

    report = reclaim_native(store, session_id, leases=leases)
    return (
        f"session {report.session_id}: ownership reclaimed by native "
        f"({report.state.value}); resume with `garuda runtime resume --session "
        f"{report.session_id}`\n"
    )


def support_bundle_dict(store, session_id: str) -> dict[str, Any]:
    """Build the redacted support bundle for one persisted session."""
    from garuda import __version__ as _version
    from garuda.observability.support import build_support_bundle

    try:
        session_dir = store.session_dir(session_id)
    except Exception as exc:
        raise ValueError(f"unknown session {session_id!r}: {exc}") from exc
    if not session_dir.is_dir():
        raise ValueError(f"unknown session {session_id!r}")
    return build_support_bundle(session_dir, garuda_version=_version)


def cmd_support_bundle(
    store,
    session_id: str,
    *,
    mode: str = "support",
    categories: list[str] | None = None,
    preview_digest: str | None = None,
) -> str:
    """Render support, preview, capture receipt, or selected JSON export."""
    if mode == "support":
        payload: Any = support_bundle_dict(store, session_id)
    else:
        from garuda.core.failure_evidence import DiagnosticService

        service = DiagnosticService(store)
        if mode == "preview":
            payload = service.preview(session_id, categories=categories)
        elif mode == "capture":
            payload = service.capture(
                session_id,
                categories=categories or [],
                preview_digest=preview_digest or "",
            )
        elif mode == "export":
            return service.export(session_id, categories=categories) + "\n"
        else:
            raise ValueError(f"unknown diagnostic mode {mode!r}")
    return json.dumps(payload, indent=2) + "\n"


def recover_dict(store, session_id: str) -> dict[str, Any]:
    return report_to_dict(recover(store, session_id))


async def _resume_or_brief(runtime, make_runtime, plan, store, session_id, task, workspace,
                           attached):
    """Reload the agent's own session (a proven adapter), or — when the agent
    no longer offers it — start fresh with the source session's brief (B.7)."""
    from garuda.acp.adapter import ResumeUnavailable
    from garuda.context.tags import with_resume_brief
    from garuda.runtime.resume import as_brief

    try:
        info = await runtime.resume(native_session_id=plan.native_session_id,
                                    session_id=session_id)
        return info, runtime, attached
    except ResumeUnavailable as drift:
        try:
            await runtime.close()
        except Exception:
            logger.warning("Closing the refused resume failed", exc_info=True)
        fallback = as_brief(plan, f"{plan.runtime_id}: {drift}")
        store.update_meta(session_id, fallback.record())
        attached = with_resume_brief(store, fallback, workspace, attached)
        runtime = make_runtime()
        return await runtime.start(task=task, session_id=session_id), runtime, attached


async def run_acp_task(
    task: str,
    *,
    runtime_id: str,
    workspace: str = ".",
    store=None,
    catalog=None,
    approval=None,
    prompt_timeout: float | None = None,
    deadline_sec: float | None = None,
    emit=print,
    format_event=None,
    format_events=None,
    initial_selection=None,
    initial_plan=None,
    attached=None,
    name: str | None = None,
    resume_plan=None,
    role_plan=None,
    lease_capability=None,
    consult_host=None,
    session_id: str | None = None,
    capacity_loan=None,
    starter_record: dict | None = None,
    isolation: str = "shared",
    owned_container: str | None = None,
    owned_docker: str | None = None,
    admitted_runtime: dict | None = None,
    session_record: dict | None = None,
    external_approvals: bool = False,
    mode: str | None = None,
    no_edits: bool = False,
    permission_ceiling: str | None = None,
    permission: str | None = None,
    require_cleanup: bool = False,
    codex_executable: str | None = None,
    before_prompt=None,
    silence_watchdog: dict | None = None,
    repeat_watch: int | None = None,
    after_turn=None,
    status_report=None,
    approvals_allow=(),
    consult_unattached=(),
    approvals_allow_kinds=(),
    separated: bool = False,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Run one task on an ACP runtime under the same invariants as native.

    Order: resolve + discover (refuse before anything exists) → workspace
    lease (a live foreign mutating lease refuses) → persisted unified session
    whose only segment is this runtime → workspace baseline → broker-backed
    approvals → start (the adapter fills the segment and records the child)
    → prompt raced against the lease heartbeat → close (child reaped and
    retired) → final workspace delta → lease release, on every path including
    cancellation. The session status is `completed` when the agent ended its
    turn — Garuda did not verify the result — or `failed`.

    ``deadline_sec`` is the run's wall-clock budget, counted from this call
    (#701). The prompt gets what remains; when it runs out the turn is
    cancelled (`session/cancel`), the agent process is reaped, the session
    settles `failed` with ``stop_reason: deadline`` and
    ``error_code: run.deadline_exceeded``, and ``AcpTimeoutError`` is raised
    (its ``liveness`` is ``"deadline"``).

    ``silence_watchdog`` (``{"silence_sec", "tool_silence_sec"}``, flows only, #828)
    asks the adapter to stop a turn whose harness is silent too long
    (:meth:`AcpRuntime.watch_silence`); the session then settles `failed` with
    ``stop_reason: silence`` and ``error_code: run.silence_exceeded``. Without it,
    as for `garuda run` and the SDK, nothing watches the turn.

    ``repeat_watch`` (an int >= 2, flows only, #1206) asks the adapter to end a turn
    whose harness repeats one failing tool call that many times with the same
    result (:meth:`AcpRuntime.watch_repeats`, applied to every harness session of
    the run, a rotated one too); the session then settles `failed` with
    ``stop_reason: repeated_failure`` and ``error_code: run.repeated_failure``, and
    ``AcpRepeatError`` is raised. Anything else is a ``ValueError`` before anything
    starts. Without it, as for `garuda run` and the SDK, nothing watches the turn.

    ``status_report`` (flows only, #856) is told whether a tool call is in
    flight and whether an approval is parked when either changes
    (:meth:`AcpRuntime.report_status`); a flow step passes its attempt's
    :class:`garuda.flows.live_status.StatusWriter`. Without it nothing is reported.

    ``format_event`` renders one event as one output line; ``format_events``, when
    given, renders a whole turn's events as lines instead (the human ``garuda run``
    output, which joins message chunks). With neither each event is a raw line.

    ``after_turn`` (flows only) is asked after each turn whether to finish, send
    another prompt in the same harness session, or rotate to a fresh harness
    session in this same Garuda session (:mod:`garuda.runtime.turn_hook`).
    Without it a run sends exactly one prompt, as before; with it the outcome
    gains ``turns`` (what the loop did).

    ``approvals_allow`` (flows only, #861) is the role's ``approvals.allow``:
    an ``execute`` ask whose command matches is approved without a person and
    recorded with ``decided_by: allow_list`` (:mod:`garuda.acp.allow_list`).
    A read-only run never uses it. Without it, as for `garuda run` and the
    SDK, every ask goes to ``approval`` as before.

    ``approvals_allow_kinds`` (flows only: a delegate worker's ``("fetch",)``) is
    the ACP tool kinds approved without a person when the ask offers an
    allow-once option and the ask passes the delegate fetch policy
    (:func:`garuda.acp.fetch_policy.public_fetch`: public http(s) URLs, or no
    URL), recorded with ``decided_by: delegate_policy``
    (:meth:`garuda.acp.broker.ApprovalBroker.allow_kinds`); a refused ask is
    recorded as a denial with its reason. With an allow-list too, the
    allow-list is asked first. A read-only run never uses it; without
    it (the default) nothing changes.

    ``permission`` is the run's own permission when it has no role (the CLI's
    explicit ``--permission-mode``); a role run ignores it, and
    ``permission_ceiling`` caps either.

    ``consult_unattached`` (flows only, #927) is the role's ``consult`` targets when the
    caller attaches no ``consult_host``: the grant is inert, so the session records
    ``consult_exposure`` (``consult.transport_unsupported``) once, after start, and prints
    nothing; the flow CLI reports it from the step session. It never enables consulting.

    ``model_id`` (a run with no role: the dashboard chat's model picker) is the exact
    model to select, as a role's ``model_id`` would be: set with
    ``session/set_config_option`` only on a proven adapter, refused otherwise, and
    recorded in the session's ``model``. A role run takes its model from the role.

    ``separated`` (flow steps only, #1137) runs a readonly role on the host instead of
    in Docker, for a harness whose user ``garuda.yaml`` opted in with
    ``readonly_without_docker: copy`` and configures no image
    (:func:`garuda.workspace.confined_acp.readonly_tier`). The caller passes a
    throwaway copy as ``workspace``; the harness runs in its read-only mode, which
    must be confirmed, with every ask denied; on Claude Code ``session/new`` also asks
    the adapter to remove its write and shell tools
    (:func:`~garuda.workspace.confined_acp.separated_session_meta`). The session
    records ``readonly_tier`` (``kind: separated`` and the confirmed mode), never
    ``confinement``. Without it nothing changes.
    """
    if repeat_watch is not None and (
            isinstance(repeat_watch, bool) or not isinstance(repeat_watch, int)
            or repeat_watch < 2):
        raise ValueError("repeat_watch must be an int >= 2 or None")
    import time

    from garuda.acp.protocol import AcpRepeatError
    from garuda.core.events import EventStore
    from garuda.core.sessions import SessionStore
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard, broker_approval_handler
    from garuda.runtime.roles import (
        RolePlan,
        RoleRefused,
        acp_options,
        acp_permission,
        check_provable,
        required_authority,
    )
    from garuda.runtime.session import RuntimeSegment
    from garuda.workspace.evidence import begin_session_evidence, finish_session_evidence

    started_at = time.monotonic()
    if deadline_sec is not None and not (
            isinstance(deadline_sec, (int, float)) and math.isfinite(deadline_sec) and deadline_sec > 0):
        raise ValueError("deadline_sec must be a finite number of seconds > 0")
    workspace = os.path.abspath(workspace)
    if codex_executable is not None and (
            runtime_id != "codex" or not os.path.isabs(codex_executable)):
        raise ValueError("a quota-bound Codex executable must be an absolute Codex path")
    if model_id is not None and role_plan is not None:
        raise ValueError("a role run takes its model from the role, not model_id")
    if catalog is None:
        catalog = configured_catalog(workspace)
    permission = acp_permission(role_plan, mode=mode, no_edits=no_edits,
                                ceiling=permission_ceiling, requested=permission)
    readonly = permission == "readonly"
    if separated and (not readonly or role_plan is None or owned_container is not None
                      or owned_docker is not None or admitted_runtime is not None
                      or consult_host is not None):
        raise ValueError("a separated run is a readonly role's flow step on the host only")
    # Readonly ACP runs use the adapter in the confinement image (or, opted in, the
    # separated tier on the host).
    confinement = None
    if owned_container is not None or owned_docker is not None:
        import re

        from garuda.runtime.role_control import RoleControlClient

        if (type(lease_capability) is not RoleControlClient
                or not isinstance(owned_container, str) or not isinstance(owned_docker, str)
                or not os.path.isabs(owned_docker) or "\0" in owned_docker
                or re.fullmatch(r"[0-9a-f]{64}", owned_container) is None
                or role_plan is None or role_plan.kind != "acp" or role_plan.permissions != "readonly"):
            raise ValueError("owned confinement requires the parent's role control and readonly role")
    if readonly and not separated:
        from garuda.acp.catalog import DiscoveredRuntime
        from garuda.runtime.protocol import RuntimeKind
        from garuda.workspace.confined_acp import ConfinementRefused, required_confinement

        manifest = catalog.registry.manifest_for(runtime_id)
        if manifest.kind is not RuntimeKind.ACP:
            raise ConfinementRefused("the selected runtime is not an ACP harness")
        confinement = required_confinement(manifest.runtime_id, role_plan)
        record = DiscoveredRuntime(runtime_id=manifest.runtime_id, kind="acp", available=True)
    elif admitted_runtime is not None:
        from garuda.acp.catalog import DiscoveredRuntime
        from garuda.runtime.role_control import RoleControlClient

        if (type(lease_capability) is not RoleControlClient
                or set(admitted_runtime) != {"runtime_id", "executable", "version"}
                or admitted_runtime["runtime_id"] != runtime_id
                or not isinstance(admitted_runtime["executable"], str)
                or not os.path.isabs(admitted_runtime["executable"])
                or not isinstance(admitted_runtime["version"], str)):
            raise ValueError("admitted runtime must match its owned role control")
        catalog.registry.get(runtime_id)
        manifest = catalog.registry.manifest_for(runtime_id)
        record = DiscoveredRuntime(runtime_id=runtime_id, kind="acp", available=True,
                                   executable=admitted_runtime["executable"], version=admitted_runtime["version"])
    else:
        if separated:
            from garuda.workspace.confined_acp import (
                ConfinementRefused,
                readonly_tier,
                separated_unsupported,
            )

            if readonly_tier(role_plan.harness, runtime_id) != "separated":
                raise ConfinementRefused(
                    separated_unsupported(role_plan.harness, runtime_id)
                    or "the separated read-only tier needs readonly_without_docker: copy "
                       "and no confinement image in your user garuda.yaml")
        manifest, record = acp_launch_target(catalog, runtime_id)
    option_plan = role_plan
    if option_plan is None:
        # A run with no role still runs in a mode its permission allows (#700).
        option_plan = RolePlan(role="", runtime_id=manifest.runtime_id, kind="acp",
                               permissions=None if readonly else permission,
                               model_id=model_id)
    options: dict[str, str] = {}
    adapter_version = getattr(record, "version", "unknown")
    # The most the agent's reported mode may need; checked before the prompt on
    # every harness (#700, #732).
    try:
        required = required_authority(option_plan, ceiling=permission)
        if confinement is not None:
            check_provable(option_plan)
        else:
            options = acp_options(option_plan, adapter_version, ceiling=permission)
    except RoleRefused as exc:
        exc.harness_closed = True  # refused before any harness process exists
        raise

    store = store or SessionStore()
    if capacity_loan is not None and lease_capability is not None:
        raise ValueError("capacity and workspace delegations cannot be combined")
    if codex_executable is not None and (confinement is not None or record.version != "2.1.1"):
        raise ValueError("quota-bound Codex execution requires the proved host codex-acp 2.1.1 adapter")
    events = EventStore(session_id)
    session_id = events.session_id
    from garuda.interfaces.session_service import choose_workspace, discard_new_worktree, plan_meta

    workspace, worktree = choose_workspace(
        store, workspace, session_id, isolation,
        resume=resume_plan.source if resume_plan is not None else None,
        resume_all_projects=True)
    if confinement is not None and owned_container is None:
        from garuda.runtime.lineage_scope import note_unscanned
        from garuda.workspace.confined_acp import preflight

        note_unscanned("it ran in a Docker container, which is outside the process scan")
        try:
            preflight(workspace, confinement)
        except BaseException:
            discard_new_worktree(worktree)
            raise
    if lease_capability is not None:
        from garuda.interfaces.session_service import acquire_lease

        lease = acquire_lease(workspace, session_id, capacity_key=manifest.runtime_id,
                              capability=lease_capability, worktree_plan=worktree)
    else:
        try:
            lease = WorkspaceLeaseGuard(workspace, session_id, capacity_key=manifest.runtime_id,
                                        mode="read-only" if readonly else "mutating",
                                        capacity_loan=capacity_loan)
            lease.acquire()
        except BaseException:
            discard_new_worktree(worktree)
            raise
    runtime = None
    info = None
    began = False
    transferred_to_native = False
    deadline_hit = False
    silence_hit = False
    cancel_reason: str | None = None
    outcome: dict[str, Any] | None = None
    failure: Exception | None = None
    try:
        store.begin(
            session_id,
            task=task,
            # The exact model a role selects; the harness's default otherwise.
            model=f"acp:{manifest.runtime_id}" + (
                f"/{option_plan.model_id}" if option_plan.model_id else ""),
            agent=manifest.runtime_id,
            workspace=workspace,
            name=name,
            runtime_segment=RuntimeSegment(
                runtime_id=manifest.runtime_id, kind="acp",
                version=getattr(record, "version", manifest.version)
            ),
        )
        began = True
        # An ACP harness runs only in the local host workspace (other kinds refuse
        # before this); a readonly run's container is recorded as `confinement` (#726).
        store.update_meta(session_id, {"workspace_kind": "local"})
        if session_record:
            store.update_meta(session_id, session_record)
        if deadline_sec is not None or silence_watchdog:
            store.update_meta(session_id, {"limits": {
                **({"deadline_sec": deadline_sec} if deadline_sec is not None else {}),
                **{key: value for key, value in (silence_watchdog or {}).items()
                   if value is not None}}})
        if worktree:
            store.update_meta(session_id, plan_meta(worktree))
        if starter_record is not None:
            store.update_meta(session_id, {"starter": starter_record})
        if confinement is not None:
            store.update_meta(session_id, {"confinement": {
                "kind": "docker", "image": confinement.image, "source": "read-only"}})
        separated_meta = separated_tier = None
        if separated:
            # Separation, not confinement: never recorded as `confinement` (#1137).
            # The mode is added once the agent has confirmed it; the tools are the
            # ones asked to be removed (the adapter does not echo the request).
            from garuda.workspace.confined_acp import SEPARATED_DISALLOWED_TOOLS, separated_session_meta

            separated_meta = separated_session_meta(runtime_id)
            separated_tier = {"kind": "separated", "method": "copy",
                              **({"disallowed_tools": list(SEPARATED_DISALLOWED_TOOLS[runtime_id])}
                                 if separated_meta is not None else {})}
            store.update_meta(session_id, {"readonly_tier": separated_tier})
        if resume_plan is not None:
            store.update_meta(session_id, resume_plan.record())
        if attached is not None:
            from garuda.context.tags import record_links

            record_links(store, session_id, attached)
        if initial_selection is not None:
            if initial_selection.selected != manifest.runtime_id:
                raise ValueError(
                    "initial selection and ACP launch disagree: "
                    f"{initial_selection.selected!r} != {manifest.runtime_id!r}"
                )
            from garuda.runtime.selection import record_initial_selection

            record_initial_selection(store, session_id, initial_selection)
        from garuda.agents.setup import resolve_and_record_routing

        if not readonly:
            resolve_and_record_routing(
                workspace=workspace,
                store=store,
                session_id=session_id,
                pin=runtime_id,
            )
        lease.start_heartbeat()
        if readonly:
            from garuda.workspace.no_edits import deny_all

            approval, external_approvals = deny_all, False
        # A background step's parked asks wait `approvals.park_timeout_sec` (#834).
        park = {}
        if external_approvals:
            from garuda.config.garuda_yaml import park_timeout_sec

            park = {"timeout_sec": park_timeout_sec(workspace)}
        handler, broker = broker_approval_handler(
            store, session_id, manifest.runtime_id, handler=approval, external=external_approvals,
            **park,
        )
        allow_list = None
        if approvals_allow and not readonly and confinement is None:
            allow_list = broker.allow_list(approvals_allow, workspace, session_id=session_id,
                                           runtime_id=manifest.runtime_id)
        if approvals_allow_kinds and not readonly and confinement is None:
            from garuda.acp.fetch_policy import public_fetch

            allow_list = _first_allowed(allow_list, broker.allow_kinds(
                approvals_allow_kinds, session_id=session_id, runtime_id=manifest.runtime_id,
                check=public_fetch))

        def make_runtime():
            runtime = build_runtime()
            if silence_watchdog:
                runtime.watch_silence(**silence_watchdog)
            if repeat_watch is not None and hasattr(runtime, "watch_repeats"):
                runtime.watch_repeats(repeat_watch)
            if status_report is not None and hasattr(runtime, "report_status"):
                runtime.report_status(status_report)
            if allow_list is not None:
                runtime.allow_commands(allow_list)
            if consult_host is not None and confinement is None:  # no host socket in a container
                runtime.attach_consult(consult_host)  # exposed only for a proved adapter (G.3)
            return runtime

        def build_runtime():
            definition = role_plan.record().get("agent") if role_plan is not None else None
            if confinement is not None:
                from garuda.acp.catalog import adapter_for_manifest
                from garuda.workspace.confined_acp import CONTAINER_WORKSPACE, _docker_env, docker_argv

                command = list(confinement.command or manifest.command)
                argv = ([owned_docker, "start", "--attach", "--interactive", owned_container]
                        if owned_container is not None else docker_argv(workspace, confinement, command))
                return adapter_for_manifest(
                    manifest, argv_override=argv,
                    cwd=CONTAINER_WORKSPACE, store=store,
                    confined_approval_handler=partial(
                        broker.decide_confined_acp, session_id=session_id, runtime_id=manifest.runtime_id),
                    persist_dir=str(store.session_dir(session_id)),
                    agent_definition=definition,
                    extra_env=_docker_env(),
                )
            return adapter_for_discovered(
                manifest,
                record,
                cwd=workspace,
                store=store,
                approval_handler=handler,
                persist_dir=str(store.session_dir(session_id)),
                agent_definition=definition,
                **({"extra_env": {"CODEX_PATH": codex_executable}} if codex_executable else {}),
                **({"session_meta": separated_meta} if separated_meta is not None else {}),
            )

        runtime = make_runtime()
        # Capture a baseline before start solely for the narrow startup
        # fallback gate. Evidence begins only after a successful start, so a
        # native fallback owns its own evidence span on this same session.
        from garuda.workspace.diff import capture_baseline

        baseline_before = capture_baseline(workspace)
        try:
            if resume_plan is not None and resume_plan.mode == "acp":
                info, runtime, attached = await _resume_or_brief(
                    runtime, make_runtime, resume_plan, store, session_id, task,
                    workspace, attached,
                )
            else:
                info = await runtime.start(task=task, session_id=session_id)
        except Exception as start_error:
            if resume_plan is not None:
                raise
            if role_plan is not None:
                # A role is bound to its harness: its start failure (logged out,
                # timed out, ...) refuses with that cause. Only the role's own
                # pre-start chain (`choose`) can have chosen another runtime.
                from garuda.context.redact import redact_text
                from garuda.runtime.roles import RoleRefused

                if isinstance(start_error, RoleRefused):
                    raise
                detail, _ = redact_text(str(start_error))
                detail = " ".join(detail.splitlines()) or type(start_error).__name__
                raise RoleRefused(
                    "role.start_failed",
                    f"role {role_plan.role} could not start on {manifest.runtime_id}: {detail}",
                ) from start_error
            if readonly or initial_plan is None:
                raise
            from garuda.runtime.selection import (
                SelectionError,
                record_initial_selection,
                select_startup_fallback,
            )
            from garuda.runtime.session import RuntimeSegment

            fallback = select_startup_fallback(
                initial_plan.selection,
                initial_plan.request,
                initial_plan.candidates,
                baseline_before=baseline_before,
                workspace=workspace,
            )
            if fallback.selected != "native":
                raise SelectionError(
                    "ACP startup fallback must select the native executor"
                ) from start_error
            # Preserve the failed ACP tenure and transfer ownership to native
            # in the same session before the native runtime is constructed.
            record_initial_selection(store, session_id, fallback)
            store.attach_runtime_segment(
                session_id, RuntimeSegment(runtime_id="native", kind="native")
            )
            transferred_to_native = True
            raise NativeStartupFallback(
                store=store, events=events, selection=fallback
            ) from start_error
        if consult_host is not None:  # a role's consult grant that is inert is said so (#655)
            from garuda.consult.handshake import record_exposure

            record_exposure(consult_host, store, session_id, confined=confinement is not None)
        elif consult_unattached:  # a flow step's grant, with no host attached (#927)
            from garuda.consult.handshake import record_unattached

            record_unattached(store, session_id, targets=consult_unattached, emit=lambda _line: None)
        # What the agent offered, before any of it is applied: a run refused while its
        # role is applied still shows the options and modes on offer (#691).
        _record_negotiated(store, session_id, runtime)
        if confinement is not None:
            # The image's adapter version comes from its own handshake.
            adapter_version = runtime.reported_adapter_version
            options = acp_options(option_plan, adapter_version, ceiling=permission)
        applied = await runtime.set_config_options(
            options, adapter_version=adapter_version)
        if role_plan is None and applied:
            store.update_meta(session_id, {"acp_options": applied})
        # Whatever was set, the agent must now report a mode the run allows.
        # A confined readonly run: the read-only mount stops writes. A separated
        # one is not confined, so its mode itself must be one known to be readonly.
        effective_mode = runtime.confirm_mode(required, permission=permission,
                                              confined=confinement is not None)
        store.update_meta(session_id, {"acp_mode": effective_mode})
        if separated:
            # The mode the agent actually confirmed, not the one asked for (#1137).
            store.update_meta(session_id, {"readonly_tier": {
                **separated_tier, "mode": (effective_mode or {}).get("mode")}})
        if role_plan is not None:
            store.update_meta(session_id, {"role": role_plan.record(
                adapter={"runtime_id": manifest.runtime_id,
                         "version": adapter_version},
                options=applied, mode=effective_mode)})
            from garuda.observability import usage as usage_ledger

            usage_ledger.record_fallback_start(store, session_id)
        begin_session_evidence(store, session_id, workspace, "local")
        from garuda.agents.role_agent import with_instructions
        from garuda.context.tags import prompt_with

        # Reloaded sessions may have used a different definition. Include the
        # current role's instructions with the first task of this run.
        first_message = with_instructions(role_plan, task)
        if before_prompt is not None:
            await before_prompt()
        from garuda.acp.protocol import AcpTimeoutError

        async def one_turn(runtime, text):
            nonlocal deadline_hit, silence_hit
            timeout = prompt_timeout
            if deadline_sec is not None:
                remaining = max(0.0, deadline_sec - (time.monotonic() - started_at))
                timeout = remaining if timeout is None else min(timeout, remaining)
            try:
                return await lease.race(runtime.prompt(text, timeout=timeout))
            except AcpTimeoutError as exc:
                if getattr(exc, "liveness", None) == "silence":
                    silence_hit = True  # the opt-in watchdog (#828) cancelled and reaped
                    raise
                if deadline_sec is None:
                    raise
                # The adapter has sent session/cancel and reaped the agent; the
                # session settles failed below with the deadline as its cause.
                deadline_hit = True
                deadline_error = AcpTimeoutError(
                    f"the run exceeded --deadline-sec {deadline_sec:g}; the ACP turn was "
                    "cancelled and the agent stopped")
                deadline_error.liveness = "deadline"
                raise deadline_error from exc

        def show(batch):
            # ``format_events`` sees a whole turn (to join chunks); ``format_event``
            # one event; neither keeps the legacy per-event line.
            if format_events is not None:
                lines = format_events(batch)
            elif format_event is not None:
                lines = [format_event(event) for event in batch]
            else:
                lines = [f"[{event.kind.value} t{event.turn}] {event.payload}" for event in batch]
            for line in lines:
                emit(line)

        if after_turn is None:
            turn = await one_turn(runtime, prompt_with(attached, first_message))
            events, _ = await runtime.poll_events(0)
            event_count = len(events)
            loop_record = None
        else:
            def swap(new_runtime, new_info):
                nonlocal runtime, info
                runtime, info = new_runtime, new_info

            turn, events, event_count, loop_record = await _turn_loop(
                after_turn, runtime, info, one_turn, prompt_with(attached, first_message),
                swap=swap, make_runtime=make_runtime, session_id=session_id, task=task,
                started_at=started_at, lease=lease, deadline_sec=deadline_sec,
                record_usage=lambda finished, finished_info: _record_acp_usage(
                    store, session_id, finished, manifest.runtime_id, record, finished_info,
                    confined=confinement is not None),
                configure=lambda fresh: _configure_rotated(
                    store, session_id, fresh, options, adapter_version, required,
                    permission, confinement is not None,
                    separated_tier=separated_tier),
                first_message=lambda text: prompt_with(attached, with_instructions(role_plan, text)),
                emit=show)
        show(events)
        # The agent's own words, bounded: what a brief of this session reports
        # as its output (B.7). Never a transcript.
        reply = _said(events)
        if reply:
            store.update_meta(session_id, {"final_message": reply[-2000:]})
        outcome = {
            "session_id": session_id,
            "native_session_id": info.native_session_id,
            # Denied tool calls: a completed turn may still have been blocked (#691).
            "approvals": _approval_summary(store, session_id),
            "turn": turn,
            # How the harness ended the turn (#824): its raw v1 stopReason and whether
            # Garuda denied an action in it. Additive; the status below is unchanged.
            "stop_reason": (getattr(runtime, "last_turn", None) or {}).get("stop_reason"),
            "approval_denied": (getattr(runtime, "last_turn", None) or {}).get("approval_denied"),
            "events": event_count,
            # In memory only: flow artifacts and consult answers sit at the end
            # of replies longer than the stored summary.
            "reply": reply,
        }
        if loop_record is not None:
            # Only with `after_turn`: the turns this run sent (additive).
            outcome["turns"] = loop_record
    except Exception as exc:
        failure = exc
        if began and not transferred_to_native:
            _record_run_error(store, session_id, exc)
        if runtime is not None:
            # How the harness ended its last turn (#824), for a caller that keeps
            # the typed cause of a failed run (a checked flow's worker, #828).
            try:
                exc.acp_stop_reason = (getattr(runtime, "last_turn", None) or {}).get("stop_reason")
            except AttributeError:
                pass  # an exception type that takes no attributes keeps its own cause
        raise
    except asyncio.CancelledError as exc:
        # Ctrl-C or SIGTERM of `garuda run` names its reason (#807, #808).
        cancel_reason = (exc.args[0] if exc.args and isinstance(exc.args[0], str) else "") \
            or "task cancelled"
        if began:
            try:
                from garuda.runtime.recovery import record_cancel

                record_cancel(store, session_id, boundary="turn", reason=cancel_reason)
            except Exception:
                logger.warning("Failed to record ACP task cancellation", exc_info=True)
        raise
    finally:
        try:
            # A failure says whether its harness is proved gone: none was built,
            # or close() terminated and reaped its whole process group. A confined
            # harness's container can outlive its Docker client, so it never is
            # here. ``close_error`` names a close that raised. A flow settles a
            # proved start refusal as a failed attempt and quarantines a failed
            # turn whose close raised; nothing else reads them.
            harness_closed = runtime is None
            close_error: str | None = None
            if runtime is not None:
                try:
                    await runtime.close()
                    harness_closed = confinement is None
                except Exception as exc:
                    close_error = f"{type(exc).__name__}: {exc}"
                    logger.warning("ACP runtime close failed", exc_info=True)
                    if require_cleanup:
                        from garuda.runtime.process_supervision import CleanupUncertain

                        await lease.stop_heartbeat()
                        raise CleanupUncertain("ACP cleanup failed; quota continuation refused") from exc
            if failure is not None:
                try:
                    failure.harness_closed = harness_closed
                    failure.close_error = close_error
                except AttributeError:
                    pass  # an exception type that takes no attributes keeps its own cause
            if began and not transferred_to_native and runtime is not None:
                # After close, on every path: a failed or cancelled turn still cost what
                # the adapter reported, and a report sent after the turn's result has
                # arrived by now (#690). Never raises.
                await _record_acp_usage(store, session_id, runtime, manifest.runtime_id,
                                        record, info, confined=confinement is not None)
            if began and not transferred_to_native:
                status = "failed"
                if outcome is not None:
                    try:
                        outcome["workspace_delta"] = await asyncio.to_thread(
                            finish_session_evidence, store, session_id, workspace
                        )
                        status = "completed"
                    except Exception as exc:
                        outcome["workspace_delta_error"] = type(exc).__name__
                try:
                    from garuda.runtime.session_state import finished

                    settled = {
                        "status": status,
                        "verified": False,
                        # The external harness's own checks are not Garuda's
                        # completion gate: no self-check, no verification.
                        "state": finished(success=status == "completed"),
                    }
                    if deadline_hit:
                        settled.update(stop_reason="deadline", error_code="run.deadline_exceeded")
                    elif silence_hit:
                        settled.update(stop_reason="silence", error_code="run.silence_exceeded")
                    elif isinstance(failure, AcpRepeatError):
                        settled.update(stop_reason="repeated_failure",
                                       error_code="run.repeated_failure")
                    elif cancel_reason is not None and outcome is None:
                        # A cancelled run is not a failure (#808): its parked
                        # approval was withdrawn by the broker on the way out.
                        from garuda.runtime.session_state import interrupted

                        settled.update(status="cancelled", state=interrupted(cancelled=True),
                                       stop_reason="cancelled", error_code="run.cancelled",
                                       error_detail=cancel_reason)
                    store.update_meta(session_id, settled)
                except Exception:
                    logger.warning("Failed to record ACP session status", exc_info=True)
                if outcome is not None:
                    outcome["status"] = status
        finally:
            await lease.release()
            if not began:
                discard_new_worktree(worktree)
    return outcome


def _first_allowed(*decides):
    """One ``decide(action, tool_call)`` trying each given one in order; the first
    allowed decision wins, else ``None``. ``None`` entries are skipped."""
    decides = [decide for decide in decides if decide is not None]
    if len(decides) == 1:
        return decides[0]

    def decide(action, tool_call):
        for one in decides:
            decision = one(action, tool_call)
            if decision or getattr(decision, "final", False):
                return decision
        return None

    return decide


def _reply_of(events) -> str:
    return "".join(
        str(e.payload.get("chunk") or "") for e in events
        if e.kind.value == "message" and "thought" not in e.payload
    )


def _said(events) -> str:
    """The reply for a person to read: what the agent said before and after a tool call are
    two paragraphs. ``_reply_of`` keeps the exact text, which output blocks are read from."""
    out, worked = "", False
    for e in events:
        if e.kind.value == "tool_call":
            worked = True
        chunk = _reply_of([e])
        if not chunk:
            continue
        if worked and out and not out[-1].isspace() and not chunk[0].isspace():
            out += "\n\n"
        out, worked = out + chunk, False
    return out


def _turn_context(events) -> tuple[int | None, int | None]:
    """The harness's last context report (``usage_update``) among ``events``."""
    used = size = None
    for event in events:
        usage = event.payload.get("usage") if event.kind.value == "message" else None
        if isinstance(usage, dict):
            if type(usage.get("context_used")) is int:
                used = usage["context_used"]
            if type(usage.get("context_size")) is int:
                size = usage["context_size"]
    return used, size


async def _configure_rotated(store, session_id, runtime, options, adapter_version, required,
                             permission, confined, *, separated_tier=None) -> None:
    """A rotated harness session gets the role's options and mode check again."""
    _record_negotiated(store, session_id, runtime)
    await runtime.set_config_options(options, adapter_version=adapter_version)
    mode = runtime.confirm_mode(required, permission=permission, confined=confined)
    store.update_meta(session_id, {"acp_mode": mode})
    if separated_tier is not None:  # the rotated session's confirmed mode (#1137)
        store.update_meta(session_id, {"readonly_tier": {
            **separated_tier, "mode": (mode or {}).get("mode")}})


async def _turn_loop(after_turn, runtime, info, one_turn, first_prompt, *, swap, make_runtime,
                     session_id, task, started_at, lease, deadline_sec, record_usage, configure,
                     first_message, emit):
    """Send turns while ``after_turn`` asks for more (:mod:`garuda.runtime.turn_hook`).

    Returns the last turn's number and events, the run's event count and what
    the loop did. ``swap`` keeps the caller's runtime the live one, so its
    ``finally`` closes whichever harness session is current on every path.
    """
    import inspect
    import time

    from garuda.acp.protocol import AcpError, AcpTimeoutError, AcpUsageLimitError
    from garuda.runtime.protocol import LifecycleState
    from garuda.runtime.turn_hook import TurnReport

    text = first_prompt
    turns = session_turns = 0
    total_events = 0
    session_started = time.monotonic()
    native_ids = [info.native_session_id]
    rotations = continuations = 0
    cursor = 0
    while True:
        turns += 1
        session_turns += 1
        error = None
        turn = None
        try:
            turn = await one_turn(runtime, text)
        except (AcpTimeoutError, AcpUsageLimitError):
            raise  # a deadline, silence or usage limit always stops as today
        except AcpError as exc:
            error = exc
        events, cursor = await runtime.poll_events(cursor)
        total_events += len(events)
        last = getattr(runtime, "last_turn", None) or {}
        used, size = _turn_context(events)
        now = time.monotonic()
        report = TurnReport(
            turn=turns, session_turn=session_turns, harness_sessions=len(native_ids),
            native_session_id=info.native_session_id, reply=_reply_of(events),
            stop_reason=last.get("stop_reason"), approval_denied=bool(last.get("approval_denied")),
            denied=tuple(getattr(runtime, "last_denied", ()) or ()),
            context_used=used, context_size=size, error=error,
            elapsed_sec=now - started_at, session_elapsed_sec=now - session_started,
            live=error is None and runtime.state is LifecycleState.IDLE)
        decision = after_turn(report)
        if inspect.isawaitable(decision):
            decision = await decision
        if decision.action == "finish":
            if error is not None and not decision.extra.get("ignore_error"):
                raise error
            loop = {"turns": turns, "rotations": rotations, "continuations": continuations,
                    "harness_sessions": native_ids}
            return turn, events, total_events, loop
        emit(events)
        if decision.action == "next":
            if not report.live:
                raise RuntimeError("after_turn asked for another turn in a closed harness session")
            continuations += 1
            text = decision.prompt
            continue
        if decision.action != "rotate":
            raise ValueError(f"unknown after_turn action {decision.action!r}")
        if decision.delay_sec > 0:
            delay = decision.delay_sec
            if deadline_sec is not None:
                delay = min(delay, max(0.0, deadline_sec - (time.monotonic() - started_at)))
            await lease.race(asyncio.sleep(delay))
        await runtime.close()
        await record_usage(runtime, info)
        fresh = make_runtime()
        swap(fresh, info)
        runtime = fresh
        info = await runtime.start(task=task, session_id=session_id)
        swap(runtime, info)
        await configure(runtime)
        native_ids.append(info.native_session_id)
        rotations += 1
        session_turns = 0
        session_started = time.monotonic()
        cursor = 0
        text = first_message(decision.prompt)


def _approval_summary(store, session_id: str) -> dict | None:
    try:
        from garuda.core.approval_outcome import approval_summary

        return approval_summary(store.load_meta(session_id))
    except Exception:
        logger.warning("ACP approval summary unreadable", exc_info=True)
        return None


def _record_negotiated(store, session_id: str, runtime) -> None:
    """The agent's identity, offered options and modes, and what the session request
    sent, into the session (#691, #726); with the agent segment its events carry."""
    try:
        updates = {"acp_session": runtime.negotiated_session()}
        segment = getattr(runtime, "agent_segment", None)
        if isinstance(segment, dict):
            updates["agent_segment"] = {key: segment.get(key) for key in (
                "id", "name", "digest", "runtime", "kind", "reported_agent", "reported_version",
                "native_session_id") if segment.get(key) is not None}
            if segment.get("digest"):
                updates["agent_digest"] = segment["digest"]
        store.update_meta(session_id, updates)
    except Exception:
        logger.warning("ACP session options not recorded", exc_info=True)


def _record_run_error(store, session_id: str, exc: BaseException) -> None:
    """Why an ACP run failed: its stable code and a bounded, redacted message (#691)."""
    try:
        from garuda.context.redact import redact_text

        code = getattr(exc, "code", None)
        if not isinstance(code, str) or not code:
            code = f"acp.rpc_{code}" if type(code) is int else type(exc).__name__
        message, _ = redact_text(" ".join(str(exc).split()))
        updates = {"error_code": code[:120], "error_detail": message[:500] or None}
        from garuda.acp.protocol import rate_limit_fields

        # A usage limit's structured reset, never text (#824).
        if limit := rate_limit_fields(getattr(exc, "rate_limit", None), validated=True):
            updates["error_limit"] = limit
        store.update_meta(session_id, updates)
    except Exception:
        logger.warning("ACP run error not recorded", exc_info=True)


async def _record_acp_usage(store, session_id: str, runtime, runtime_id: str, record, info, *,
                            confined: bool) -> None:
    """The last usage report the adapter sent this run, into the usage ledger.

    A confined run is keyed by the adapter version the image's own handshake
    reported (the host catalog never saw that binary) and marked ``confined``.
    A host run is keyed by the discovered version, or by the handshake's when
    discovery could not determine one (#755).
    """
    try:
        from garuda.observability.usage import record_turn_acp_usage

        events, _ = await runtime.poll_events(0)
        reported = getattr(runtime, "reported_adapter_version", None) or "unknown"
        discovered = getattr(record, "version", None)
        version = (reported if confined or not discovered or discovered == "unknown"
                   else discovered)
        native_id = getattr(info, "native_session_id", None)
        record_turn_acp_usage(store, session_id, events, runtime_id=runtime_id,
                              adapter_version=version, segment=native_id or session_id,
                              confined=confined)
    except Exception:
        logger.warning("acp usage not recorded", exc_info=True)


__all__ = [
    "HANDOFF_DELIVERY_TIMEOUT_SEC",
    "acp_launch_target",
    "RUNTIME_API_VERSION",
    "NativeStartupFallback",
    "acp_adapter_for_workspace",
    "attach_acp_segment",
    "cmd_handoff_confirm",
    "cmd_handoff_preview",
    "cmd_inspect",
    "cmd_inspect_registry",
    "cmd_list",
    "cmd_list_registry",
    "cmd_reclaim",
    "cmd_recover",
    "cmd_resume",
    "cmd_support_bundle",
    "configured_catalog",
    "configured_registry",
    "load_configured_manifest_dicts",
    "recover_dict",
    "run_acp_task",
    "support_bundle_dict",
]
