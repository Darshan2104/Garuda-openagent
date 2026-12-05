"""Handoff transaction state machine (P0.10, issue #18).

A runtime switch is a transaction, never a jump: pause the source at a safe
boundary, checkpoint it, capture diff/evidence, generate the handoff package,
start the target, and transfer the single mutating ownership only on
acknowledgement. Any failure or cancellation before acknowledgement rolls back
to a resumable source — the target never inherits a half-moved session.

Steps that touch the outside world (diff capture, pack writing, target
startup) are injected callables, so the machine itself is deterministic and
fully fault-injectable.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any

from garuda.runtime.events import RuntimeEvent, RuntimeEventKind
from garuda.runtime.protocol import (
    AgentRuntimeError,
    LifecycleState,
)

logger = logging.getLogger(__name__)


class HandoffPhase(str, Enum):
    IDLE = "idle"
    PAUSING = "pausing"
    CHECKPOINTING = "checkpointing"
    CAPTURING = "capturing"
    GENERATING = "generating"
    STARTING_TARGET = "starting_target"
    AWAITING_ACK = "awaiting_ack"
    ACKNOWLEDGED = "acknowledged"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    CANCELLED = "cancelled"


_ALLOWED: dict[HandoffPhase, frozenset[HandoffPhase]] = {
    HandoffPhase.IDLE: frozenset({HandoffPhase.PAUSING}),
    HandoffPhase.PAUSING: frozenset({HandoffPhase.CHECKPOINTING, HandoffPhase.CANCELLED, HandoffPhase.FAILED}),
    HandoffPhase.CHECKPOINTING: frozenset({HandoffPhase.CAPTURING, HandoffPhase.CANCELLED, HandoffPhase.FAILED}),
    HandoffPhase.CAPTURING: frozenset({HandoffPhase.GENERATING, HandoffPhase.CANCELLED, HandoffPhase.FAILED}),
    HandoffPhase.GENERATING: frozenset({HandoffPhase.STARTING_TARGET, HandoffPhase.CANCELLED, HandoffPhase.FAILED}),
    HandoffPhase.STARTING_TARGET: frozenset(
        {HandoffPhase.AWAITING_ACK, HandoffPhase.ROLLED_BACK, HandoffPhase.CANCELLED, HandoffPhase.FAILED}
    ),
    HandoffPhase.AWAITING_ACK: frozenset(
        {HandoffPhase.ACKNOWLEDGED, HandoffPhase.ROLLED_BACK, HandoffPhase.CANCELLED, HandoffPhase.FAILED}
    ),
    HandoffPhase.ACKNOWLEDGED: frozenset(),
    HandoffPhase.ROLLED_BACK: frozenset(),
    HandoffPhase.FAILED: frozenset(),
    HandoffPhase.CANCELLED: frozenset(),
}


class HandoffError(AgentRuntimeError):
    """An illegal transaction move or a violated ownership invariant."""


class HandoffDeliveryError(HandoffError):
    """Ownership moved, then the target failed taking over (package delivery).

    Never rolled back: the target may already have mutated the workspace, so
    resuming the source over those changes would be unaudited. The target is
    closed, its outcome recorded, and the session is left for normal recovery.
    """

    def __init__(self, message: str, *, transaction: "HandoffTransaction"):
        super().__init__(message)
        self.transaction = transaction


class HandoffTransaction:
    """One boundary-only runtime switch."""

    def __init__(
        self,
        *,
        session_id: str,
        emit: Callable[[RuntimeEvent], None] | None = None,
        store=None,
    ):
        self._session_id = session_id
        self._phase = HandoffPhase.IDLE
        self._emit_sink = emit
        self._store = store
        self._seq = 0
        self.captured: dict[str, Any] = {}
        self.target_info: Any = None
        #: Fields of the persisted `acknowledged` record, reused by later
        #: target-outcome writes so they never drop the ownership evidence.
        self.ack_record: dict[str, Any] = {}

    @property
    def phase(self) -> HandoffPhase:
        return self._phase

    def _move(self, to: HandoffPhase, **payload: Any) -> None:
        if to not in _ALLOWED[self._phase]:
            raise HandoffError(
                f"invalid handoff transition: {self._phase.value} -> {to.value}"
            )
        self._phase = to
        if self._emit_sink is not None:
            self._seq += 1
            self._emit_sink(
                RuntimeEvent(
                    kind=RuntimeEventKind.LIFECYCLE,
                    session_id=self._session_id,
                    turn=0,
                    seq=self._seq,
                    payload={"handoff_phase": to.value, **payload},
                )
            )

    def _fail(self, reason: str) -> HandoffError:
        self._move(HandoffPhase.FAILED, reason=reason)
        return HandoffError(reason)

    async def begin(
        self,
        source,
        *,
        checkpoint: Callable[[], None],
        capture: Callable[[], dict[str, Any]] | None = None,
        generate: Callable[[], None] | None = None,
    ) -> None:
        """Run the source side: pause, checkpoint, capture, generate."""
        if self._phase is not HandoffPhase.IDLE:
            raise HandoffError(f"transaction already {self._phase.value}")
        if source.state is LifecycleState.RUNNING:
            raise HandoffError("source is mid-turn; switch at a boundary only")
        try:
            self._move(HandoffPhase.PAUSING, source=source.runtime_id)
            await source.pause_at_boundary()
            self._move(HandoffPhase.CHECKPOINTING)
            checkpoint()
            self._move(HandoffPhase.CAPTURING)
            self.captured = dict(capture() if capture else {})
            self._move(HandoffPhase.GENERATING)
            if generate:
                generate()
        except HandoffError:
            raise
        except Exception as exc:
            try:
                await self._resume_source(source)
            except Exception as resume_exc:
                raise self._fail(
                    f"source side failed: {exc}; source resume failed: {resume_exc}"
                ) from exc
            raise self._fail(f"source side failed: {exc}") from exc

    async def start_target(self, source, target) -> Any:
        """Start the target runtime. Failure rolls back to a resumable source."""
        if self._phase is not HandoffPhase.GENERATING:
            raise HandoffError(f"cannot start target from {self._phase.value}")
        self._move(HandoffPhase.STARTING_TARGET, target=target.runtime_id)
        try:
            # The target joins *this* session: its events, segment, and child
            # record are keyed by the Garuda session it takes over.
            self.target_info = await target.start(
                task=f"handoff from {self._session_id}", session_id=self._session_id
            )
        except Exception as exc:
            try:
                await target.close()
            except Exception as close_exc:
                raise self._fail(
                    "target startup failed and target cleanup could not be confirmed; "
                    f"source remains paused: {close_exc}"
                ) from exc
            await self._rollback(source, f"target startup failed: {exc}")
            raise HandoffError(f"target startup failed: {exc}") from exc
        self._move(HandoffPhase.AWAITING_ACK, target=target.runtime_id)
        return self.target_info

    async def acknowledge(self, source, target) -> None:
        """Transfer the single mutating ownership to the target."""
        if self._phase is not HandoffPhase.AWAITING_ACK:
            raise HandoffError(f"cannot acknowledge from {self._phase.value}")
        if source.state is not LifecycleState.PAUSED_AT_BOUNDARY:
            if target.state not in (LifecycleState.CLOSED, LifecycleState.FAILED):
                try:
                    await target.close()
                except Exception as exc:
                    raise self._fail(
                        "source is active and target cleanup could not be confirmed; "
                        f"manual recovery required: {exc}"
                    ) from exc
            raise HandoffError(
                "source is not frozen at the switch boundary; "
                "two active mutating owners cannot exist"
            )
        if target.state not in (LifecycleState.IDLE, LifecycleState.RUNNING):
            raise HandoffError("target is not active; acknowledgement refused")
        try:
            await source.close()
        except Exception as exc:
            try:
                await target.close()
                await self._resume_source(source)
            except Exception as cleanup_exc:
                raise self._fail(
                    "source close failed and rollback could not be confirmed; "
                    f"manual recovery required: {cleanup_exc}"
                ) from exc
            self._move(HandoffPhase.ROLLED_BACK, reason=f"source close failed: {exc}")
            raise HandoffError(f"source close failed: {exc}") from exc
        self._move(HandoffPhase.ACKNOWLEDGED, target=target.runtime_id)

    async def cancel(self, source, target=None, *, reason: str = "") -> None:
        """Cancel the switch. The source returns to a resumable state and a
        started target is closed, so exactly one resumable owner remains.

        Cleanup runs first and always; the `switch` cancellation audit is
        written afterwards (never for a refused cancel of a terminal
        transaction). An audit write failure therefore cannot leave a started
        target alive or the source paused: the transaction moves to FAILED —
        not CANCELLED, since the move is unaudited — and the error surfaces.
        """
        if self._phase is HandoffPhase.IDLE:
            raise HandoffError("nothing to cancel")
        if self._phase in (
            HandoffPhase.ACKNOWLEDGED,
            HandoffPhase.ROLLED_BACK,
            HandoffPhase.FAILED,
            HandoffPhase.CANCELLED,
        ):
            raise HandoffError(f"cannot cancel from terminal {self._phase.value}")
        if target is not None and target.state not in (
            LifecycleState.CLOSED,
            LifecycleState.FAILED,
        ):
            try:
                await target.close()
            except Exception as exc:
                self._record_cancel(reason)
                raise self._fail(
                    "target cleanup could not be confirmed; source remains paused: "
                    f"{exc}"
                ) from exc
        await self._resume_source(source)
        audit_error = self._record_cancel(reason)
        if audit_error is not None:
            raise self._fail(
                f"handoff cancelled but its audit record failed: {audit_error}"
            ) from audit_error
        self._move(HandoffPhase.CANCELLED, reason=reason)

    def _record_cancel(self, reason: str) -> Exception | None:
        """Persist the switch-boundary cancel; return (never raise) a failure."""
        if self._store is None:
            return None
        try:
            from garuda.runtime.recovery import record_cancel

            record_cancel(
                self._store,
                self._session_id,
                boundary="switch",
                reason=reason or "cancelled",
            )
        except Exception as exc:
            logger.warning("Handoff cancellation audit failed", exc_info=True)
            return exc
        return None

    async def _rollback(self, source, reason: str) -> None:
        await self._resume_source(source)
        self._move(HandoffPhase.ROLLED_BACK, reason=reason)

    async def _resume_source(self, source) -> None:
        if source.state is LifecycleState.PAUSED_AT_BOUNDARY:
            resume = getattr(source, "resume_from_pause", None)
            if resume is not None:
                await resume()


async def execute_handoff(
    *,
    session_id: str,
    source,
    target_factory: Callable[[], Any],
    store=None,
    checkpoint: Callable[[], None] | None = None,
    capture: Callable[[], dict[str, Any]] | None = None,
    generate: Callable[[], None] | None = None,
    deliver: Callable[[Any], Any] | None = None,
    emit: Callable[[RuntimeEvent], None] | None = None,
    workspace: str | Path | None = None,
) -> tuple[HandoffTransaction, Any]:
    """Run the full pause → checkpoint → capture → start → ack → deliver transaction.

    The production entry point `HandoffTransaction` unit tests never reached:
    every `begin`/`start_target`/`acknowledge` here runs against real
    `AgentRuntime` instances, with the session store recording the outcome so
    exactly one authoritative owner survives either branch.

    - Acknowledgement is one locked meta write: handoff `acknowledged` plus the
      target appended as the active runtime segment (runtime id, native
      session id, authority snapshot). A target with `bind_session` then
      records its child process for recovery. Only after that is the source
      closed.
    - When supplied, ``deliver`` runs against the target *after*
      acknowledgement — the package is the new owner's first prompt, never a
      mutating turn while the source still owns the session. A delivery
      failure is a target failure: the target is closed, `target_state:
      failed` is recorded, and `HandoffDeliveryError` propagates. The source
      is not resumed over changes the target may have made; recovery treats
      the session as externally owned.
    - Success returns `(tx, target)` with `tx.phase == ACKNOWLEDGED`,
      `source` CLOSED and `target` active; the store records `acknowledged`
      (and `target_state: delivered` when a package was delivered).
    - Target-startup failure rolls back inside `start_target` (source resumed
      to IDLE and still promptable) and the store records `failed`; the
      `HandoffError` propagates so callers cannot mistake it for a move.
    - A `store.record_handoff` failure fails closed: the transaction moves to
      FAILED rather than transferring ownership without an audit trail. A
      failure between the ownership write and closing the source re-appends
      the source's segment, so the recorded owner is the one left running.
    - With `workspace` (and a store holding the session's recorded baseline),
      the capture carries the authoritative delta — changed vs preexisting
      files from the exact start-of-session baseline, or only an explicit
      `workspace_attribution` reason when the baseline is unattributable —
      and the acknowledge record persists the baseline commit for the target
      session. The CLI handoff (`garuda runtime handoff --confirm`) passes
      its workspace; SDK and dashboard handoffs do not exist yet.
    """
    tx = HandoffTransaction(session_id=session_id, emit=emit, store=store)
    if workspace is not None:
        if store is None:
            raise HandoffError(
                "handoff with a workspace requires a session store holding its baseline"
            )
        try:
            from garuda.workspace import evidence

            # Preflight before pausing anything: a handoff cannot claim a
            # workspace delta it cannot derive from the recorded
            # start-of-session baseline, so refuse while the source is live.
            evidence.load_session_delta(store, session_id, workspace)
        except Exception as exc:
            raise HandoffError(
                f"handoff refused: authoritative workspace delta is unavailable: {exc}"
            ) from exc
    if store is not None:
        try:
            store.record_handoff(session_id, state="prepared", attempts=1)
        except Exception as exc:
            logger.warning("Handoff prepare audit failed", exc_info=True)
            raise HandoffError(f"handoff prepare audit failed: {exc}") from exc

    def _capture_with_delta() -> dict[str, Any]:
        data = dict(capture() if capture else {})
        if workspace is not None:
            from garuda.workspace import evidence

            # Recomputed after the pause so the package reflects the paused
            # tree, not the preflight snapshot. A failure here raises inside
            # `begin`, which resumes the source instead of transferring.
            delta = evidence.load_session_delta(store, session_id, workspace)
            data.setdefault("workspace_attribution", delta.attribution)
            if delta.attributable:
                data.setdefault("baseline_commit", delta.baseline_commit)
                data.setdefault("changed", list(delta.changed))
                data.setdefault("preexisting", list(delta.preexisting))
        return data

    try:
        await tx.begin(
            source,
            checkpoint=checkpoint or (lambda: None),
            capture=_capture_with_delta,
            generate=generate,
        )
    except HandoffError:
        # The source side failed (and was resumed, or the error says it could
        # not be). Record it so the prepared audit is not left dangling.
        if store is not None:
            try:
                store.record_handoff(
                    session_id, state="failed", attempts=1, reason="source_side"
                )
            except Exception:
                logger.warning("Handoff failure audit failed", exc_info=True)
        raise
    try:
        target = target_factory()
    except Exception as exc:
        cancel_error: HandoffError | None = None
        try:
            await tx.cancel(source, reason="target construction failed")
        except HandoffError as cancel_exc:
            cancel_error = cancel_exc
        if store is not None:
            try:
                store.record_handoff(
                    session_id, state="failed", attempts=1, reason="target_factory"
                )
            except Exception:
                logger.warning("Handoff failure audit failed", exc_info=True)
        detail = f"; {cancel_error}" if cancel_error is not None else ""
        raise HandoffError(f"target construction failed: {exc}{detail}") from exc
    target_runtime = getattr(target, "runtime_id", "")
    if store is not None:
        # Name the target on the prepared record before it starts, and let a
        # target that supports it record its child at launch. Without that
        # record a crash before the acknowledgement leaves an ACP child that
        # no session record names, so recovery could never reap it.
        try:
            store.record_handoff(
                session_id, state="prepared", attempts=1, target_runtime=target_runtime
            )
            record_launch = getattr(target, "record_launch_with", None)
            if callable(record_launch):
                from garuda.runtime.recovery import PreparedChildRecorder

                record_launch(PreparedChildRecorder(store, session_id, target_runtime))
        except Exception as exc:
            logger.warning("Handoff target audit failed", exc_info=True)
            cancel_error = None
            try:
                await tx.cancel(source, reason="target audit failed")
            except HandoffError as cancel_exc:
                cancel_error = cancel_exc
            try:
                store.record_handoff(
                    session_id,
                    state="failed",
                    attempts=1,
                    reason="target_audit",
                    target_runtime=target_runtime,
                )
            except Exception:
                logger.warning("Handoff failure audit failed", exc_info=True)
            detail = f"; {cancel_error}" if cancel_error is not None else ""
            raise HandoffError(f"handoff target audit failed: {exc}{detail}") from exc
    try:
        await tx.start_target(source, target)
    except HandoffError:
        if store is not None:
            try:
                # The target id stays on the record: a prepared child whose
                # retirement was interrupted must still bind for recovery.
                store.record_handoff(
                    session_id,
                    state="failed",
                    attempts=1,
                    reason="target_startup",
                    target_runtime=target_runtime,
                )
            except Exception:
                logger.warning("Handoff failure audit failed", exc_info=True)
        raise
    # Persist the ownership decision before closing the source. The handoff
    # state and the target's active segment land in one locked write, so no
    # reader sees one without the other. If it fails, the target is closed and
    # the source resumes; ownership never moves without a durable record. A
    # crash after this write still has one potential mutator because the
    # source is frozen at its boundary.
    prior_active = None
    if store is not None:
        extra: dict[str, Any] = {
            "target_runtime": target_runtime,
        }
        if "baseline_commit" in tx.captured:
            extra["baseline_commit"] = tx.captured["baseline_commit"]
        try:
            prior_active = store.load_unified(session_id).active
            store.record_handoff(
                session_id,
                state="acknowledged",
                attempts=1,
                active_segment=_target_segment(target, tx.target_info),
                **extra,
            )
        except Exception as exc:
            logger.warning("Handoff acknowledge audit failed", exc_info=True)
            try:
                await tx.cancel(source, target, reason="acknowledgement audit failed")
            except HandoffError as cancel_exc:
                raise HandoffError(
                    f"handoff acknowledge audit failed: {exc}; {cancel_exc}"
                ) from exc
            raise HandoffError(f"handoff acknowledge audit failed: {exc}") from exc
        tx.ack_record = dict(extra)
        bind = getattr(target, "bind_session", None)
        if callable(bind):
            try:
                bind(store)
            except Exception as exc:
                # The target never ran a turn, so returning to the source is
                # safe; re-append its segment so the record names it again.
                cancel_error: HandoffError | None = None
                try:
                    await tx.cancel(source, target, reason="target session binding failed")
                except HandoffError as cancel_exc:
                    cancel_error = cancel_exc
                _record_return_to_source(store, session_id, prior_active, "target_binding")
                detail = f"; {cancel_error}" if cancel_error is not None else ""
                raise HandoffError(
                    f"target could not be bound to the session: {exc}{detail}"
                ) from exc
    try:
        await tx.acknowledge(source, target)
    except HandoffError:
        if store is not None:
            _record_return_to_source(store, session_id, prior_active, "acknowledgement")
        raise
    if deliver is not None:
        # Ownership has moved: the package is the new owner's first prompt.
        try:
            result = deliver(target)
            if hasattr(result, "__await__"):
                await result
        except (Exception, asyncio.CancelledError) as exc:
            await _close_quietly(target)
            if store is not None:
                try:
                    record_target_outcome(
                        store,
                        session_id,
                        tx,
                        "failed",
                        reason=f"target_delivery: {type(exc).__name__}",
                    )
                except Exception:
                    logger.warning("Handoff delivery failure audit failed", exc_info=True)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise HandoffDeliveryError(
                f"handoff acknowledged but the target failed taking over: {exc}",
                transaction=tx,
            ) from exc
        if store is not None:
            record_target_outcome(store, session_id, tx, "delivered")
    return tx, target


def record_target_outcome(
    store, session_id: str, tx: HandoffTransaction, state: str, *,
    session_updates: dict | None = None, **details,
) -> None:
    """Record what became of an acknowledged target (delivered/closed/failed).

    Rewrites the `acknowledged` record with its original ownership evidence
    plus `target_state`, so recovery can report how the owner ended.
    ``session_updates`` (top-level meta, e.g. the settled status) land in the
    same write.
    """
    if tx.phase is not HandoffPhase.ACKNOWLEDGED:
        raise HandoffError(f"no acknowledged target to record (phase={tx.phase.value})")
    store.record_handoff(
        session_id,
        state="acknowledged",
        attempts=1,
        session_updates=session_updates,
        **tx.ack_record,
        target_state=state,
        **details,
    )


def _target_segment(target, info):
    from garuda.runtime.session import RuntimeSegment

    authority = getattr(target, "authority", None)
    if authority is not None and hasattr(authority, "to_snapshot"):
        capabilities = frozenset(authority.to_snapshot())
    else:
        names = getattr(getattr(info, "capabilities", None), "names", None)
        capabilities = frozenset(names or ())
    kind = getattr(getattr(target, "kind", None), "value", None) or "unknown"
    native = getattr(target, "native_session_id", None) or getattr(
        info, "native_session_id", None
    )
    # An ACP target's ``version`` is the protocol int; its segment records the
    # adapter's own version instead (#654).
    if hasattr(target, "adapter_version"):
        version = getattr(target, "adapter_version", None) or "unknown"
    else:
        version = str(getattr(target, "version", "") or "unknown")
    return RuntimeSegment(
        runtime_id=target.runtime_id,
        kind=str(kind),
        native_session_id=native,
        version=version,
        capabilities=capabilities,
    )


def _record_return_to_source(store, session_id: str, prior_active, reason: str) -> None:
    """Mark the attempt failed; re-append the source segment if it had moved.

    If this write fails too, the persisted owner may still name a target that
    never took over. That double fault is surfaced as a `HandoffError` naming
    the manual fix (`garuda runtime reclaim`), never just logged.
    """
    try:
        moved = prior_active is not None and store.load_unified(
            session_id
        ).active.runtime_id != prior_active.runtime_id
        store.record_handoff(
            session_id,
            state="failed",
            attempts=1,
            reason=reason,
            active_segment=prior_active if moved else None,
        )
    except Exception as exc:
        logger.warning("Handoff rollback audit failed", exc_info=True)
        raise HandoffError(
            f"handoff {reason} failed and ownership could not be returned to the "
            f"source ({exc}); the session record may name a target that never took "
            f"over — once it is stopped, run `garuda runtime reclaim --session {session_id}`"
        ) from exc


async def _close_quietly(target) -> None:
    try:
        await target.close()
    except Exception:
        logger.warning("Handoff target close failed", exc_info=True)
