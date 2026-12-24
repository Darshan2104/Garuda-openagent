"""The agent turn loop.

``DefaultAgent.run`` drives turns and nothing else. What it used to also do lives
in four collaborators, assembled by ``prepare_run``:

- ``core/run_state.py`` — setup and the state a run carries (``RunState``)
- ``core/steering.py`` — the messages the harness injects between turns
- ``core/tool_runner.py`` — executing a tool call, or a concurrent read batch
- ``core/termination.py`` — the run-scoped terminal-tool strategy
- ``core/completion.py`` — the default ``task_complete`` gate

Read this file to learn the control flow; read those to change a behaviour. The
split exists because every fix to any one of those areas used to carry the blast
radius of all four.

Names re-exported here (``CONTINUE_NUDGE``, ``PARALLEL_SAFE_TOOLS``,
``CONTRACT_REJECT_LIMIT``, ``_budget_fraction``) are imported by tests and callers
from this module; they keep working from here.
"""

import asyncio
import logging

from garuda.context.manager import ContextManager
from garuda.core.advisor import MAX_BRIEF_CHARS, candidate_brief
from garuda.core.completion import CONTRACT_REJECT_LIMIT
from garuda.core.events import EventStore, EventType
from garuda.core.metrics import stopwatch
from garuda.core.permissions import PermissionEngine, permission_workspace
from garuda.core.run_state import RunState, prepare_run, reserved_output_tokens
from garuda.core.spend import SpendLimitExceeded, describe_refusal
from garuda.core.steering import (
    CONTEXT_WARNING_FRACTION,
    CONTEXT_WARNING_NUDGE,
    CONTINUE_NUDGE,
    FAILURE_STEER_NUDGE,
    FAILURE_STREAK_THRESHOLD,
    FINAL_SUBMISSION_PROMPT,
    FINAL_TURN_NUDGE,
    REPEAT_NUDGE,
    REPEAT_THRESHOLD,
    TASK_COMPLETE_STUCK_NUDGE,
    TRUNCATION_NOTE,
    batch_signature,
    budget_fraction,
    call_signature,
)
from garuda.core.termination import TerminalStrategy
from garuda.core.tool_runner import PARALLEL_SAFE_TOOLS
from garuda.model import accounting, streaming
from garuda.model.protocol import ContextOverflowError, Model
from garuda.model.tool_calls import TOOL_ARG_PARSE_ERROR_KEY
from garuda.model.usage import usage_metadata
from garuda.plugins.hooks import HookRegistry
from garuda.tools.protocol import Tool
from garuda.types import AgentConfig, AgentResult, Message, Role
from garuda.workspace.health import EnvironmentUnavailableError
from garuda.workspace.protocol import Environment

logger = logging.getLogger(__name__)

# Back-compat aliases: these were module-private helpers in loop.py before the
# split, and are imported by name from tests.
_budget_fraction = budget_fraction
_call_signature = call_signature
_batch_signature = batch_signature

__all__ = [
    "CONTEXT_WARNING_FRACTION",
    "CONTEXT_WARNING_NUDGE",
    "CONTINUE_NUDGE",
    "CONTRACT_REJECT_LIMIT",
    "FAILURE_STEER_NUDGE",
    "FAILURE_STREAK_THRESHOLD",
    "FINAL_SUBMISSION_PROMPT",
    "FINAL_TURN_NUDGE",
    "PARALLEL_SAFE_TOOLS",
    "REPEAT_NUDGE",
    "REPEAT_THRESHOLD",
    "TASK_COMPLETE_STUCK_NUDGE",
    "DefaultAgent",
]


def _live_metadata(response) -> dict:
    live = (response.raw or {}).get("live")
    return live if isinstance(live, dict) else {}


class DefaultAgent:
    def __init__(self, profile_name: str = "build"):
        self._profile_name = profile_name

    @property
    def profile_name(self) -> str:
        return self._profile_name

    async def run(
        self,
        task: str,
        model: Model,
        env: Environment,
        tools: list[Tool],
        config: AgentConfig | None = None,
        events: EventStore | None = None,
        permissions: PermissionEngine | None = None,
        hooks: HookRegistry | None = None,
        subagent_runner=None,
        agents_dir=None,
        context: ContextManager | None = None,
        checkpoint=None,
        buffer=None,
        emit_session_events: bool = True,
        state_checkpoint=None,
        pack_manager=None,
        pack_source_runtime: str = "native",
        pack_git_evidence: str = "",
        initial_state=None,
        workspace_delta_loader=None,
        terminal_strategy: TerminalStrategy | None = None,
        collection_model=None,
        collection_policy=None,
        allowed_tool_effects=None,
        model_delta_consumer=None,
        *,
        deadline_at: float | None = None,
    ) -> AgentResult:
        """Drive one task to a result.

        ``model_delta_consumer`` opts this run into live output: each model call
        streams when the model supports it, the consumer receives
        ``garuda.model.streaming.LiveDelta`` text/reasoning fragments, and the
        call still yields the complete response everything else acts on.
        """
        with permission_workspace(getattr(env, "workspace_root", None)):
            state = await prepare_run(
                task=task,
                profile_name=self._profile_name,
                model=model,
                env=env,
                tools=tools,
                config=config,
                events=events,
                permissions=permissions,
                hooks=hooks,
                subagent_runner=subagent_runner,
                agents_dir=agents_dir,
                context=context,
                checkpoint=checkpoint,
                buffer=buffer,
                emit_session_events=emit_session_events,
                state_checkpoint=state_checkpoint,
                pack_manager=pack_manager,
                pack_source_runtime=pack_source_runtime,
                pack_git_evidence=pack_git_evidence,
                initial_state=initial_state,
                workspace_delta_loader=workspace_delta_loader,
                terminal_strategy=terminal_strategy,
                collection_model=collection_model,
                collection_policy=collection_policy,
                allowed_tool_effects=allowed_tool_effects,
                model_delta_consumer=model_delta_consumer,
                deadline_at=deadline_at,
            )
            state.delta_consumer = model_delta_consumer

            # Auxiliary model calls (summarizer, buffer_query, verifier, ...) record to this
            # run's store for as long as it runs.
            accounting_token = accounting.bind(
                state.events, state.config.spend_gate,
                thinking_budget_tokens=state.config.thinking_budget_tokens)
            try:
                turn = 0
                for turn in range(1, state.config.max_turns + 1):
                    state.turn = turn
                    # Opened before compaction so this turn's record owns the compaction
                    # cost. Compaction happens *because* of the history this turn inherited,
                    # and attributing it to the previous turn would make the turn that paid
                    # for it look cheap.
                    state.metrics.open_turn(turn)

                    await state.compact_if_needed(turn)

                    state.steering.flush(state.context)
                    state.save_checkpoint()

                    should_stop, _ = state.steering.open_turn(turn, state.context, state.events)
                    if should_stop:
                        break

                    outcome = await self._run_turn(state, model, turn)
                    # Emitted after the turn's work, so a trajectory carries its own timing
                    # without a consumer having to difference event timestamps. A turn that
                    # ended the run has already flushed its own record (see
                    # RunState.flush_turn_metrics), and this is then a no-op.
                    state.flush_turn_metrics()
                    if outcome is not None:
                        return outcome

                return await self._final_submission(state, model, turn)
            finally:
                if state.advisor is not None:
                    state.advisor.active = False
                if state.emit_session_events and state.steering.reminders is not None:
                    state.steering.reminders.finish()
                accounting.reset(accounting_token)

    async def _final_submission(
        self, state: RunState, model: Model, turn: int
    ) -> AgentResult:
        """Spend one exchange whose only available tool is the run's terminal tool.

        The budget is gone and nothing has been accepted. ``FINAL_TURN_NUDGE`` has
        already asked for a commit and been ignored — it is a message, and a message
        cannot make the model stop investigating. Restricting the toolset can: with
        nothing else on offer, "submit or say nothing" is the whole action space.

        What it deliberately does not do is submit *for* the model. The evidence is
        the model's own, run by the ordinary gate against the real workspace, so a
        fabricated command fails here exactly as it would have failed earlier. A
        harness-issued completion would have to invent the evidence it carries, and
        a gate that accepts an empty one is worse than the missing commit.

        Skipped when there is no gate to satisfy (``enable_verifier`` off — those runs
        end on the first tool-free response anyway), the strategy opts out, or its
        terminal tool is unavailable. Run
        even past the wall-clock deadline: the deadline margin exists for exactly this
        wind-down, and being inside it is the case this was built for.
        """
        if not (
            state.config.force_final_submission
            and state.config.enable_verifier
            and state.terminal.supports_forced_submission
            and state.terminal.tool_name in state.tool_map
        ):
            return self._exhausted(state, turn)

        turns = min(turn, state.config.max_turns)
        schema = [
            entry
            for entry in state.tools_schema
            if (entry.get("function") or {}).get("name") == state.terminal.tool_name
        ]
        if not schema:
            return self._exhausted(state, turn)

        state.events.append(
            EventType.BUDGET,
            {"stage": "final_submission", "turn": turn, "attempted": True},
        )
        # Its own metrics record, labelled. Without one this call's tokens reached
        # `accumulate_usage` while no `turn_metrics` event described them, so anyone
        # reconciling the rollup against total usage was short exactly one call — on
        # precisely the runs that used this mechanism.
        state.metrics.open_turn(turn, label="final_submission")
        state.context.append(Message(role=Role.USER, content=FINAL_SUBMISSION_PROMPT))

        # This is the largest context the run will ever assemble: the last turn's
        # preflight ran before its tool results landed, and the prompt above is
        # appended on top of them. So it is the call most likely to overflow, and
        # going through the ordinary path is what makes the mechanism fire on long
        # runs — which are the runs that exhaust their budget in the first place.
        # Calling `model.complete` raw meant an overflow became a logged warning and
        # the mechanism silently did nothing.
        if state.config.enable_request_preflight:
            await state.compact_if_needed(turn)
        model_ms = [0.0]
        try:
            response = await self._complete_or_shrink(state, model, turn, model_ms, tools=schema)
        except SpendLimitExceeded as exc:
            if state.metrics.current is not None:
                state.metrics.current.model_ms = model_ms[0]
            return self._spend_limited(state, exc, turns)
        except Exception as exc:
            # The run had already failed; a model error here changes nothing about
            # that, so it is logged and the ordinary exhausted result stands.
            logger.warning("Final submission call failed: %s: %s", type(exc).__name__, exc)
            await self._advise(state, "candidate-ready", [], turn, ending="model error")
            record = state.metrics.current
            if record is not None:
                record.model_ms = model_ms[0]
            state.flush_turn_metrics()
            return self._exhausted(state, turn)

        record = state.metrics.current
        if record is not None:
            record.model_ms = model_ms[0]
        state.accumulate_usage(response.usage)
        state.context.note_usage(
            response.attempt_usage[-1]["usage"] if response.attempt_usage else response.usage
        )
        self._record_response(state, response, turn, model_ms[0])

        call = next(
            (c for c in response.tool_calls if c.name == state.terminal.tool_name), None
        )
        if call is None:
            # Nothing submitted. Any calls the response did make (a hallucinated
            # tool name reaches here) are answered first: `_record_response` has
            # already put an assistant message with `tool_calls` in the transcript,
            # and leaving those unanswered is the malformed-transcript bug this
            # change set exists to fix. `_exhausted` then reports the response's
            # content as the run's best answer.
            state.answer_open_calls(
                response.tool_calls, None, reason="Not executed: the run ended here."
            )
            state.flush_turn_metrics()
            return self._exhausted(state, turn)

        try:
            await self._advise(state, "candidate-ready", candidate_brief(call), turn)
            decision = await state.terminal.attempt(call, turn=turn)
        except EnvironmentUnavailableError as exc:
            # Nearly moot — the workspace is gone and this transcript will not be
            # replayed — but this is a change set about not leaving open calls, and
            # `AgentResult.messages` is handed out on this path like any other.
            state.answer_open_calls(
                response.tool_calls, None, reason="Not executed: the workspace became unavailable."
            )
            return state.abort_environment_dead(exc, turn)
        if decision.failure:
            state.answer_open_calls(
                response.tool_calls, None, reason="Not executed: the run ended here."
            )
            return self._output_failed(state, decision, turn)
        if not decision.accepted:
            # The gate answered `call` with its rejection feedback; a second
            # terminal call in the same response would still be open.
            state.answer_open_calls(
                response.tool_calls, None, reason="Not executed: the run ended here."
            )
            state.flush_turn_metrics()
            return self._exhausted(state, turn)

        state.answer_open_calls(
            response.tool_calls, call, terminal_name=state.terminal.tool_name
        )
        state.terminal.flush_notes()
        if state.emit_session_events:
            state.events.append(
                EventType.SESSION_END,
                {"success": True, "turns": turns, "via": "final_submission"},
            )
        return state.result(True, decision.summary, turns, output=decision.output)

    def _spend_limited(self, state: RunState, exc: SpendLimitExceeded, turns: int) -> AgentResult:
        """The same terminal spend result for ordinary and forced exchanges."""
        if state.emit_session_events:
            state.events.append(EventType.SESSION_END, {
                "success": False, "reason": "spend_limit", "spend_cause": exc.cause,
                "error": str(exc),
            })
        result = state.bare_result(False, describe_refusal(exc), turns)
        result.metadata["spend_limit"] = exc.cause
        return result

    async def _timed_complete(
        self, state: RunState, model: Model, model_ms: list[float], tools: list[dict] | None = None
    ):
        """One model call, adding only its own duration to ``model_ms``.

        Accumulated rather than assigned because an overflow turn makes two calls,
        and timed per call rather than around the whole turn so that a compaction
        happening between them is not booked as model latency.

        ``tools`` overrides the run's schema for this call; None means the run's own.
        Used by the final submission turn, whose restricted single-tool schema is the
        whole mechanism — so it cannot simply reuse ``state.tools_schema``.
        """
        elapsed = [0.0]
        messages = state.context.get_messages()
        _record_system_digest(state, messages)
        tools = state.tools_schema if tools is None else tools
        gate = state.config.spend_gate
        reservation = None
        # Never more output than the context reserved: prompt budget plus output
        # requested must fit the window (a derived window may shrink the reserve
        # below an explicit max_output_tokens).
        max_tokens = state.context.output_ceiling(state.config.max_tokens)
        if gate is not None:
            # Prompt as the context gauge measures it, plus the requested output
            # ceiling. A refusal raises before anything is sent.
            if gate.max_tokens is not None:
                reservation = await accounting.admit_call(
                    gate, "main", model, messages, tools=tools,
                    max_tokens=min(reserved_output_tokens(state.config),
                                   state.context.reserved_output_tokens),
                    shrink_output=True,
                )
                max_tokens = reservation.output_tokens
            else:
                estimate = (state.context.budget_snapshot()["used_tokens"]
                            + (max_tokens or accounting.AUXILIARY_OUTPUT_ESTIMATE))
                reservation = await accounting.admit(gate, "main", estimate)
        response = error = None
        try:
            with stopwatch() as holder:
                elapsed = holder
                if state.delta_consumer is None:
                    response = await model.complete(
                        messages,
                        tools=tools,
                        # Sent, not merely reserved against. run_state.reserved_output_tokens
                        # takes this as the ceiling on the response and shrinks the prompt
                        # budget to match; if the provider were never told, a smaller
                        # max_tokens would shrink the reserve while leaving the response
                        # free to exceed it — making the budget less safe on exactly the
                        # config that reads as tightening it.
                        max_tokens=max_tokens,
                    )
                    return response
                # Live output is a view of the same call: the response is assembled
                # in full before anything below dispatches a tool from it.
                call = await streaming.stream_complete(
                    model, messages, tools=tools, max_tokens=max_tokens,
                    consumer=state.delta_consumer,
                )
                call.response.raw = {**call.response.raw, "live": call.metadata()}
                response = call.response
                return response
        except BaseException as exc:
            error = exc
            interrupted = isinstance(exc, asyncio.CancelledError)
            if isinstance(exc, Exception) or (interrupted and getattr(exc, "attempt_usage", None)):
                usage = getattr(exc, "usage", {})
                usage = usage if isinstance(usage, dict) else {}
                live = getattr(exc, "live", None)
                state.accumulate_usage(usage)
                state.events.append(EventType.MODEL_CALL_FAILED, {
                    "turn": state.metrics.current.turn if state.metrics.current else None,
                    "usage": usage,
                    "duration_ms": elapsed[0],
                    "outcome": "interrupted" if interrupted else "failed",
                    **usage_metadata(exc, failed=True),
                    **(live if isinstance(live, dict) and state.delta_consumer is not None else {}),
                })
            raise
        finally:
            # Runs after the stopwatch's own exit has filled the holder, so this is
            # correct on the raising path too — which is the one that matters here.
            model_ms[0] = round(model_ms[0] + elapsed[0], 3)
            if reservation is not None:
                # Charge reported usage even on failure. Without usage, definite
                # rejections release the reservation so overflow recovery can run
                # under a dollar-only cap; interrupted and unknown-outcome calls
                # charge their estimate with unknown cost.
                await accounting.settle(gate, reservation, response=response, error=error,
                                        model=model)

    async def _complete_or_shrink(
        self,
        state: RunState,
        model: Model,
        turn: int,
        model_ms: list[float],
        tools: list[dict] | None = None,
    ):
        """The turn's model call, retried once against a forcibly shrunk history.

        The budget is an estimate, and an estimate can be wrong: a tokenizer that
        is not the provider's, an image costed by a flat guess, a resumed session
        whose first prompt was never measured against a provider count. When it is
        wrong in the low direction the provider rejects the request outright.

        Before this, that ended the run — the client correctly does not retry an
        oversized prompt, and the loop had no handler, so a recoverable condition
        was reported as a dead model. Compacting first makes the retry meaningful:
        it is a different, smaller request, not the same one sent twice.
        """
        try:
            return await self._timed_complete(state, model, model_ms, tools=tools)
        except ContextOverflowError:
            before = state.context.budget_snapshot()
            # Timed and booked as compaction, not as model latency. force_compact can
            # make a summarizer call of its own, and an overflow turn is precisely the
            # turn someone later investigates for being slow — charging its compaction
            # to model_ms would send them to the provider for an answer that is here.
            with stopwatch() as compaction_ms:
                shrunk = await state.context.force_compact()
            record = state.metrics.current
            if record is not None:
                record.compaction_ms = round(record.compaction_ms + compaction_ms[0], 3)
            state.events.append(
                EventType.SUMMARIZATION,
                {
                    "turn": turn,
                    "reason": "context_overflow",
                    "recovered": shrunk,
                    "duration_ms": compaction_ms[0],
                    "gauge_said": before["used_tokens"],
                    "capacity": before["capacity_tokens"],
                    # What force_compact actually did, on the same keys the proactive
                    # path uses, so one reader handles both. Only populated when it
                    # changed something — `shrunk` False leaves the last value stale,
                    # which would misreport this event as a compaction that worked.
                    **((state.context.last_compaction or {}) if shrunk else {}),
                },
            )
            if not shrunk:
                # Nothing left to drop — an overflow dominated by the system prompt
                # or the tool schemas reaches here. Surfacing the original error is
                # honest: there is no smaller request to make. The attempt is not
                # free, which is why its cost is recorded above rather than hidden.
                raise
            logger.warning(
                "Prompt exceeded the context window (gauge read %s of %s); "
                "force-compacted and retrying once",
                before["used_tokens"],
                before["capacity_tokens"],
            )
            state.reinject_pinned_state()
            return await self._timed_complete(state, model, model_ms, tools=tools)

    async def _run_turn(
        self, state: RunState, model: Model, turn: int
    ) -> AgentResult | None:
        """One model call and its tool steps. Returns a result only if the run ends here."""
        # Preflight. Everything appended since the top-of-turn check — steering
        # nudges, re-pinned state, the previous turn's tool results — is in the
        # prompt now, so this is the first moment the budget can be measured against
        # what is actually about to be sent. Compacting here costs a summary;
        # discovering the overflow in the provider's 400 costs the turn.
        if state.config.enable_request_preflight:
            await state.compact_if_needed(turn)
        state.note_context_budget(turn)

        record = state.metrics.current
        # Timed around each model call rather than inside LitellmModel: one place,
        # and it measures every Model implementation the same way (litellm,
        # ScriptModel, the eval usage-tracking wrapper). Retry/backoff inside the
        # client is included on purpose — that is wall-clock the run actually spent.
        # An overflow turn makes two calls and compacts between them; only the calls
        # land here, so `model_ms` never absorbs compaction time.
        model_ms = [0.0]
        try:
            response = await self._complete_or_shrink(state, model, turn, model_ms)
        except SpendLimitExceeded as exc:
            if record is not None:
                record.model_ms = model_ms[0]
            return self._spend_limited(state, exc, turn)
        except Exception as exc:
            if record is not None:
                record.model_ms = model_ms[0]
            # One line, not a raw traceback: the failure reaches the caller as
            # the run's result (and an ACP client as an error, #674). The stack
            # stays available at debug level.
            logger.error("Model call failed after retries: %s: %s", type(exc).__name__,
                         " ".join(str(exc).split())[:500])
            logger.debug("Model call failure detail", exc_info=True)
            await self._advise(state, "candidate-ready", [], turn, ending="model error")
            if state.emit_session_events:
                state.events.append(
                    EventType.SESSION_END,
                    {
                        "success": False,
                        "reason": "model_error",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
            return state.bare_result(
                False, f"Model call failed: {type(exc).__name__}: {exc}", turn
            )

        if record is not None:
            record.model_ms = model_ms[0]
        state.accumulate_usage(response.usage)
        state.context.note_usage(
            response.attempt_usage[-1]["usage"] if response.attempt_usage else response.usage
        )
        self._scrub(response)
        self._record_response(state, response, turn, model_ms[0])

        if not response.tool_calls:
            state.final_message = response.content or ""
            # In an interactive chat a reply with text is the turn's answer: the user,
            # not a nudge, decides what comes next. An empty response is no reply and
            # still gets the nudge below.
            chat_reply = state.config.reply_ends_turn and bool(state.final_message.strip())
            if chat_reply or (
                not state.config.enable_verifier and state.config.output_schema is None
            ):
                if await self._advise(state, "candidate-ready", [state.final_message], turn):
                    return None
                if state.emit_session_events:
                    state.events.append(
                        EventType.SESSION_END, {"success": True, "turns": turn}
                    )
                return state.bare_result(True, state.final_message, turn)
            # Counted: a model that keeps answering without a tool call gets a
            # specific note, then the run winds down (Steering.note_no_tool_response).
            empty = not (response.content or "").strip()
            note = state.steering.note_no_tool_response(empty, state.events, turn)
            state.context.append(Message(role=Role.USER, content=note))
            return None

        state.steering.note_tool_response()

        try:
            if self._is_parallel_batch(response.tool_calls):
                await self._run_parallel_batch(state, response.tool_calls, turn)
                return None
            return await self._run_calls(state, response.tool_calls, turn)
        except SpendLimitExceeded as exc:
            state.answer_open_calls(
                response.tool_calls, None, reason=describe_refusal(exc),
            )
            return self._spend_limited(state, exc, turn)
        except EnvironmentUnavailableError as exc:
            # The more reachable of the two abort paths: any tool in the walk can
            # raise mid-response, so every call after it in that response is left
            # unanswered in the transcript `AgentResult.messages` hands out.
            state.answer_open_calls(
                response.tool_calls, None, reason="Not executed: the workspace became unavailable."
            )
            return state.abort_environment_dead(exc, turn)

    @staticmethod
    def _is_parallel_safe(call) -> bool:
        return (
            call.name in PARALLEL_SAFE_TOOLS
            and TOOL_ARG_PARSE_ERROR_KEY not in call.arguments
        )

    @classmethod
    def _is_parallel_batch(cls, calls) -> bool:
        """True when the whole response is one concurrent read batch.

        Kept as its own fast path even though ``_segment_calls`` would produce the
        same single segment: this case has its own turn-level bookkeeping (one
        failure-streak update, one ``batch_signature`` repetition check) that the
        per-call path does not reproduce.
        """
        return len(calls) > 1 and all(cls._is_parallel_safe(c) for c in calls)

    @classmethod
    def _segment_calls(cls, calls) -> list[tuple[bool, list]]:
        """Split a response's calls into contiguous ``(is_parallel, calls)`` segments.

        Contiguity is what makes this safe. Grouping only *adjacent* read-only calls
        preserves every happens-before relation the model asked for: a read before a
        write still runs before it, a read after it still runs after. The reads that
        end up gathered were already adjacent, and therefore already order-independent
        with respect to each other.

        Before this, one write anywhere in a response forced the whole response
        sequential — including the N independent reads that shared it.

        A lone read is emitted as a sequential segment: a one-item ``gather`` buys
        nothing, and the sequential path is the one that collects images and issues
        the session-wide repetition steer.
        """
        segments: list[tuple[bool, list]] = []
        for call in calls:
            parallel = cls._is_parallel_safe(call)
            if segments and segments[-1][0] == parallel:
                segments[-1][1].append(call)
                continue
            segments.append((parallel, [call]))
        return [
            (parallel and len(group) > 1, group) for parallel, group in segments
        ]

    def _record_response(
        self, state: RunState, response, turn: int, duration_ms: float | None = None
    ) -> None:
        """Log the model response and append it to the transcript."""
        event_payload = {
            # Turn attribution. Without it every consumer re-derived turn boundaries
            # positionally (segmenting on the `budget`/`turn_metrics` pair), which is
            # guesswork on any turn whose best-effort budget snapshot was skipped.
            # The invariant this establishes: only an event emitted inside the
            # dynamic extent of `_run_turn`/`_final_submission` carries `turn`, and
            # its value is that turn's number. The rigorous critic verdict does not,
            # because it is emitted between turns and a number there would be a lie.
            "turn": turn,
            "content": response.content,
            "tool_calls": [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in response.tool_calls
            ],
            "usage": response.usage,
            **usage_metadata(response),
            # Present only on a run with a delta consumer: whether this response
            # reached it live, and any stream failure the fallback replaced.
            **(_live_metadata(response) if state.delta_consumer is not None else {}),
        }
        # Gives observability/tracing.py the extent its `llm` spans lacked: they were
        # emitted with start_time == end_time, so every model call in a trace showed
        # as zero duration.
        if duration_ms is not None:
            event_payload["duration_ms"] = duration_ms
        if response.reasoning_content:
            event_payload["reasoning"] = response.reasoning_content
        state.events.append(EventType.MODEL_RESPONSE, event_payload)

        if response.content and response.content.strip():
            state.last_assistant_text = response.content.strip()
        if response.content or response.tool_calls or response.thinking_blocks:
            assistant_msg = Message(
                role=Role.ASSISTANT,
                content=response.content or "",
                tool_calls=list(response.tool_calls) or None,
            )
            # Retain thinking blocks so they can be echoed back next turn
            # (interleaved thinking must survive across tool-call rounds).
            if response.thinking_blocks:
                assistant_msg.metadata["thinking_blocks"] = response.thinking_blocks
            if response.reasoning_content:
                assistant_msg.metadata["reasoning_content"] = response.reasoning_content
            state.context.append(assistant_msg)

        # Tell the model when its own response was cut off at max_tokens, so it
        # doesn't treat a truncated answer (or truncated tool-call args) as final.
        if response.raw.get("finish_reason") == "length":
            state.events.append(EventType.MODEL_RESPONSE, {"truncated": True, "turn": turn})
            # Queued, not appended: a truncated response often carries a partial
            # tool call, so appending here would split the tool_calls/tool-result
            # pair. Delivered at the top of the next turn instead.
            state.steering.queue(TRUNCATION_NOTE)

    async def _run_parallel_batch(self, state: RunState, calls, turn: int) -> None:
        """Run a whole-response read batch concurrently and update stuck detection."""
        executed = await state.runner.run_parallel_reads(calls, turn)
        # Per-call bookkeeping, exactly as a mixed response gets. Reads used to be
        # graded differently here purely because no write shared the response: one
        # aggregate streak update, and no session-wide memo steer at all — so an
        # agent re-reading the same three files every turn was never told, as long
        # as it read them together.
        for call, tool_result in executed:
            self._note_call_outcome(state, call, tool_result, turn, note_repetition=False)
        # Repetition is the one signal that stays response-level here. Consecutive
        # per-call signatures cannot express "this same batch again": A,B,C,A,B,C
        # never repeats consecutively, so the counter resets every call and the
        # commonest stuck pattern in a read-heavy run goes unnoticed.
        state.steering.note_repetition(batch_signature(calls))
        # image_read is parallel-safe, so a batch can carry images. They used to be
        # dropped here: this path only saw result counts, never the results.
        self._surface_images(state, [img for _, result in executed for img in result.images])
        await self._advise_pending(state, turn)

    @staticmethod
    def _surface_images(state: RunState, images: list[str]) -> None:
        """Show tool-returned images to the model as one (portable) user message.

        Appended after every tool result so the assistant's ``tool_calls`` block and
        its results stay contiguous. Dropped by the model layer for non-vision models.
        """
        if not images:
            return
        state.context.append(
            Message(
                role=Role.USER,
                content=f"[{len(images)} image(s) returned by tools]",
                images=images,
            )
        )

    async def _run_calls(self, state: RunState, calls, turn: int) -> AgentResult | None:
        """Run this turn's calls in order, gathering adjacent read-only runs.

        Returns a result only if the run ends here. Ordering across segments is the
        order the model asked for; see ``_segment_calls`` for why that is what makes
        concurrency safe here.
        """
        turn_images: list[str] = []
        for parallel, group in self._segment_calls(calls):
            if parallel:
                for call, tool_result in await state.runner.run_parallel_reads(group, turn):
                    turn_images.extend(tool_result.images)
                    self._note_call_outcome(state, call, tool_result, turn, note_repetition=False)
                continue
            # The whole response's calls travel with the segment: an accepted
            # completion has to answer every call in the assistant message it came
            # from, including those in segments this run will now never reach.
            outcome, deferred = await self._run_group_sequentially(
                state, group, turn, turn_images, response_calls=calls
            )
            if outcome is not None:
                return outcome
            if deferred:
                # The run continues, so the response's images and its repetition
                # signal still count; only the calls after the deferral were closed.
                state.steering.note_repetition(batch_signature(calls))
                self._surface_images(state, turn_images)
                return None

        # Repetition is reported once for the whole response, whatever shape it had.
        # Per-call signatures cannot express "this same response again": a repeated
        # [read_a, read_b, write] yields a, b, w, a, b, w and never repeats
        # consecutively, so the commonest mixed stuck pattern went unseen. For a
        # single-call response batch_signature is exactly call_signature, so nothing
        # changes there.
        state.steering.note_repetition(batch_signature(calls))
        self._surface_images(state, turn_images)
        await self._advise_pending(state, turn)
        return None

    async def _advise(self, state: RunState, kind: str, brief: list[str], turn: int,
                      *, ending: str | None = None) -> bool:
        if state.advisor is None:
            return False

        def unavailable() -> str | None:
            if ending:
                return ending
            if state.steering.deadline_exceeded():
                return "deadline exhausted"
            if turn >= state.config.max_turns or state.steering.final_turn_forced:
                return "turn budget exhausted"
            return None

        delivered = await state.advisor.checkpoint(
            kind, brief, state.steering, state.events, turn,
            env=state.runner.env, unavailable=unavailable)
        # A dependency can finish cancellation cleanup by returning a late answer.
        # It must not swallow the user's stop and allow the loop to continue.
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        return delivered

    async def _advise_pending(self, state: RunState, turn: int) -> None:
        if state.advisor_plan:
            brief, state.advisor_plan = state.advisor_plan, ""
            await self._advise(state, "plan-ready", [brief], turn)
        if state.advisor_pending:
            state.advisor_pending = False
            await self._advise(state, "repeated-failure", state.advisor_failures, turn)

    def _note_call_outcome(
        self, state: RunState, call, tool_result, turn: int, note_repetition: bool = True
    ) -> None:
        """Per-call bookkeeping, shared by every path a tool result can arrive on.

        Shared deliberately: the concurrent path used to skip all of this, so a
        gathered read never contributed to the failure streak and never triggered the
        session-wide repetition steer.

        Repetition is the one signal not reported here in practice: both callers pass
        ``note_repetition=False`` and report once per *response* instead, because a
        repeated multi-call response never repeats consecutively call-by-call. The
        parameter stays for a caller with a single call and no response context.
        """
        steered = state.steering.record_failure_streak(
            had_error=tool_result.is_error,
            had_success=not tool_result.is_error,
            events=state.events,
            turn=turn,
            failure=_failure_line(call, tool_result) if tool_result.is_error else None,
        )
        if state.advisor is not None:
            if not tool_result.is_error and (
                (call.name == "todo" and call.arguments.get("todos"))
                or (call.name == "update_goal" and call.arguments.get("plan"))
            ) and not state.advisor_plan:
                state.advisor_plan = str(tool_result.content or "")[:MAX_BRIEF_CHARS]
            if tool_result.is_error:
                first = (str(tool_result.content or "").strip().splitlines() or [""])[0]
                failure = f"{call.name} {str(call.arguments)[:200]}\nError: {first[:200]}"
                state.advisor_failures = [*state.advisor_failures, failure][-5:]
            # Consulted after the step, never mid-step: the advice joins the
            # same between-turn queue as the steering nudge.
            state.advisor_pending = state.advisor_pending or steered
        state.steering.note_progress()  # progress made; reset completion-retry counter

        signature = call_signature(call)
        if note_repetition:
            state.steering.note_repetition(signature)
        # Session-wide (not just consecutive) repetition: the same call
        # coming back many turns later is the more common waste pattern.
        steer = state.memo.steer_note(call, signature, state.memo.count_for(signature))
        if steer:
            state.steering.queue(steer)

    async def _run_group_sequentially(
        self, state: RunState, calls, turn: int, turn_images: list[str], response_calls=None
    ) -> tuple[AgentResult | None, bool]:
        """Run one segment. Return the result, and whether advice deferred completion.

        ``response_calls`` is the full set of calls from the assistant message this
        segment belongs to, used to close the transcript when completion is
        accepted or deferred. Defaults to this segment's calls for callers with no wider context.
        """
        for call in calls:
            if call.name == state.terminal.tool_name:
                await self._advise_pending(state, turn)
                if await self._advise(state, "candidate-ready", candidate_brief(call), turn):
                    state.answer_open_calls(
                        response_calls or calls, None,
                        reason="Completion deferred: weigh the advisor note, then submit again.")
                    return None, True
                decision = await state.terminal.attempt(call, turn=turn)
                if decision.accepted:
                    # Close the response's tool_calls block before returning: the
                    # accepted call and any siblings this run will now never reach
                    # would otherwise sit unanswered in the transcript this result
                    # carries. See RunState.answer_open_calls.
                    state.answer_open_calls(
                        response_calls or calls,
                        call,
                        terminal_name=state.terminal.tool_name,
                    )
                    # Only now may the strategy's USER-role notes land — before
                    # this they would sit between the assistant's tool_calls and
                    # the results answering them. See CompletionGate._defer for
                    # the default strategy's implementation.
                    state.terminal.flush_notes()
                    if state.emit_session_events:
                        state.events.append(
                            EventType.SESSION_END, {"success": True, "turns": turn}
                        )
                    return state.result(True, decision.summary, turn, output=decision.output), False
                if decision.failure:
                    state.answer_open_calls(
                        response_calls or calls, None, reason="Not executed: the run ended here."
                    )
                    return self._output_failed(state, decision, turn), False
                state.steering.note_completion_rejection()
                continue

            if TOOL_ARG_PARSE_ERROR_KEY in call.arguments:
                state.context.append(
                    state.runner.error_message(call, call.arguments[TOOL_ARG_PARSE_ERROR_KEY])
                )
                continue

            screened, message = await state.runner.screen(call, turn)
            if screened is None:
                state.context.append(message)
                continue
            call = screened

            tool_result = await state.runner.run_one(call, turn)
            turn_images.extend(tool_result.images)
            self._note_call_outcome(state, call, tool_result, turn, note_repetition=False)
            if state.runner.ended_by is not None:
                return await self._ended_by_tool(
                    state, response_calls or calls, tool_result, turn), False
        return None, False

    async def _ended_by_tool(self, state: RunState, calls, tool_result, turn: int) -> AgentResult:
        """End the run on a result that is its outcome (``ToolResult.ends_turn``).

        A normal finish without the completion gate, which could only reject what the
        tool already accepted: the response's later calls are answered as not run, the
        processes the run started are swept, and no model is called again.
        """
        name = state.runner.ended_by
        state.answer_open_calls(calls, None, terminal_name=name)
        if state.config.enable_side_effect_sweep:
            await state.ledger.sweep(state.runner.env)
            state.events.append(EventType.SIDE_EFFECTS, state.ledger.summary())
        if state.emit_session_events:
            state.events.append(
                EventType.SESSION_END, {"success": True, "turns": turn, "via": name})
        return state.result(True, tool_result.content, turn, ended_by=name)

    @staticmethod
    def _scrub(response) -> None:
        """Redact secret-shaped ``remember`` text before the event log or transcript sees it."""
        if any(call.name == "remember" for call in response.tool_calls or ()):
            from garuda.context.notes import scrub_response

            scrub_response(response)

    def _output_failed(self, state: RunState, decision, turn: int) -> AgentResult:
        """The final output stayed invalid through every repair: fail, with no output."""
        if state.emit_session_events:
            state.events.append(
                EventType.SESSION_END,
                {"success": False, "turns": turn, "reason": decision.failure},
            )
        return state.result(False, decision.summary, turn, error_code=decision.failure)

    def _exhausted(self, state: RunState, turn: int) -> AgentResult:
        """Budget exhausted without an accepted completion.

        Reports the agent's last substantive output rather than a bare "max turns
        exceeded" — after the forced final turn it usually holds the best answer the
        run produced, and discarding it loses work that was actually done.
        """
        reason = state.steering.stop_reason or (
            "deadline" if state.steering.deadline_exceeded() else "max_turns")
        turns = min(turn, state.config.max_turns)
        if state.emit_session_events:
            state.events.append(
                EventType.SESSION_END,
                {
                    "success": False,
                    "reason": reason,
                    "turns": turns,
                    "final_answer_offered": bool(state.last_assistant_text),
                },
            )
        return state.result(
            False,
            state.final_message
            or state.last_assistant_text
            or "Budget exhausted before the task was verified.",
            turns,
        )


def _failure_line(call, tool_result) -> str:
    """``call: error`` on one line, for the escalated failure-streak steer."""
    from garuda.core.action_memo import call_label
    from garuda.core.repeat_guard import error_summary

    return f"{call_label(call, limit=120)}: {error_summary(tool_result.content, limit=160)}"


def _record_system_digest(state, messages) -> None:
    """Record the actual outbound system message's digest when it changes (H.2).

    ``garuda agent prompt`` predicts the *static* prompt; this is what was
    really sent, runtime blocks (environment snapshot, resume content, …)
    included. Only a digest and a length are kept, never the text.
    """
    import hashlib

    system = next((m.content for m in messages if getattr(m.role, "value", m.role) == "system"
                   and isinstance(m.content, str)), None)
    if system is None:
        return
    digest = hashlib.sha256(system.encode("utf-8")).hexdigest()
    if getattr(state, "_system_digest", None) == digest:
        return
    state._system_digest = digest
    try:
        state.events.append(EventType.SYSTEM_PROMPT, {
            "digest": digest, "chars": len(system), "kind": "actual",
            "agent_segment": dict(state.agent_segment)})
    except Exception:
        pass
