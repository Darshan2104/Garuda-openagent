"""Permission broker and approval lifecycle (P0.17, issue #27).

The one decision path for native and ACP approvals. A `PermissionEngine`
still draws the ceiling (allow/deny/ask per tool, path, and command); the
broker owns what happens at ASK and at every ACP request: park the approval
where UI, CLI, and SDK all read it, await an answer, and fail closed on
timeout or requester disconnect. Parked outcomes — allow, deny, timeout,
disconnect — are persisted, so an audit can replay each one. Policy and
unbound-answer observations use a separate bounded, best-effort trail.

Strict ceilings never silently downgrade: `describe_gaps` reports the
capabilities a strict policy needs but the adapter lacks; negotiation itself
refuses such a policy when the runtime starts.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from garuda.acp.authority import (
    AgentCapabilities,
    AuthorityPolicy,
    NegotiationError,
    negotiate,
)
from garuda.acp.protocol import AcpError
from garuda.core.approval_outcome import (
    ApprovalOutcome,
    Unanswered,
    current_approval_requester,
)
from garuda.core.permissions import PermissionDecision, PermissionEngine

logger = logging.getLogger(__name__)


class ApprovalAuditError(AcpError):
    """An allow/deny outcome could not be persisted. Fail-closed, always."""


@dataclass
class ApprovalRequest:
    approval_id: str
    action: str
    family: str
    runtime_id: str
    session_id: str
    requested_at: float = field(default_factory=time.time)
    # Provenance bound at park time: what the answer must still match.
    digest: str = ""
    ceiling: str | None = None
    ceiling_source: str | None = None
    expires_at: float | None = None
    requester: dict | None = None
    requester_ceiling: str | None = None
    # Presentation snapshot only; the parked request keeps this unset.
    queue_length: int | None = None


@dataclass
class ApprovalRecord:
    approval_id: str
    outcome: ApprovalOutcome
    action: str
    family: str
    runtime_id: str
    decided_at: float = field(default_factory=time.time)
    via: str | None = None
    reason: str | None = None
    request: ApprovalRequest | None = None
    answered_approval_id: str | None = None
    policy_source: str | None = None
    policy_mode: str | None = None
    ceiling: str | None = None
    ceiling_source: str | None = None
    presented_at: float | None = None
    tool_kind: str | None = None
    #: Who decided without a person: ``"allow_list"`` (#861), with its pattern, or
    #: ``"delegate_policy"`` (a delegate worker's approved tool kinds), with none.
    decided_by: str | None = None
    pattern: str | None = None
    command: str | None = None

    def to_dict(self) -> dict[str, Any]:
        record = {
            "approval_id": self.approval_id,
            "outcome": self.outcome.value,
            "action": self.action,
            "family": self.family,
            "runtime_id": self.runtime_id,
            "decided_at": self.decided_at,
        }
        if self.via is not None:
            record["via"] = self.via
            record["reason"] = self.reason
        if self.tool_kind is not None:
            record["tool_kind"] = self.tool_kind
        if self.decided_by is not None:
            record.update(decided_by=self.decided_by, pattern=self.pattern, command=self.command)
        if self.request is not None:
            record.update(request_digest=self.request.digest,
                          ceiling=self.request.ceiling,
                          ceiling_source=self.request.ceiling_source,
                          requested_at=self.request.requested_at,
                          expires_at=self.request.expires_at)
            if self.request.requester is not None:
                record["requester"] = self.request.requester
            if self.request.requester_ceiling is not None:
                record["requester_ceiling"] = self.request.requester_ceiling
        if self.presented_at is not None:
            record["presented_at"] = self.presented_at
        if self.answered_approval_id is not None:
            record["answered_approval_id"] = self.answered_approval_id
        if self.via == "policy":
            record.update(policy_source=self.policy_source, policy_mode=self.policy_mode,
                          ceiling=self.ceiling, ceiling_source=self.ceiling_source)
        return record


class Decision:
    """A handler's answer: truthy when allowed. An ACP adapter calls
    :meth:`acknowledge` once the runtime has it (B.8 delivery record).

    ``tool_kind`` and ``reason`` are what an adapter reports for a decision made
    without a person; they default to the allow-list's (#861). ``final`` marks a
    recorded denial the adapter answers at once instead of asking the usual
    handler (a delegate worker's refused fetch); it defaults to ``False``."""

    __slots__ = ("allowed", "approval_id", "_ack", "tool_kind", "reason", "final")

    def __init__(self, allowed: bool, approval_id: str, ack: Callable[[], None] | None = None,
                 *, tool_kind: str = "execute", reason: str = "allow-list",
                 final: bool = False):
        self.allowed = bool(allowed)
        self.approval_id = approval_id
        self._ack = ack
        self.tool_kind = tool_kind
        self.reason = reason
        self.final = bool(final)

    def __bool__(self) -> bool:
        return self.allowed

    def acknowledge(self) -> None:
        ack, self._ack = self._ack, None
        if ack is not None:
            ack()


class ApprovalBroker:
    """One broker per session. Park, answer, timeout, persist — same path always.

    With a :class:`~garuda.acp.approval_channel.FileApprovalChannel` a parked
    approval is also published to files, and a valid file answer resolves it
    exactly like a terminal or dashboard answer (B.8).

    Confined to one event loop at a time; concurrent use from different loops
    or threads is unsupported. Sequential reuse across asyncio.run calls is OK.
    """

    def __init__(
        self,
        engine: PermissionEngine,
        *,
        store=None,
        timeout_sec: float = 300.0,
        alive: Callable[[], bool] | None = None,
        answerer: Callable[[ApprovalRequest], Any] | None = None,
        channel=None,
        ceiling_source: str | None = None,
        session_id: str = "",
    ):
        self._engine = engine
        self.session_id = session_id
        # Where the effective ceiling came from (e.g. "--max-permission", "profile",
        # "acp:not-screened"); recorded with every approval, never used to decide.
        self._ceiling_source = ceiling_source
        self._store = store
        self._timeout_sec = timeout_sec
        self._alive = alive or (lambda: True)
        self._answerer = answerer
        self._channel = channel
        self._parked: dict[str, ApprovalRequest] = {}
        self._answers: dict[str, asyncio.Future[bool]] = {}
        self._disconnected: set[str] = set()
        self._via: dict[str, tuple[str, str | None]] = {}
        self._terminal: dict[str, Unanswered] = {}
        self._cancelled_reason: str | None = None
        self._seq = 0
        self._requester_engines: dict[str, object] = {}
        self._answerer_tasks: dict[str, asyncio.Task] = {}
        self._presented_at: dict[str, float] = {}
        self._presenting: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    @property
    def answerer(self):
        return self._answerer

    def set_answerer(
        self, answerer: Callable[[ApprovalRequest], Any] | None
    ) -> None:
        """Attach the responder that auto-answers parked approvals.

        With an answerer (CLI prompt, headless deny-all, tests), parked
        approvals resolve through it. Without one, approvals stay parked for
        an external party polling `pending()` and calling `answer()` — the
        browser-UI shape — until timeout or disconnect denies them.
        """
        self._answerer = answerer

    def pending(self) -> list[ApprovalRequest]:
        """Parked approvals, oldest first — the single surface UI cards read."""
        return sorted(self._parked.values(), key=lambda r: r.requested_at)

    def cancel_session(self, reason: str = "cancelled") -> None:
        """Disconnect pending asks and deny future asks for this session."""
        self._cancelled_reason = reason or "cancelled"
        for request in list(self._parked.values()):
            self.disconnected(request.approval_id)

    def answer(self, approval_id: str, allow: bool, *, via: str = "answerer",
               reason: str | None = None, digest: str | None = None) -> None:
        """Resolve a parked approval. Unknown ids fail closed, never silently.

        The first answer wins, whatever its channel; later ones find nothing
        parked and raise ``KeyError``. A caller that names the request
        ``digest`` it showed must match the parked request, or nothing is
        resolved (``ValueError``): a stale or foreign answer settles nothing.
        """
        request = self._parked.get(approval_id)
        if request is None:
            raise KeyError(f"no pending approval {approval_id!r}")
        if digest is not None and digest != request.digest:
            raise ValueError(f"answer does not match pending approval {approval_id!r}")
        self._parked.pop(approval_id, None)
        self._disconnected.discard(approval_id)
        self._via[approval_id] = (via, reason)
        future = self._answers.pop(approval_id, None)
        if future is not None and not future.done():
            future.set_result(bool(allow))

    async def answer_bound(self, approval_id: str, allow: bool, *, session_id: str,
                           runtime_id: str = "native", digest: str | None = None,
                           via: str = "permission_response") -> None:
        """Bind an interface answer to this session's live request, or audit refusal.

        An id-only transport uses the broker's immutable, session-scoped request
        digest. Rejections get a fresh id so a replay cannot overwrite its outcome.
        """
        request = self._parked.get(approval_id) if isinstance(approval_id, str) else None
        if (request is None or request.session_id != session_id
                or request.runtime_id != runtime_id or not request.digest
                or (digest is not None and digest != request.digest)):
            reason = "Answer cannot be bound to a pending request in this session"
            answered_id = approval_id[:256] if isinstance(approval_id, str) else "invalid id"
            await self._observe(session_id, ApprovalRecord(
                self._next_id(), ApprovalOutcome.DENY, "unbound approval answer", "approval",
                runtime_id, via=via, reason=reason, answered_approval_id=answered_id))
            raise ValueError(reason)
        self.answer(approval_id, allow, via=via, digest=request.digest)

    async def record_policy(self, tool_name: str, decision: PermissionDecision, reason: str | None,
                            *, source: str | None, mode: str | None, engine) -> tuple[bool, str | None]:
        """One bounded record per non-ASK decision, without argument disclosure."""
        from garuda.acp.approval_channel import ceiling_fingerprint

        allowed = decision is PermissionDecision.ALLOW
        await self._observe(self.session_id, ApprovalRecord(
            self._next_id(), ApprovalOutcome.ALLOW if allowed else ApprovalOutcome.DENY,
            tool_name[:256], "tool", "native", via="policy", reason=None,
            policy_source=source[:128] if source is not None else None,
            policy_mode=mode[:32] if mode is not None else None,
            ceiling=ceiling_fingerprint(engine),
            ceiling_source=self._ceiling_source[:128] if self._ceiling_source is not None else None,
        ))
        return allowed, reason

    async def _observe(self, session_id: str, record: ApprovalRecord) -> None:
        if self._store is None or not session_id:
            return
        from garuda.acp.decision_audit import append_decision

        try:
            await asyncio.to_thread(append_decision,
                                    self._store.session_dir(session_id) / "decision-audit", record.to_dict())
        except Exception:
            logger.warning("Decision observation could not be persisted", exc_info=True)

    def handler(
        self, *, session_id: str = "", runtime_id: str = "native"
    ) -> Callable[[str], Any]:
        """An engine `approval_handler`: native ASK flows through the broker.

        Parks the action and awaits an answer — it never re-enters the
        ceiling (a synthetic re-evaluation would allow by default and turn
        every ASK into an auto-allow). Session-bound so the outcome is
        audited; without a session the audit is skipped like elsewhere.
        """

        deferred = runtime_id != "native"

        async def _handle(action: str) -> Decision:
            approval_id = self._next_id()
            allowed, _ = await self._park_and_wait(
                "approval", action, runtime_id, session_id, approval_id,
                deliver="deferred" if deferred else "now",
            )
            ack = None
            if deferred and self._channel is not None and allowed:
                def ack(approval_id=approval_id):
                    self._channel.acknowledge(approval_id)
            return Decision(allowed, approval_id, ack)

        return _handle

    def _next_id(self) -> str:
        # The random suffix keeps ids unique across brokers in one session
        # (resume, handoff, a new chat): records are keyed by id and merged.
        self._seq += 1
        return f"apr-{self._seq}-{int(time.time() * 1000)}-{secrets.token_hex(4)}"

    async def decide_tool(
        self,
        tool_name: str,
        arguments: dict,
        *,
        family: str,
        runtime_id: str,
        session_id: str = "",
        approval_id: str | None = None,
    ) -> tuple[bool, str | None]:
        """Apply the ceiling to one call. Returns (allowed, reason)."""
        allowed, reason = await self._engine.evaluate_tool_call(tool_name, dict(arguments))
        if allowed:
            err = self._audit(session_id, approval_id or tool_name, ApprovalOutcome.ALLOW,
                              f"{tool_name}({arguments})", family, runtime_id)
            if err is not None:
                return False, err
            return True, None
        if reason is not None and "Approval required" in reason:
            return await self._park_and_wait(
                family, f"{tool_name}({arguments})", runtime_id, session_id, approval_id
            )
        err = self._audit(session_id, approval_id or tool_name, ApprovalOutcome.DENY,
                          f"{tool_name}({arguments})", family, runtime_id)
        if err is not None:
            return False, f"{reason}; {err}"
        return False, reason

    async def decide_acp(
        self,
        family: str,
        action: str,
        *,
        runtime_id: str,
        session_id: str = "",
        approval_id: str | None = None,
    ) -> tuple[bool, str | None]:
        """Apply the ceiling to one ACP-side request (edit path, command, ...)."""
        decision = self._screen_family(family, action)
        if decision is PermissionDecision.ALLOW:
            err = self._audit(session_id, approval_id or action, ApprovalOutcome.ALLOW,
                              action, family, runtime_id)
            if err is not None:
                return False, err
            return True, None
        if decision is PermissionDecision.DENY:
            err = self._audit(session_id, approval_id or action, ApprovalOutcome.DENY,
                              action, family, runtime_id)
            if err is not None:
                return False, f"Ceiling denies {family}: {action}; {err}"
            return False, f"Ceiling denies {family}: {action}"
        return await self._park_and_wait(family, action, runtime_id, session_id, approval_id)

    def decide_confined_acp(
        self, action: str, tool_kind: str, allow_once: bool, *, session_id: str, runtime_id: str,
    ) -> tuple[bool, str]:
        """Audit a local policy answer for an ACP launch with proved read-only confinement."""
        allowed = False
        if tool_kind in {"execute", "read", "search", "fetch"}:
            allowed = allow_once
            reason = "confined-inspection" if allowed else "confined-allow-once-unavailable"
        elif tool_kind in {"edit", "delete", "move"}:
            reason = "confined-write-denied"
        else:
            reason = "confined-kind-denied"
        if self._store is None or not session_id:
            return False, "approval-audit-unavailable"
        error = self._audit(
            session_id, self._next_id(), ApprovalOutcome.ALLOW if allowed else ApprovalOutcome.DENY,
            action, "approval", runtime_id, via="confined-readonly", reason=reason, tool_kind=tool_kind,
        )
        return (False, "approval-audit-failed") if error is not None else (allowed, reason)

    def allow_list(self, patterns, workspace, *, session_id: str, runtime_id: str):
        """``decide(action, tool_call)`` for a flow role's ``approvals.allow`` (#861).

        Returns a :class:`Decision` (allowed, already recorded as an ``approval:*``
        record with ``decided_by: allow_list`` and the pattern) when the request
        matches (:func:`garuda.acp.allow_list.match`), else ``None``: the ask then
        takes the usual path. Nothing is allowed that cannot be recorded, nor
        after the session's asks were cancelled.
        """
        from garuda.acp.allow_list import match
        from garuda.context.redact import redact_text

        patterns = tuple(patterns)

        def decide(action: str, tool_call: dict) -> Decision | None:
            found = match(tool_call, patterns, workspace)
            if (found is None or self._cancelled_reason is not None
                    or self._store is None or not session_id):
                return None
            approval_id = self._next_id()
            error = self._audit(
                session_id, approval_id, ApprovalOutcome.ALLOW, action, "approval", runtime_id,
                via="allow_list", reason=f"matched allow-list pattern {found.pattern!r}",
                tool_kind="execute", decided_by="allow_list", pattern=found.pattern,
                command=redact_text(found.command)[0])
            return None if error is not None else Decision(True, approval_id)

        return decide

    def allow_kinds(self, kinds, *, session_id: str, runtime_id: str, check=None):
        """``decide(action, tool_call)`` approving ACP asks of the given tool ``kinds``.

        A delegate worker's policy (:mod:`garuda.flows.delegate`): an ask whose
        normalized tool kind is in ``kinds`` is allowed and recorded as an
        ``approval:*`` record with ``via: kind_policy``, ``decided_by:
        delegate_policy`` and its real ``tool_kind``; anything else returns
        ``None`` and takes the usual path (an unattended flow denies it). Nothing
        is allowed that cannot be recorded, nor after the session's asks were
        cancelled. The adapter calls it only when an allow-once option is offered.

        ``check(tool_call) -> (allowed, reason)`` (optional; the delegate worker's
        :func:`garuda.acp.fetch_policy.public_fetch`) narrows an ask of a listed
        kind: a refusal is recorded as a ``deny`` with its reason and returned as a
        final :class:`Decision`, so the adapter denies it at once. Without
        ``check`` every listed kind is allowed, as before.
        """
        from garuda.acp.normalize import normalize_tool_kind

        kinds = frozenset(kinds)

        def decide(action: str, tool_call: dict) -> Decision | None:
            kind = normalize_tool_kind(tool_call.get("kind") if isinstance(tool_call, dict)
                                       else None)
            if (kind not in kinds or self._cancelled_reason is not None
                    or self._store is None or not session_id):
                return None
            approval_id = self._next_id()
            if check is not None:
                try:
                    allowed, why = check(tool_call)
                except Exception:  # noqa: BLE001 - an unreadable ask is refused
                    allowed, why = False, "the request could not be checked"
                if not allowed:
                    error = self._audit(
                        session_id, approval_id, ApprovalOutcome.DENY, action, "approval",
                        runtime_id, via="kind_policy", reason=str(why)[:300], tool_kind=kind,
                        decided_by="delegate_policy")
                    return None if error is not None else Decision(
                        False, approval_id, tool_kind=kind, reason="kind-policy-denied",
                        final=True)
            error = self._audit(
                session_id, approval_id, ApprovalOutcome.ALLOW, action, "approval", runtime_id,
                via="kind_policy", reason=f"tool kind {kind} is allowed by the delegate policy",
                tool_kind=kind, decided_by="delegate_policy")
            return None if error is not None else Decision(True, approval_id, tool_kind=kind,
                                                           reason="kind-policy")

        return decide

    def _screen_family(self, family: str, action: str) -> PermissionDecision:
        if family == "terminal":
            return self._engine.check_command(action)
        if family == "edit":
            return self._engine.check_path(action, "write")
        if family == "approval":
            return PermissionDecision.ASK
        return self._engine.check_tool(family)

    async def _park_and_wait(
        self, family: str, action: str, runtime_id: str, session_id: str, approval_id: str | None,
        *, deliver: str = "now",
    ) -> tuple[bool, str | None]:
        """Park, await the first answer, decide once, audit, reserve delivery.

        ``deliver="deferred"``: the caller acknowledges delivery itself
        (:class:`Decision`), because the runtime is told after this returns.
        """
        approval_id = approval_id or self._next_id()
        if approval_id in self._parked or approval_id in self._answers:
            raise KeyError(f"approval {approval_id!r} is already parked")
        request = self._request(family, action, runtime_id, session_id, approval_id)
        if self._cancelled_reason is not None:
            self._requester_engines.pop(approval_id, None)
            reason = f"Approval cancelled with the turn ({self._cancelled_reason}): {action}"
            err = self._audit(session_id, approval_id, ApprovalOutcome.CANCELLED, action, family,
                              runtime_id, via="cancel", reason=reason, request=request,
                              presented_at=self._presented_at.pop(approval_id, None))
            return False, reason if err is None else f"{reason}; {err}"
        try:
            outcome, via, reason = await self._await_outcome(request)
        except asyncio.CancelledError:
            # The run or the ACP turn was cancelled while the ask waited: record
            # it, so the inbox and the audit do not show a forever-pending ask.
            self._parked.pop(approval_id, None)
            self._answers.pop(approval_id, None)
            self._via.pop(approval_id, None)
            self._terminal.pop(approval_id, None)
            reason = f"Approval cancelled before an answer: {action}"
            if self._channel is not None:
                from garuda.acp.approval_channel import ChannelError

                try:
                    self._channel.decide(approval_id, ApprovalOutcome.CANCELLED.value,
                                         "cancel", reason)
                except ChannelError:
                    logger.warning("Could not record cancelled approval %s", approval_id,
                                   exc_info=True)
            self._audit(session_id, approval_id, ApprovalOutcome.CANCELLED, action, family,
                        runtime_id, via="cancel", reason=reason, request=request,
                        presented_at=self._presented_at.pop(approval_id, None))
            raise
        if self._channel is not None and via != "replay":
            from garuda.acp.approval_channel import ChannelError

            try:
                if not self._channel.decide(approval_id, outcome.value, via, reason):
                    outcome, reason = ApprovalOutcome.DENY, (
                        f"approval {approval_id} was already decided; not decided twice")
            except ChannelError as exc:
                outcome, reason = ApprovalOutcome.DENY, f"approval record failed, denying: {exc}"
        err = self._audit(session_id, approval_id, outcome, action, family, runtime_id,
                          via=via, reason=reason, request=request,
                          presented_at=self._presented_at.pop(approval_id, None))
        if err is not None:
            return False, err if outcome is ApprovalOutcome.ALLOW else f"{reason}; {err}"
        if outcome is not ApprovalOutcome.ALLOW:
            return False, reason
        if self._channel is not None:
            from garuda.acp.approval_channel import ChannelError

            try:
                self._channel.reserve_delivery(approval_id)
                if deliver == "now":
                    self._channel.acknowledge(approval_id)
            except ChannelError as exc:
                return False, f"{exc}"
        return True, None

    def _request(self, family: str, action: str, runtime_id: str, session_id: str,
                 approval_id: str) -> ApprovalRequest:
        """The parked request with the provenance every answer is checked against."""
        from garuda.acp.approval_channel import ceiling_fingerprint, request_digest

        request = ApprovalRequest(
            approval_id=approval_id, action=action, family=family,
            runtime_id=runtime_id, session_id=session_id or runtime_id,
            ceiling=ceiling_fingerprint(self._engine), ceiling_source=self._ceiling_source,
        )
        request.expires_at = round(request.requested_at + self._timeout_sec, 3)
        fields = {
            "approval_id": approval_id, "session_id": request.session_id, "action": action,
            "family": family, "runtime_id": runtime_id, "ceiling": request.ceiling,
            "expires_at": request.expires_at,
        }
        requester = current_approval_requester()
        if requester is not None:
            identity, engine = requester
            request.requester = identity.to_dict()
            request.requester_ceiling = ceiling_fingerprint(engine)
            self._requester_engines[approval_id] = engine
            fields.update(requester=request.requester, requester_ceiling=request.requester_ceiling)
        request.digest = request_digest(fields)
        return request

    async def _await_outcome(
        self, request: ApprovalRequest
    ) -> tuple[ApprovalOutcome, str, str | None]:
        """``(outcome, via, reason)`` for one parked approval; no audit here."""
        approval_id = request.approval_id
        # Only the invocation that parks this id owns its settlement cleanup.
        if approval_id in self._parked or approval_id in self._answers:
            raise KeyError(f"approval {approval_id!r} is already parked")
        try:
            return await self._wait_outcome(request)
        finally:
            task = self._answerer_tasks.pop(approval_id, None)
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()
            self._parked.pop(approval_id, None)
            self._answers.pop(approval_id, None)
            self._disconnected.discard(approval_id)
            self._via.pop(approval_id, None)
            self._terminal.pop(approval_id, None)
            self._requester_engines.pop(approval_id, None)

    async def _wait_outcome(
        self, request: ApprovalRequest
    ) -> tuple[ApprovalOutcome, str, str | None]:
        approval_id, action = request.approval_id, request.action
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        poll = None
        if self._channel is not None:
            poll = self._publish(request)
            if poll is False:
                return (ApprovalOutcome.DENY, "replay",
                        f"approval {approval_id} was already decided; never sent twice")
        self._parked[approval_id] = request
        self._answers[approval_id] = future
        if self._store is not None:
            from garuda.flows.notify import approval_parked

            # A flow step's parked approval tells its person (#1048); never raises.
            approval_parked(self._store, request.session_id or self.session_id, approval_id)
        if self._answerer is not None:
            self._answerer_tasks[approval_id] = asyncio.create_task(
                self._run_answerer(approval_id, request))
        try:
            allowed = await asyncio.wait_for(
                _wait_answer(future, self._alive, poll),
                max(0, (request.expires_at or time.time()) - time.time())
            )
        except TimeoutError:
            self._parked.pop(approval_id, None)
            self._answers.pop(approval_id, None)
            reason = (f"Approval timed out before it was presented: {action}"
                      if self._answerer is not None and approval_id not in self._presented_at
                      else f"Approval timed out: {action}")
            return ApprovalOutcome.TIMEOUT, "timeout", reason
        except _Disconnected:
            self._parked.pop(approval_id, None)
            self._answers.pop(approval_id, None)
            self._disconnected.discard(approval_id)
            return (ApprovalOutcome.DISCONNECTED, "disconnect",
                    f"Approval requester disconnected: {action}")
        self._parked.pop(approval_id, None)
        via, why = self._via.pop(approval_id, ("answerer", None))
        unanswered = self._terminal.pop(approval_id, None)
        if approval_id in self._disconnected:
            self._disconnected.discard(approval_id)
            return (ApprovalOutcome.DISCONNECTED, "disconnect",
                    f"Approval requester disconnected: {action}")
        if unanswered is not None:
            # The responder's own timeout or lost person, kept distinct from a "no".
            return unanswered.outcome, via, (
                unanswered.reason or f"Approval {unanswered.outcome.value}: {action}")
        if allowed:
            # Every channel, not only files: an allow is honoured only while the
            # request it answers is still the one in force.
            from garuda.acp.approval_channel import ceiling_fingerprint

            if request.expires_at is not None and time.time() > request.expires_at:
                return ApprovalOutcome.DENY, via, (
                    f"Rejected {via} answer: it arrived after the request expired")
            if ceiling_fingerprint(self._engine) != request.ceiling:
                return ApprovalOutcome.DENY, via, (
                    f"Rejected {via} answer: the permission ceiling changed while it was pending")
            if request.requester_ceiling is not None:
                engine = self._requester_engines.get(approval_id)
                if engine is None or ceiling_fingerprint(engine) != request.requester_ceiling:
                    return ApprovalOutcome.DENY, via, (
                        f"Rejected {via} answer: the requester's permission ceiling changed "
                        "while it was pending")
            return ApprovalOutcome.ALLOW, via, None
        return ApprovalOutcome.DENY, via, why or f"Denied: {action}"


    def _publish(self, request: ApprovalRequest):
        """Publish to the file channel; returns its poller, ``None`` without one,
        or ``False`` when this approval id was decided before (never resent)."""
        from garuda.acp.approval_channel import ChannelError, ceiling_fingerprint

        channel = self._channel
        if channel._path(request.approval_id, "decision").exists():
            return False
        try:
            published = channel.publish(
                request, ceiling=request.ceiling, expires_at=request.expires_at,
            )
        except (ChannelError, FileExistsError):
            logger.warning("Approval %s has no file channel", request.approval_id, exc_info=True)
            return None
        # One request, one digest: the published one (with its nonce) is what
        # `approvals list` and the inbox show, what answers name, and what is audited.
        request.digest = published.digest

        def poll() -> None:
            result = channel.poll(published, ceiling_now=ceiling_fingerprint(self._engine))
            if result is None:
                return
            allow, reason = result
            try:
                self.answer(request.approval_id, allow, via="file", reason=reason)
            except KeyError:
                pass

        return poll

    async def _run_answerer(self, approval_id: str, request: ApprovalRequest) -> None:
        """Drive one parked approval through the attached answerer.

        Answerer failures deny rather than hang; a timeout/disconnect that
        already resolved the approval wins (the late answer is ignored).
        """
        async with self._presenting_lock():
            future = self._answers.get(approval_id)
            if (approval_id not in self._parked or future is None or future.done()
                    or not self._alive()
                    or (request.expires_at is not None and time.time() >= request.expires_at)):
                return
            self._presented_at[approval_id] = time.time()
            now = time.time()
            waiting = sum(
                not self._answers[key].done()
                and (parked.expires_at is None or now < parked.expires_at)
                for key, parked in self._parked.items()
            )
            presentation = replace(request, queue_length=waiting)
            try:
                answerer = self._answerer
                result = await answerer(presentation) if answerer is not None else False
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Approval answerer failed for %s; denying", approval_id, exc_info=True)
                result = False
            # Disconnect has already settled the future even while the request
            # remains bindable for the native cancellation response contract.
            future = self._answers.get(approval_id)
            if future is None or future.done():
                return
            if isinstance(result, Unanswered) and approval_id in self._parked:
                self._terminal[approval_id] = result
            try:
                self.answer(approval_id, bool(result))
            except KeyError:
                self._terminal.pop(approval_id, None)

    def _presenting_lock(self) -> asyncio.Lock:
        # Broker maps and futures share this single-loop ownership contract.
        # Rebind only for sequential reuse, after the previous loop has settled;
        # this does not support overlapping loops in different threads.
        loop = asyncio.get_running_loop()
        if self._presenting is None or self._lock_loop is not loop:
            self._presenting = asyncio.Lock()
            self._lock_loop = loop
        return self._presenting

    def _audit(
        self, session_id: str, approval_id: str, outcome: ApprovalOutcome,
        action: str, family: str, runtime_id: str, **provenance: Any,
    ) -> str | None:
        """Persist one outcome. Returns None, or the denial reason when the
        audit write failed — the caller must not allow what it cannot record."""
        # Root record keys are a compatibility contract.
        request = provenance.get("request")
        if request is not None and request.requester is None:
            provenance.pop("presented_at", None)
        try:
            self._record(session_id, approval_id, outcome, action, family, runtime_id,
                         **provenance)
            return None
        except ApprovalAuditError as exc:
            logger.warning("Approval audit failed for %s", approval_id, exc_info=True)
            return f"Approval audit failed, denying: {exc}"

    def _record(
        self, session_id: str, approval_id: str, outcome: ApprovalOutcome,
        action: str, family: str, runtime_id: str, **provenance: Any,
    ) -> None:
        """Persist one outcome. Fail-closed: a store failure raises
        `ApprovalAuditError`, and every caller turns that into a denial — an
        allow/deny decision never executes when its audit record is missing."""
        if self._store is None or not session_id:
            return
        record = ApprovalRecord(
            approval_id=approval_id, outcome=outcome, action=action,
            family=family, runtime_id=runtime_id, **provenance,
        )
        try:
            self._store.update_meta(session_id, {f"approval:{approval_id}": record.to_dict()})
        except Exception as exc:
            raise ApprovalAuditError(
                f"could not persist {outcome.value} for {approval_id!r}: {exc}"
            ) from exc

    def disconnected(self, approval_id: str) -> None:
        """Deny a parked approval whose requester is gone. Audited as disconnect."""
        request = self._parked.get(approval_id)
        if request is None:
            raise KeyError(f"no pending approval {approval_id!r}")
        self._disconnected.add(approval_id)
        future = self._answers.get(approval_id)
        if future is not None and not future.done():
            future.set_result(False)


def describe_gaps(
    policy: dict[str, AuthorityPolicy], agent: AgentCapabilities
) -> list[str]:
    """Human-readable strict-policy gaps. Empty means negotiable as specified."""
    try:
        negotiate(policy, agent)
        return []
    except NegotiationError as exc:
        return [str(exc)]


async def _wait_answer(
    future: asyncio.Future[bool], alive: Callable[[], bool], poll: Callable[[], None] | None = None
) -> bool:
    while not future.done():
        if not alive():
            raise _Disconnected()
        if poll is not None:
            poll()
            if future.done():
                break
        await asyncio.sleep(0.02)
    return future.result()


class _Disconnected(Exception):
    pass
