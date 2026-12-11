"""Pluggable context-condensation strategies.

A `Condenser` decides, given the current conversation and a token-budget signal,
whether and how to shrink history. Strategies are swappable so callers can trade
fidelity for cost/latency:

* `MicrocompactCondenser` (default) — cheaper than summarizing: first prunes bulky
  *old* tool outputs in place (no LLM call; message structure and tool_call ids stay
  valid), and only when there is nothing left to prune does it fall back to a full
  LLM summarize. A prune event resets the prompt cache from the first pruned message,
  so prunes are batched (all eligible outputs at once) and triggered infrequently
  (only at high usage) to keep cache-miss events rare. Buffered outputs keep their
  `buffer:<id>` retrieval pointer through pruning.
* `RecentWindowCondenser` — no LLM: keep system + task + last N turns, drop the
  middle. Cheapest, lossy (OpenHands "recent events" style).
* `SummarizingCondenser` — always full 3-step summarize-and-rebuild.

Each strategy's `condense` returns a NEW message list, or None to leave history
unchanged this turn.
"""

import logging
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from garuda.context.summarizer import (
    SummaryUnusable,
    summarize_incremental,
    summarize_three_step,
)
from garuda.model.protocol import Model
from garuda.types import Message, Role

if TYPE_CHECKING:
    from garuda.core.buffer import ToolOutputBuffer

logger = logging.getLogger(__name__)

# Matches the id in a `[buffer:<id> | ... ]` stub produced by the tool-output buffer.
_BUFFER_ID_RE = re.compile(r"\[buffer:([^\s|\]]+)")


@dataclass
class CondenserContext:
    """Everything a condenser needs to make and apply a decision."""

    messages: list[Message]
    model: Model
    task: str
    used_tokens: int
    max_context_tokens: int
    proactive_threshold: int
    keep_recent_turns: int
    enable_three_step_summary: bool = True
    # Session tool-output buffer, when available. Condensers use it to demote
    # content to disk instead of destroying it (retrievable via buffer_grep/slice).
    buffer: "ToolOutputBuffer | None" = None
    # The harness's own structured record of the run (see context/state_card.py),
    # already rendered. Passed to the summarizer as established fact so the model
    # is asked for judgement rather than recall, and carried into the rebuilt
    # history so those facts survive verbatim rather than through a paraphrase.
    working_state: str = ""
    # Set by ``force_compact`` after the provider rejected the prompt: every
    # threshold trips, and the "worth summarizing" guard does not apply.
    forced: bool = False

    @property
    def free_tokens(self) -> int:
        return self.max_context_tokens - self.used_tokens

    @property
    def usage_fraction(self) -> float:
        if self.max_context_tokens <= 0:
            return 0.0
        return self.used_tokens / self.max_context_tokens


@dataclass
class CondenseOutcome:
    """What a condensation pass actually did.

    ``condense`` returns a message list, which says *that* history changed but not
    how: a microcompact prune and a full summarize-and-rebuild are indistinguishable
    from the outside, and the prune count was computed and thrown away. Since both
    have very different costs and very different effects on what the model can still
    see, a trajectory that cannot tell them apart cannot explain a run that forgot
    something. So the strategy reports its own verdict alongside the result.
    """

    strategy: str
    # "prune"      — tool outputs stubbed in place; structure and cache prefix kept
    # "summarize"  — history rebuilt around a generated summary (costs model calls)
    # "window"     — older messages dropped outright, no model call
    action: str
    pruned: int = 0


@runtime_checkable
class Condenser(Protocol):
    async def condense(self, cx: CondenserContext) -> list[Message] | None: ...

    # Optional. Drop any running state accumulated about a *particular*
    # conversation, keeping tuning. Called on a copy handed to a context that does
    # not share the history that state describes. Strategies holding no such state
    # need not implement it; callers must go through ``reset_condenser`` below.
    def reset(self) -> None: ...


def reset_condenser(condenser: object) -> None:
    """Clear a condenser's conversation-specific state, if it has any."""
    reset = getattr(condenser, "reset", None)
    if callable(reset):
        reset()


def condense_outcome(condenser: object) -> CondenseOutcome | None:
    """The verdict from a condenser's most recent pass, if it reports one.

    Read through ``getattr`` for the same reason ``reset_condenser`` is: the
    protocol member is optional, and a third-party or test condenser that only
    implements ``condense`` must keep working. A missing verdict degrades the
    summarization event to what it carried before, never breaks the run.
    """
    outcome = getattr(condenser, "last_outcome", None)
    return outcome if isinstance(outcome, CondenseOutcome) else None


# --- shared helpers ----------------------------------------------------------

PRUNE_MIN_CHARS = 500


def _window_boundary(messages: list[Message], keep_recent_turns: int) -> int:
    """Index where the recent window begins (keep_recent_turns assistant turns
    from the end); 0 if the whole history fits in the window."""
    turns = 0
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].role == Role.ASSISTANT:
            turns += 1
            if turns >= keep_recent_turns:
                return index
    return 0


def _prune_tool_call_arguments(message: Message, prune_min_chars: int) -> bool:
    """Stub oversized string values inside an old assistant turn's tool arguments.

    Only the *values* are replaced, never the argument keys or the call's id/name:
    the shape stays a valid arguments object, so providers that validate it against
    the tool schema still accept the replayed history, and the model can still see
    *which* call it made and with which parameters.
    """
    if message.metadata.get("args_pruned"):
        return False
    changed = False
    for call in message.tool_calls or []:
        arguments = getattr(call, "arguments", None)
        if not isinstance(arguments, dict):
            continue
        for key, value in list(arguments.items()):
            if isinstance(value, str) and len(value) > prune_min_chars:
                arguments[key] = (
                    f"[pruned to save context: {len(value)} chars of "
                    f"{key!r} passed to {call.name}]"
                )
                changed = True
    if changed:
        message.metadata["args_pruned"] = True
    return changed


def microcompact_messages(
    messages: list[Message],
    keep_recent_turns: int,
    prune_min_chars: int = PRUNE_MIN_CHARS,
    buffer: "ToolOutputBuffer | None" = None,
) -> int:
    """Prune bulky tool outputs outside the recent window, in place.

    Preserves message structure (and thus prompt-cache prefixes) — only old
    tool-result *contents* are stubbed. Returns the number pruned.
    """
    boundary = _window_boundary(messages, keep_recent_turns)
    pruned = 0
    for message in messages[:boundary]:
        # An assistant turn's own tool *arguments* can dwarf the result it produced —
        # a whole-file write_file carries the entire file. Pruning only tool results
        # left that text in the window for the rest of the run.
        if message.role == Role.ASSISTANT and message.tool_calls:
            if _prune_tool_call_arguments(message, prune_min_chars):
                pruned += 1
        if (
            message.role == Role.TOOL
            and len(message.content or "") > prune_min_chars
            and not message.metadata.get("pruned")
        ):
            original_len = len(message.content)
            if message.name == "invoke_subagent" and "child_result" in message.metadata:
                from garuda.core.child_result import (
                    canonical_json,
                    render_child_result_handoff,
                    validate_child_result_envelope,
                )

                child = validate_child_result_envelope(message.metadata["child_result"])
                if child is not None and message.content.endswith(canonical_json(child)):
                    # The typed owner already bounded this handoff. Drop its
                    # prose while retaining the canonical envelope needed for
                    # retrieval and authorized resume, under the same byte cap.
                    content = render_child_result_handoff("", child, len(message.content.encode("utf-8")))
                    if content.endswith(canonical_json(child)):
                        message.content = content
                        message.metadata["pruned"] = True
                        pruned += 1
                        continue
            from garuda.core.artifact_read_model import validate_descriptor

            retained_capture = validate_descriptor(message.metadata.get("artifact_capture"))
            literal_output = retained_capture is not None and retained_capture["owner"]["kind"] in {
                "inline-tool-result", "capture-attempt",
            }
            failed_capture = (
                retained_capture is not None
                and retained_capture["owner"]["kind"] == "capture-attempt"
            )
            # If this output was captured in the tool-output buffer, keep the
            # retrieval pointer so the agent can still pull it back after pruning
            # (losing it would strand data that IS still available on disk).
            buffer_id = None if literal_output else message.metadata.get("buffer_id")
            if not buffer_id and not literal_output:
                match = _BUFFER_ID_RE.search(message.content or "")
                buffer_id = match.group(1) if match else None
            if not buffer_id and buffer is not None:
                from garuda.core.artifact_read_model import validate_descriptor

                capture = validate_descriptor(message.metadata.get("artifact_capture"))
                if (capture is not None and capture["owner"]["kind"] == "buffer"
                        and capture["storage_session_id"] == buffer.session_id):
                    # Hooks may replace a stub's text. Its retained owner facts
                    # still identify the original bytes; never republish the view
                    # over that payload using the same call-derived buffer id.
                    buffer_id = capture["owner"]["reference"]
            if not buffer_id and buffer is not None and not failed_capture:
                # Demote, don't destroy: outputs below the live buffering threshold
                # were never stored, and re-running the tool is not always possible
                # (stateful commands). Same id derivation as the loop's stubs: short,
                # and re-keyed if a reused call id already holds another output.
                from garuda.core.artifact_read_model import (
                    failed_descriptor,
                    inherited_source_capture,
                    source_capture,
                )
                from garuda.core.buffer import buffer_id_for

                capture = source_capture(kind="context_archive", completeness="unknown")
                try:
                    seed = message.tool_call_id or message.content
                    store_id = buffer_id_for(seed, buffer)
                    capture = inherited_source_capture(
                        [message.metadata.get("artifact_capture")],
                        kind="context_archive",
                        identity=message.tool_call_id,
                    )
                    ref = buffer.store(
                        store_id, message.content, tool_name=message.name or "", capture=capture
                    )
                    buffer_id = store_id
                    message.metadata["artifact_capture"] = ref.artifact
                except Exception:
                    logger.warning("Prune-time buffer store failed", exc_info=True)
                    message.metadata["artifact_capture"] = failed_descriptor(
                        storage_session_id=buffer.session_id, producer=message.name or "context_archive",
                        source=capture, reason="capture_failed",
                    )
            if buffer_id:
                from garuda.core.artifact_read_model import validate_descriptor

                capture = validate_descriptor(message.metadata.get("artifact_capture"))
                bound = (
                    capture is not None and buffer is not None
                    and capture["owner"] == {"kind": "buffer", "reference": buffer_id}
                    and capture["storage_session_id"] == buffer.session_id
                )
                if capture is None:
                    message.metadata["artifact_capture"] = None
                else:
                    # Matching ids establish binding, not current retention.
                    # Neither uncertainty erases historical source facts.
                    capture["availability"] = {
                        "state": "unknown", "integrity": "unverified",
                        "reason": "retention_not_checked" if bound else "reference_binding_unknown",
                    }
                    message.metadata["artifact_capture"] = capture
                message.content = (
                    f"[tool output pruned to save context: was {original_len} chars. "
                    f'Captured output reference: buffer:{buffer_id} '
                    '(current availability unverified) — retrieve with '
                    f'buffer_grep/buffer_slice(buffer_id="{buffer_id}").]'
                )
            else:
                if buffer is None:
                    from garuda.core.artifact_read_model import validate_descriptor

                    capture = validate_descriptor(message.metadata.get("artifact_capture"))
                    if capture is not None and capture["owner"]["kind"] == "inline-tool-result":
                        # Retain the source commitment while recording that its
                        # entire inline representation has now been discarded.
                        omitted, size = capture["omitted_view_bytes"], capture["size"]["bytes"]
                        capture["omitted_view_bytes"] = (
                            omitted + size if omitted is not None and size is not None else None
                        )
                        capture["redaction"]["representation"] = "pruned-tool-result"
                        capture["availability"] = {
                            "state": "unavailable", "integrity": "unknown",
                            "reason": "inline_payload_pruned",
                        }
                    # Failed captures retain their own failure facts. Only
                    # absent or invalid legacy facts become explicit unknown.
                    message.metadata["artifact_capture"] = capture
                message.content = (
                    f"[tool output pruned to save context: was {original_len} chars. "
                    "Re-run the tool if this output is needed again.]"
                )
            message.metadata["pruned"] = True
            pruned += 1
    if pruned:
        retire_orphaned_pointers(messages)
    return pruned


def retire_orphaned_pointers(messages: list[Message]) -> int:
    """Rewrite ``[unchanged]`` repeat-read pointers whose target is gone, in place.

    A pointer answers a repeated call by referring to the earlier result instead
    of resending it. Its target is the latest earlier non-pointer result of the
    identical call (same name and arguments). Once that result is pruned or no
    longer in ``messages`` (summarized or windowed away), the pointer would claim
    content that is not there; it is rewritten to say so. Callers run this in the
    pass that already rewrote history, and the target always precedes the
    pointer, so it never moves the prompt-cache boundary. Returns the count.
    """
    from garuda.core.action_memo import (
        UNCHANGED_PREFIX,
        call_signature,
        retire_unchanged_pointer,
    )

    signatures: dict[str, str] = {}
    latest: dict[str, Message] = {}
    retired = 0
    for message in messages:
        if message.role == Role.ASSISTANT:
            for call in message.tool_calls or []:
                signatures[call.id] = call_signature(call)
            continue
        if message.role != Role.TOOL:
            continue
        signature = signatures.get(message.tool_call_id or "")
        if (message.content or "").startswith(UNCHANGED_PREFIX):
            if message.metadata.get("pointer_retired"):
                continue
            target = latest.get(signature) if signature is not None else None
            if target is None or target.metadata.get("pruned"):
                message.content = retire_unchanged_pointer(message.content)
                message.metadata["pointer_retired"] = True
                retired += 1
        elif signature is not None:
            latest[signature] = message
    return retired


def recent_messages(
    messages: list[Message], keep_recent_turns: int, exclude: set[int] | None = None
) -> list[Message]:
    """Last N assistant turns, dropping any leading orphaned TOOL messages
    (a tool result with no preceding assistant turn is an invalid sequence)."""
    if keep_recent_turns <= 0:
        return []
    exclude = exclude or set()
    collected: list[Message] = []
    turns = 0
    for message in reversed(messages):
        if message.role == Role.SYSTEM or id(message) in exclude:
            continue
        if message.role == Role.ASSISTANT:
            turns += 1
        collected.append(message)
        if turns >= keep_recent_turns:
            break
    result = list(reversed(collected))
    while result and result[0].role == Role.TOOL:
        result.pop(0)
    return result


def compact_summary(messages: list[Message]) -> str:
    """LLM-free fallback summary: a truncated transcript tail."""
    lines: list[str] = []
    for message in messages[-40:]:
        snippet = (message.content or "")[:500]
        if message.tool_calls:
            calls = ", ".join(
                f"{call.name}({str(call.arguments)[:200]})" for call in message.tool_calls
            )
            snippet = f"{snippet} [tool calls: {calls}]".strip()
        lines.append(f"- {message.role.value}: {snippet}")
    return "\n".join(lines)


def _rebuild_with_summary(
    messages: list[Message],
    summary: str,
    keep_recent_turns: int,
    inherited: list[Message] | None = None,
) -> list[Message]:
    from garuda.core.session_fork import INHERITED_CONTEXT_KEY

    system = messages[0] if messages and messages[0].role == Role.SYSTEM else None
    task = next((m for m in messages if m.role == Role.USER), None)
    recent = recent_messages(messages, keep_recent_turns, exclude={id(system), id(task)})
    rebuilt: list[Message] = []
    if system:
        rebuilt.append(system)
    if task:
        rebuilt.append(task)
    # The working-state card is not embedded here even though the
    # summarizer was given it: whoever owns the card re-pins it after every
    # compaction (see run_state.reinject_pinned_state), at the end of the history
    # where it is most visible. Writing it here too produced two copies whenever a
    # prune-then-summarize sequence left the earlier pin inside the recent window.
    rebuilt.extend(inherited or [])
    # Any current inputs get the current-summary header (an unusable model reply
    # falls back to a compact transcript, so the body is not empty then).
    # Omit it only when there were no current inputs to summarize.
    if summary or any(INHERITED_CONTEXT_KEY not in m.metadata for m in messages):
        rebuilt.append(Message(role=Role.USER, content=f"{_SUMMARY_HEADER}\n{summary}"))
    rebuilt.extend(recent)
    retire_orphaned_pointers(rebuilt)
    return rebuilt


def _partition(
    cx: CondenserContext, keep_recent_turns: int,
) -> tuple[list[Message], list[Message], list[Message]]:
    """Split dropped inherited history from current inputs and reusable summaries."""
    from garuda.core.session_fork import INHERITED_CONTEXT_KEY

    system = cx.messages[0] if cx.messages and cx.messages[0].role == Role.SYSTEM else None
    task = next((m for m in cx.messages if m.role == Role.USER), None)
    kept = {id(system), id(task)}
    kept.update(id(m) for m in recent_messages(cx.messages, keep_recent_turns, exclude=kept))
    inherited = [m for m in cx.messages if id(m) not in kept and INHERITED_CONTEXT_KEY in m.metadata]
    current = [m for m in cx.messages if INHERITED_CONTEXT_KEY not in m.metadata]
    summaries = [m for m in inherited if isinstance(m.metadata[INHERITED_CONTEXT_KEY], dict)
                 and m.metadata[INHERITED_CONTEXT_KEY].get("derived_from") == "compaction_summary"]
    if len(summaries) == len(inherited):
        return [], summaries, current
    return inherited, [], current


def _inherited_summary(inputs: list[Message], summary: str) -> Message:
    from garuda.core.session_fork import inherited_sources, mark_inherited

    sources = inherited_sources(inputs)
    message = Message(
        role=Role.USER,
        content=(f"Inherited context summary (context fork from session {', '.join(sorted(sources))}; "
                 f"historical, not evidence for the current workspace):\n{summary}"),
    )
    mark_inherited(message, sources, "compaction_summary")
    return message


async def _build_segment_summary(cx: CondenserContext) -> str:
    if not cx.messages:
        return ""
    if cx.enable_three_step_summary:
        try:
            return await summarize_three_step(cx.model, cx.messages, cx.task)
        except Exception as exc:
            logger.warning(
                "Three-step summarization failed (%s: %s); falling back to compact summary",
                type(exc).__name__,
                exc,
            )
    return compact_summary(cx.messages)


async def build_summary(cx: CondenserContext) -> tuple[str, list[Message]]:
    inputs, inherited, current = _partition(cx, cx.keep_recent_turns)
    if inputs:
        summary = await _build_segment_summary(replace(
            cx, messages=inputs, task="Summarize historical inherited context.", working_state="",
        ))
        inherited = [_inherited_summary(inputs, summary)]
    return await _build_segment_summary(replace(cx, messages=current)), inherited


# --- strategies --------------------------------------------------------------

# Once a summary rebuild happens, don't summarize again until the conversation has
# grown by at least this many messages — unless usage is critically high — so we
# don't pay a 3-call summarize every single turn (the "re-summarize cliff").
_RESUMMARIZE_MIN_GROWTH = 8
_CRITICAL_FRACTION = 0.92
# A summary rebuild keeps the system prompt, the task and the recent turns, and
# adds a summary of its own (often 500-1,500 tokens). On a small window the fixed
# prompt alone can sit past the critical fraction, which bypasses the growth
# guard; there a re-summary is only worth a model call when it drops at least
# this much history (or a twentieth of the capacity, on a tiny one). The
# summarizing strategy, which has no growth guard, needs some droppable history.
_MIN_SUMMARIZE_GAIN_TOKENS = 2_000
_SUMMARY_HEADER = "Conversation summary (context compacted):"


def droppable_tokens(cx: CondenserContext) -> int:
    """Rough tokens a summary rebuild would remove from the history.

    Everything but the system prompt, the task, the kept recent turns,
    carried-over inherited summaries and an earlier summary (which the new one
    replaces with something of similar size). Local estimate, chars / 4.
    """
    system = cx.messages[0] if cx.messages and cx.messages[0].role == Role.SYSTEM else None
    task = next((m for m in cx.messages if m.role == Role.USER), None)
    kept = {id(system), id(task)}
    kept.update(id(m) for m in recent_messages(cx.messages, cx.keep_recent_turns, exclude=kept))
    chars = 0
    for message in cx.messages:
        if id(message) in kept or (message.content or "").startswith(_SUMMARY_HEADER):
            continue
        chars += len(message.content or "")
        for call in message.tool_calls or ():
            chars += len(call.name) + len(str(call.arguments))
    return chars // 4


def worth_summarizing(cx: CondenserContext, *, critical: bool = False) -> bool:
    """Whether a summary rebuild would free any history (enough, when ``critical``).

    A forced compaction (the provider already rejected the prompt) always may.
    """
    if cx.forced:
        return True
    droppable = droppable_tokens(cx)
    if not critical:
        return droppable > 0
    return droppable >= min(_MIN_SUMMARIZE_GAIN_TOKENS, cx.max_context_tokens // 20)


class MicrocompactCondenser:
    """Prune old tool outputs first (cache-friendly); summarize as last resort."""

    def __init__(self, microcompact_fraction: float = 0.75, prune_min_chars: int = PRUNE_MIN_CHARS):
        self.microcompact_fraction = microcompact_fraction
        self.prune_min_chars = prune_min_chars
        self._last_summary_len = 0
        # Running structured state, maintained incrementally across compactions so
        # summary quality doesn't drift over long horizons (vs re-deriving prose).
        self._state = ""
        self._inherited_state = ""
        self.last_outcome: CondenseOutcome | None = None

    def reset(self) -> None:
        """Forget this conversation, keep the tuning.

        These fields describe one specific history. Carried into a context
        that does not have that history — a subagent handed a state card rather
        than a transcript — ``_state`` becomes notes about work the child never
        did, which its own summarize would then fold its transcript into; and a
        high ``_last_summary_len`` suppresses the child's first summarize until its
        message count passes a number it had no part in reaching.
        """
        self._state = ""
        self._inherited_state = ""
        self._last_summary_len = 0

    async def condense(self, cx: CondenserContext) -> list[Message] | None:
        self.last_outcome = None
        if cx.usage_fraction < self.microcompact_fraction:
            return None
        # The count was already computed and discarded by an `> 0` test. It is the
        # only measure of how much a prune recovered, so it is worth carrying.
        pruned = microcompact_messages(
            cx.messages, cx.keep_recent_turns, self.prune_min_chars, cx.buffer
        )
        if pruned > 0:
            self.last_outcome = CondenseOutcome("microcompact", "prune", pruned)
            return list(cx.messages)
        if cx.free_tokens >= cx.proactive_threshold:
            return None
        # Guard against re-summarizing every turn after a rebuild (nothing left to
        # prune, still over threshold): require real growth, unless we're critical.
        grown = len(cx.messages) > self._last_summary_len + _RESUMMARIZE_MIN_GROWTH
        if not grown and cx.usage_fraction < _CRITICAL_FRACTION:
            return None
        # Re-summarizing soon after a summary, only because usage is critical, has
        # to drop a real amount: otherwise a small window whose fixed prompt sits
        # past the critical fraction pays a summary call on every turn.
        if (not grown and self._last_summary_len > 0
                and not worth_summarizing(cx, critical=True)):
            return None
        summary, inherited = await self._summarize(cx)
        rebuilt = _rebuild_with_summary(cx.messages, summary, cx.keep_recent_turns, inherited)
        self._last_summary_len = len(rebuilt)
        self.last_outcome = CondenseOutcome("microcompact", "summarize")
        return rebuilt

    async def _summarize(self, cx: CondenserContext) -> tuple[str, list[Message]]:
        """Fold each provenance segment into its own running notes."""
        inputs, inherited, current = _partition(cx, cx.keep_recent_turns)
        if inputs:
            summary = await self._summarize_segment(replace(
                cx, messages=inputs, task="Summarize historical inherited context.", working_state="",
            ), inherited=True)
            inherited = [_inherited_summary(inputs, summary)]
        summary = await self._summarize_segment(replace(cx, messages=current))
        return summary, inherited

    async def _summarize_segment(self, cx: CondenserContext, *, inherited: bool = False) -> str:
        if not cx.messages:
            return ""
        if not cx.enable_three_step_summary:
            return compact_summary(cx.messages)
        prior = self._inherited_state if inherited else self._state
        try:
            state = await summarize_incremental(
                cx.model, prior, cx.messages, cx.task, cx.working_state,
            )
            if inherited:
                self._inherited_state = state
            else:
                self._state = state
            return state
        except SummaryUnusable as exc:
            # A cut-off or empty reply is not a summary. Keep the running notes
            # unchanged, and carry this segment as a plain transcript tail so the
            # turns being dropped are never replaced by nothing.
            logger.warning("Incremental summary %s; using compact summary", exc)
            fallback = compact_summary(cx.messages)
            if not prior.strip():
                return fallback
            return f"{prior}\n\nTurns since these notes (unsummarized transcript tail):\n{fallback}"
        except Exception as exc:
            logger.warning(
                "Incremental summarize failed (%s: %s); using compact summary",
                type(exc).__name__,
                exc,
            )
            return compact_summary(cx.messages)


class RecentWindowCondenser:
    """Keep only system + task + last N turns; no LLM call."""

    def __init__(self, trigger_fraction: float = 0.85):
        self.trigger_fraction = trigger_fraction
        self.last_outcome: CondenseOutcome | None = None

    async def condense(self, cx: CondenserContext) -> list[Message] | None:
        self.last_outcome = None
        if cx.usage_fraction < self.trigger_fraction:
            return None
        system = cx.messages[0] if cx.messages and cx.messages[0].role == Role.SYSTEM else None
        task = next((m for m in cx.messages if m.role == Role.USER), None)
        recent = recent_messages(cx.messages, cx.keep_recent_turns, exclude={id(system), id(task)})
        rebuilt: list[Message] = []
        if system:
            rebuilt.append(system)
        if task:
            rebuilt.append(task)
        rebuilt.extend(recent)
        # Only report a change if we actually dropped messages.
        if len(rebuilt) >= len(cx.messages):
            return None
        # No `pruned`: nothing was stubbed in place. How many messages this dropped
        # is the manager's messages_before/after delta, which every action reports.
        retire_orphaned_pointers(rebuilt)
        self.last_outcome = CondenseOutcome("recent_window", "window")
        return rebuilt


class SummarizingCondenser:
    """Always full summarize-and-rebuild once over the proactive threshold."""

    def __init__(self):
        self.last_outcome: CondenseOutcome | None = None

    async def condense(self, cx: CondenserContext) -> list[Message] | None:
        self.last_outcome = None
        if cx.free_tokens >= cx.proactive_threshold or not worth_summarizing(cx):
            return None
        summary, inherited = await build_summary(cx)
        rebuilt = _rebuild_with_summary(cx.messages, summary, cx.keep_recent_turns, inherited)
        self.last_outcome = CondenseOutcome("summarizing", "summarize")
        return rebuilt


_STRATEGIES = {
    "microcompact": MicrocompactCondenser,
    "recent_window": RecentWindowCondenser,
    "summarizing": SummarizingCondenser,
}


def make_condenser(name: str) -> Condenser:
    try:
        return _STRATEGIES[name]()
    except KeyError:
        raise ValueError(
            f"Unknown condenser strategy {name!r}. Options: {sorted(_STRATEGIES)}"
        ) from None
