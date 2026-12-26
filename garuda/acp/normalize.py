"""ACP event normalizer (P0.14, issue #23).

Transforms ACP v1 `session/update` payloads — keyed by `sessionUpdate`:
message/thought chunks carrying content blocks, tool calls and their updates
(whose `content` may hold diffs), plans (as a bounded summary) and mode/command updates — into the
`RuntimeEvent` vocabulary, so one reader renders native and external trails.
Permission requests are JSON-RPC *requests* in v1, not updates; the adapter
turns them into `APPROVAL_REQUEST` events. Raw updates are not kept: only the
normalized events, and only their allowlisted evidence is persisted.

Ordering rules, stated once because every consumer depends on them:

- `seq` is assigned in emission order and never repeats within the session.
- A `tool_call` is always emitted before its `tool_call_update`s. Updates for
  a call not yet seen are buffered and flushed on arrival (causal order wins
  over arrival order).
- Message chunks emit in arrival order; each chunk is preserved exactly once.
- The terminal `LIFECYCLE` event is always last. `finish` emits no `MESSAGE`
  with the full text, so a transcript can never show the answer twice.
- `completed` closes the turn: feeding resumes only after `new_turn`.
  `cancelled`/`failed` close the session: anything after is rejected, not
  stored — same rule as every other runtime in this package.
"""

from __future__ import annotations

from typing import Any

from garuda.acp.protocol import AcpProtocolError, rate_limit_fields
from garuda.context.redact import redact_text
from garuda.runtime.events import RuntimeEvent, RuntimeEventKind

#: ACP v1 `StopReason` values, plus the two Garuda-internal closes the adapter
#: uses for transport failure (`failed`) and a caller-closed turn (`completed`).
#: A stop that ends only the turn keeps the session open for the next prompt.
_TERMINAL_REASONS = {
    "end_turn": "completed",
    "max_tokens": "completed",
    "max_turn_requests": "completed",
    "refusal": "completed",
    "cancelled": "cancelled",
    "completed": "completed",
    "failed": "failed",
}

_TOOL_KINDS = frozenset({
    "read", "edit", "delete", "move", "search", "execute", "think", "fetch",
    "switch_mode", "other",
})


def normalize_tool_kind(kind: object) -> str:
    """Use the exact ACP discriminator and collapse unrecognized values."""
    return kind if isinstance(kind, str) and kind in _TOOL_KINDS else "unknown"


def _evidence_scalar(value: Any, statuses: dict, key: str) -> Any:
    if not isinstance(value, str):
        return value if isinstance(value, (int, float, bool, type(None))) else None
    from garuda.core.failure_evidence import identity_evidence

    selected = identity_evidence(value)
    if selected["status"] != "present":
        statuses[key] = selected["status"]
        return None  # Partial identifiers must never masquerade as exact names.
    return selected["value"]


def _tool_detail(update: dict[str, Any]) -> dict[str, Any]:
    """The study-trace fields of a tool call (#691): its command, the paths it
    names and, inside a harness subagent, the parent call. Kept in memory; only
    the ``commands`` trace level persists them, redacted and bounded."""
    detail: dict[str, Any] = {}
    raw = update.get("rawInput")
    command = raw.get("command") if isinstance(raw, dict) else None
    if isinstance(command, list) and all(isinstance(part, str) for part in command):
        command = " ".join(command)
    if isinstance(command, str) and command:
        detail["command"] = command
    locations = update.get("locations")
    if isinstance(locations, list):
        paths = [item["path"] for item in locations
                 if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]]
        if paths:
            detail["locations"] = paths
    meta = update.get("_meta")
    claude = meta.get("claudeCode") if isinstance(meta, dict) else None
    parent = claude.get("parentToolUseId") if isinstance(claude, dict) else None
    if isinstance(parent, str) and parent:
        detail["parent_tool_call_id"] = parent
    return detail


#: Persisted trace levels (``observability.trace_detail``). ``metadata`` is the
#: default and keeps exactly the allowlist below.
TRACE_LEVELS = ("metadata", "commands")
#: Bounds for the ``commands`` level, per field.
_TEXT_BOUND = 300
_ERROR_BOUND = 500
_LOCATIONS_BOUND = 5


def _bounded(value: Any, limit: int) -> dict[str, Any] | None:
    """``{"text", "truncated"?, "redacted"?}``: one line, secrets redacted first."""
    if not isinstance(value, str) or not value.strip():
        return None
    text, findings = redact_text(" ".join(value.split()))
    out: dict[str, Any] = {"text": text[:limit]}
    if len(text) > limit:
        out["truncated"] = True
    if findings:
        out["redacted"] = True
    return out


def _study_detail(event: RuntimeEvent, statuses: dict) -> dict[str, Any]:
    """What the ``commands`` trace level adds to an event's evidence."""
    payload = event.payload
    added: dict[str, Any] = {}
    if event.kind in (RuntimeEventKind.TOOL_CALL, RuntimeEventKind.TOOL_RESULT):
        for key in ("title", "command"):
            if (bounded := _bounded(payload.get(key), _TEXT_BOUND)) is not None:
                added[key] = bounded
        locations = payload.get("locations")
        if isinstance(locations, list):
            kept = [b for item in locations[:_LOCATIONS_BOUND]
                    if (b := _bounded(item, _TEXT_BOUND)) is not None]
            if kept:
                added["locations"] = kept
                if len(locations) > _LOCATIONS_BOUND:
                    added["locations_omitted"] = len(locations) - _LOCATIONS_BOUND
        parent = _evidence_scalar(payload.get("parent_tool_call_id"), statuses,
                                  "parent_tool_call_id")
        if parent is not None:
            added["parent_tool_call_id"] = parent
        # A failed tool result's ``content`` is the tool's output (stdout/stderr,
        # file text), not a separate error message: never kept (#727). Its
        # ``status: failed`` already says it failed.
    elif event.kind is RuntimeEventKind.ERROR:
        if (bounded := _bounded(payload.get("message"), _ERROR_BOUND)) is not None:
            added["message"] = bounded
    return added


def evidence_payload(event: RuntimeEvent, detail: str = "metadata") -> dict[str, Any]:
    """Allowlisted ACP event metadata safe for the durable diagnostic trail.

    Message/thought text, tool content, arguments, diffs and arbitrary protocol
    metadata are intentionally absent.  This is evidence selection, not a raw
    transcript export. ``detail="commands"`` (opt-in, #691) adds tool titles,
    commands, named paths, the parent call inside a harness subagent, and the
    message of an error event — each redacted and bounded. Tool output, even a
    failed call's, is never kept.
    """
    selected = _evidence(event)
    if detail == "commands":
        statuses: dict = {}
        selected.update(_study_detail(event, statuses))
        if statuses:
            selected.setdefault("evidence_status", {}).update(statuses)
    return selected


def _evidence(event: RuntimeEvent) -> dict[str, Any]:
    statuses = {}
    allowed: dict[RuntimeEventKind, tuple[str, ...]] = {
        RuntimeEventKind.OUTBOUND_PROMPT: (
            "digest", "chars", "kind", "status", "agent_segment"
        ),
        RuntimeEventKind.TOOL_CALL: ("tool_call_id", "kind", "status"),
        RuntimeEventKind.TOOL_RESULT: ("tool_call_id", "status"),
        RuntimeEventKind.APPROVAL_REQUEST: ("approval_id", "tool_call_id"),
        # `raw_stop_reason` / `approval_denied`: how the harness ended the turn (#824).
        RuntimeEventKind.LIFECYCLE: ("state", "stop_reason", "reason", "raw_stop_reason",
                                     "approval_denied"),
        # A stable failure code (for example `harness.limit_reached`), never the text.
        RuntimeEventKind.ERROR: ("code",),
    }
    if event.kind is RuntimeEventKind.MESSAGE \
            and event.payload.get("acp_update") == "usage_update":
        usage = event.payload.get("usage")
        if not isinstance(usage, dict):
            return {}
        selected_usage = {
            key: safe for key in (
                "context_used", "context_size", "cost_usd", "model"
            ) if (safe := _evidence_scalar(usage.get(key), statuses, "usage." + key)) is not None
        }
        if limit := rate_limit_fields(usage.get("rate_limit"), validated=True):
            selected_usage["rate_limit"] = limit
        prior_status = event.payload.get("evidence_status")
        if isinstance(prior_status, dict) and isinstance(prior_status.get("usage.model"), str) \
                and prior_status["usage.model"] in {"clipped", "withheld"}:
            statuses["usage.model"] = prior_status["usage.model"]
        return {"acp_update": "usage_update", "usage": selected_usage,
                **({"evidence_status": statuses} if statuses else {})}
    keys = allowed.get(event.kind)
    if keys is None:
        return {}
    if event.kind is RuntimeEventKind.LIFECYCLE and event.payload.get("state") == "approval_settled":
        keys += ("approval_id", "tool_kind", "outcome")
    selected = {
        key: safe
        for key in keys
        if key != "agent_segment"
        and key in event.payload
        and (safe := _evidence_scalar(event.payload[key], statuses, key)) is not None
    }
    # The outbound agent segment is already a bounded identity mapping.  Keep
    # only its public scalar identity fields rather than arbitrary nested data.
    segment = event.payload.get("agent_segment")
    if isinstance(segment, dict):
        selected["agent_segment"] = {
            key: value for key in (
                "id", "name", "digest", "runtime", "kind", "native_session_id",
                "reported_agent", "reported_version",
            ) if (value := _evidence_scalar(segment.get(key), statuses, "agent_segment." + key)) is not None
        }
        tenure = segment.get("runtime_tenure")
        if isinstance(tenure, dict) and type(tenure.get("index")) is int and tenure["index"] >= 0:
            selected["agent_segment"]["runtime_tenure"] = {
                key: value for key in ("index", "runtime_id", "kind", "native_session_id")
                if (value := _evidence_scalar(tenure.get(key), statuses,
                                              "agent_segment.runtime_tenure." + key)) is not None
            }
    counts = event.payload.get("turn_usage")
    if event.kind is RuntimeEventKind.LIFECYCLE and isinstance(counts, dict):
        selected["turn_usage"] = {
            key: counts[key] for key in ("input_tokens", "output_tokens", "cache_read_tokens",
                                         "cache_write_tokens", "total_tokens")
            if type(counts.get(key)) is int and counts[key] >= 0}
    if statuses:
        selected["evidence_status"] = statuses
    return selected


class AcpNormalizer:
    """Stateful per-session normalizer. One instance, one session."""

    def __init__(self, session_id: str):
        if not session_id:
            raise AcpProtocolError("normalizer requires a session_id")
        self._session_id = session_id
        self._turn = 0
        self._seq = 0
        self._terminated = False
        self._turn_open = False
        self._pending_updates: dict[str, list[dict[str, Any]]] = {}
        self._seen_calls: set[str] = set()

    @property
    def turn(self) -> int:
        return self._turn

    def new_turn(self) -> int:
        if self._terminated:
            raise AcpProtocolError("new turn on a terminated session")
        self._turn += 1
        self._turn_open = True
        return self._turn

    def _ensure_open(self) -> None:
        if self._terminated:
            raise AcpProtocolError("update arrived after the terminal event")
        if not self._turn_open:
            raise AcpProtocolError("update arrived with no open turn")

    def _emit(
        self, kind: RuntimeEventKind, payload: dict[str, Any]
    ) -> RuntimeEvent:
        event = RuntimeEvent(
            kind=kind,
            session_id=self._session_id,
            turn=self._turn,
            seq=self._seq,
            payload=payload,
        )
        self._seq += 1
        return event

    def feed(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        """Normalize one v1 `session/update` payload. Unknown kinds are kept
        as informational events, never dropped; a missing discriminator is a
        protocol error."""
        self._ensure_open()
        if not isinstance(update, dict):
            raise AcpProtocolError(f"update must be an object, got {update!r}")
        kind = update.get("sessionUpdate")
        if not isinstance(kind, str) or not kind:
            raise AcpProtocolError("session/update requires a sessionUpdate kind")
        handler = {
            "agent_message_chunk": self._on_message_chunk,
            "agent_thought_chunk": self._on_thought_chunk,
            "tool_call": self._on_tool_call,
            "tool_call_update": self._on_tool_call_update,
            "usage_update": self._on_usage,
            "plan": self._on_plan,
        }.get(kind, self._on_unknown)
        return handler(update)

    def finish(self, stop_reason: str, *, detail: str = "", code: str = "",
               raw_stop_reason: str | None = None,
               approval_denied: bool | None = None,
               turn_usage: dict[str, int] | None = None) -> list[RuntimeEvent]:
        """Close the turn with a terminal event. No duplicate final message.

        `completed` ends the turn (a later `new_turn` reopens feeding);
        `cancelled`/`failed` end the session — anything after is rejected.
        ``raw_stop_reason`` (the harness's own v1 ``stopReason``) and
        ``approval_denied`` (Garuda denied an action this turn) are recorded on
        the terminal event when given (#824); they never change its state. So is
        ``turn_usage``, the turn's token counts (``protocol.turn_usage_fields``).
        """
        self._ensure_open()
        if self._pending_updates:
            pending = sorted(self._pending_updates)
            raise AcpProtocolError(
                "turn ended with updates for unknown tool calls: "
                f"{pending}"
            )
        try:
            state = _TERMINAL_REASONS[stop_reason]
        except KeyError:
            raise AcpProtocolError(f"unknown stop reason {stop_reason!r}") from None
        payload: dict[str, Any] = {"state": state, "stop_reason": stop_reason}
        if raw_stop_reason is not None:
            if raw_stop_reason not in _TERMINAL_REASONS:
                raise AcpProtocolError(f"unknown stop reason {raw_stop_reason!r}")
            payload["raw_stop_reason"] = raw_stop_reason
        if approval_denied is not None:
            payload["approval_denied"] = bool(approval_denied)
        if turn_usage:
            payload["turn_usage"] = dict(turn_usage)
        if detail:
            payload["detail"] = detail
        if state == "completed":
            self._turn_open = False
            return [self._emit(RuntimeEventKind.LIFECYCLE, payload)]
        self._terminated = True
        if state == "failed":
            return [
                self._emit(RuntimeEventKind.ERROR, {"message": detail or stop_reason,
                                                    **({"code": code} if code else {})}),
                self._emit(RuntimeEventKind.LIFECYCLE, payload),
            ]
        return [self._emit(RuntimeEventKind.LIFECYCLE, payload)]

    def _on_message_chunk(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        text, block_type = _block_text(update.get("content"), where="agent_message_chunk")
        payload: dict[str, Any] = {"chunk": text}
        if block_type != "text":
            payload["content_type"] = block_type
        return [self._emit(RuntimeEventKind.MESSAGE, payload)]

    def _on_thought_chunk(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        text, _ = _block_text(update.get("content"), where="agent_thought_chunk")
        return [self._emit(RuntimeEventKind.MESSAGE, {"thought": text})]

    def _on_tool_call(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        call_id = update.get("toolCallId", "")
        if not call_id or not isinstance(call_id, str):
            raise AcpProtocolError("tool_call.toolCallId is required")
        if call_id in self._seen_calls:
            raise AcpProtocolError(f"duplicate tool_call id {call_id!r}")
        self._seen_calls.add(call_id)
        events = [
            self._emit(
                RuntimeEventKind.TOOL_CALL,
                {
                    "tool_call_id": call_id,
                    "title": update.get("title", ""),
                    "kind": update.get("kind", ""),
                    "status": update.get("status", "pending"),
                    **_tool_detail(update),
                },
            )
        ]
        events.extend(self._content_results(call_id, update.get("content")))
        for buffered in self._pending_updates.pop(call_id, []):
            events.extend(self._on_tool_call_update(buffered, known_id=call_id))
        return events

    def _on_tool_call_update(
        self, update: dict[str, Any], *, known_id: str = ""
    ) -> list[RuntimeEvent]:
        call_id = known_id or update.get("toolCallId", "")
        if not call_id or not isinstance(call_id, str):
            raise AcpProtocolError("tool_call_update.toolCallId is required")
        if not known_id and call_id not in self._seen_calls:
            self._pending_updates.setdefault(call_id, []).append(update)
            return []
        content = update.get("content")
        events = [
            self._emit(
                RuntimeEventKind.TOOL_RESULT,
                {
                    "tool_call_id": call_id,
                    "status": update.get("status", ""),
                    "content": content_text(content),
                    **({"title": update["title"]} if isinstance(update.get("title"), str) else {}),
                    **_tool_detail(update),
                },
            )
        ]
        events.extend(self._content_results(call_id, content))
        return events

    def _content_results(self, call_id: str, content: object) -> list[RuntimeEvent]:
        """Diffs inside tool-call content become their own results."""
        if content is None:
            return []
        if not isinstance(content, list):
            raise AcpProtocolError("tool call content must be a list")
        events = []
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "diff":
                continue
            path = item.get("path", "")
            if not path or not isinstance(path, str):
                raise AcpProtocolError("diff content requires a path")
            events.append(
                self._emit(
                    RuntimeEventKind.TOOL_RESULT,
                    {
                        "tool_call_id": call_id,
                        "status": "diff",
                        "path": path,
                        "old_text": item.get("oldText") or "",
                        "new_text": item.get("newText") or "",
                    },
                )
            )
        return events

    def _on_usage(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        """Context occupancy, with the cost and model when the harness reports them.

        Only plain numbers and the reported model name are kept: a snapshot to show,
        never a billable call count (:mod:`garuda.observability.acp_usage`).
        """
        usage = {}
        for field, key in (("used", "context_used"), ("size", "context_size")):
            value = update.get(field)
            if type(value) is int and value >= 0:
                usage[key] = value
        cost = update.get("cost")
        if isinstance(cost, dict) and cost.get("currency") == "USD" and isinstance(
                cost.get("amount"), (int, float)) and not isinstance(cost["amount"], bool) \
                and cost["amount"] >= 0:
            usage["cost_usd"] = float(cost["amount"])
        meta = update.get("_meta")
        model = meta.get("_claude/model") if isinstance(meta, dict) else None
        statuses = {}
        if isinstance(model, str) and 0 < len(model) <= 128:
            usage["model"] = model
        elif isinstance(model, str) and model:
            statuses["usage.model"] = "withheld"
        # claude-agent-acp's account limit snapshot (#824): status, reset, window.
        limit = rate_limit_fields(meta.get("_claude/rateLimit") if isinstance(meta, dict) else None)
        if limit:
            usage["rate_limit"] = limit
        return [self._emit(RuntimeEventKind.MESSAGE,
                           {"text": "", "acp_update": "usage_update", "usage": usage,
                            **({"evidence_status": statuses} if statuses else {})})]

    def _on_plan(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        """A plan update as a bounded summary: counts by status and the first
        in-progress step's text. No other entry text, priority or `_meta`."""
        payload: dict[str, Any] = {"text": "", "acp_update": "plan"}
        entries = update.get("entries")
        if isinstance(entries, list):
            items = [entry for entry in entries if isinstance(entry, dict)]
            summary: dict[str, Any] = {"total": len(items), "completed": 0,
                                       "in_progress": 0, "pending": 0}
            current = ""
            for entry in items:
                status = entry.get("status")
                if status in ("completed", "in_progress", "pending"):
                    summary[status] += 1
                content = entry.get("content")
                if status == "in_progress" and not current and isinstance(content, str):
                    current = " ".join(content.split())[:_TEXT_BOUND]
            if current:
                summary["current"] = current
            payload["plan"] = summary
        return [self._emit(RuntimeEventKind.MESSAGE, payload)]

    def _on_unknown(self, update: dict[str, Any]) -> list[RuntimeEvent]:
        # `available_commands_update`, `current_mode_update`,
        # `user_message_chunk` (history replay) and future kinds.
        return [
            self._emit(
                RuntimeEventKind.MESSAGE,
                {"text": "", "acp_update": update["sessionUpdate"]},
            )
        ]


def _block_text(block: object, *, where: str) -> tuple[str, str]:
    """Text of one v1 content block, plus its type. Non-text blocks carry no
    text here; their type is kept so a reader knows something was elided."""
    if not isinstance(block, dict):
        raise AcpProtocolError(f"{where}.content must be a content block")
    block_type = block.get("type")
    if not isinstance(block_type, str) or not block_type:
        raise AcpProtocolError(f"{where}.content requires a type")
    if block_type == "text":
        text = block.get("text", "")
        if not isinstance(text, str):
            raise AcpProtocolError(f"{where}.content.text must be a string")
        return text, block_type
    return "", block_type


def content_text(content: object) -> str:
    """Joined text of `{"type": "content", "content": <block>}` items."""
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "content":
            block = item.get("content")
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
    return "\n".join(parts)


_content_text = content_text  # the former private name
