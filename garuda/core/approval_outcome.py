"""How an approval request ended, shared by every channel that carries one.

The ACP session broker records these outcomes; the role-control socket carries a
non-answer across a process boundary. Kept here, outside ``garuda.acp``, so the
generic runtime layer can use them without depending on a vendor protocol.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum


class ApprovalOutcome(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    TIMEOUT = "timeout"
    DISCONNECTED = "disconnected"
    CANCELLED = "cancelled"


class Unanswered:
    """A responder's non-answer: it timed out or its person went away.

    Falsy wherever it is tested, so a caller that does not know this type
    still denies; the broker records the real terminal outcome instead of
    collapsing it into a deny. (An :class:`ApprovalOutcome` would be truthy,
    being a non-empty string, and would fail open.)
    """

    __slots__ = ("outcome", "reason")

    def __init__(self, outcome: ApprovalOutcome, reason: str | None = None):
        if outcome not in (ApprovalOutcome.TIMEOUT, ApprovalOutcome.DISCONNECTED):
            raise ValueError(f"not a non-answer outcome: {outcome!r}")
        self.outcome = outcome
        self.reason = reason

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f"Unanswered({self.outcome.value!r})"


@dataclass(frozen=True)
class ApprovalRequester:
    """Child provenance, never an authority grant."""

    session_id: str
    agent: str
    depth: int
    kind: str
    parent_session_id: str | None

    def to_dict(self) -> dict:
        return {"session_id": self.session_id[:256], "agent": self.agent[:256],
                "depth": self.depth, "kind": self.kind[:256],
                "parent_session_id": (self.parent_session_id[:256]
                                      if self.parent_session_id is not None else None)}


_requester: ContextVar[tuple[ApprovalRequester, object] | None] = ContextVar(
    "approval_requester", default=None)


@contextmanager
def approval_requester(identity: ApprovalRequester, engine: object) -> Iterator[None]:
    """Attribute asks within a child run; nested children restore their parent."""
    token = _requester.set((identity, engine))
    try:
        yield
    finally:
        _requester.reset(token)


def current_approval_requester() -> tuple[ApprovalRequester, object] | None:
    return _requester.get()


def approval_summary(meta: dict, *, pending: int = 0, unanswered: int = 0) -> dict | None:
    """How a session's recorded approval requests ended (#691).

    ``None`` only when approvals were not recorded: a session with no request
    and no ACP handshake record (a native run, or one from before #691). An ACP
    run's approval requests are tracked from its handshake on, so one that
    raised none reads ``{"requested": 0, ...}`` (#755).

    ``denied`` counts every request that was not allowed (denied, timed out,
    disconnected or cancelled): a run whose every tool call was blocked can end
    its turn ``completed``, and a study must tell that apart from work done.

    ``pending`` and ``unanswered`` are asks a caller found with no recorded
    outcome. Both count as requested: a pending one (still answerable) is
    neither allowed nor denied and is reported as ``pending``; an unanswered one
    (its run ended, or its owner is proved gone, first) was never allowed, so it
    counts as denied, under the ``unanswered`` outcome.
    """
    outcomes: dict[str, int] = {}
    for key, record in (meta or {}).items():
        if key.startswith("approval:") and isinstance(record, dict):
            outcome = record.get("outcome")
            outcome = outcome if isinstance(outcome, str) and outcome else "unknown"
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
    if unanswered > 0:
        outcomes["unanswered"] = outcomes.get("unanswered", 0) + unanswered
    pending = max(0, pending)
    if not outcomes and not pending and not isinstance((meta or {}).get("acp_session"), dict):
        return None
    requested = sum(outcomes.values()) + pending
    allowed = outcomes.get(ApprovalOutcome.ALLOW.value, 0)
    summary = {"requested": requested, "allowed": allowed,
               "denied": requested - allowed - pending,
               "all_denied": requested > 0 and allowed == 0 and not pending,
               "by_outcome": dict(sorted(outcomes.items()))}
    if pending:
        summary["pending"] = pending
    # Allowed by a flow role's `approvals.allow` without a person (#861); only when any were.
    allow_listed = sum(1 for key, record in (meta or {}).items()
                       if key.startswith("approval:") and isinstance(record, dict)
                       and record.get("decided_by") == "allow_list"
                       and record.get("outcome") == ApprovalOutcome.ALLOW.value)
    if allow_listed:
        summary["allow_listed"] = allow_listed
    return summary


def approval_summary_line(summary: dict | None) -> str | None:
    """One human line for :func:`approval_summary`; ``None`` when nothing was denied."""
    if not summary or not summary["denied"]:
        return None
    line = (f"{summary['denied']} of {summary['requested']} tool approval requests were "
            "not allowed")
    return line + (" (every one was blocked)" if summary["all_denied"] else "")
