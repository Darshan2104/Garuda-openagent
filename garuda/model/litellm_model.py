import asyncio
import email.utils
import inspect
import json
import logging
import math
import random
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack

import litellm

from garuda.model.governor import get_governor, provider_of
from garuda.model.protocol import (
    ContextOverflowError,
    ModelResponse,
    StreamDelta,
    estimate_tools_tokens,
)
from garuda.model.tool_calls import (  # noqa: F401  (re-exported for callers and tests)
    TOOL_ARG_PARSE_ERROR_KEY,
    _merge_slot,
    _merge_tool_fragment,
    _ordered_slots,
    _parse_tool_calls,
)
from garuda.model.usage import attach_usage, is_definite_rejection, sum_usage, usage_attempt
from garuda.types import Message, Role, ToolCall

logger = logging.getLogger(__name__)


# How long a stream keeps its provider slot while ``aclose`` runs.
_STREAM_CLOSE_GRACE = 5.0
# litellm providers that deliver a tool-level ``cache_control`` (checked against
# litellm 1.87's request transforms): the Anthropic-format configs keep it
# (anthropic, bedrock invoke, vertex_ai, azure_ai) and bedrock converse turns it
# into a ``cachePoint`` tool block.
_TOOL_CACHE_PROVIDERS = frozenset({"anthropic", "bedrock", "vertex_ai", "azure_ai"})
# Closes that outlived the grace period; referenced until they finish.
_background_closes: set[asyncio.Task] = set()


def _finish_background_close(task: asyncio.Task) -> None:
    _background_closes.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("Provider stream close failed after release: %r", task.exception())


async def _close_provider_stream(close) -> None:
    """Close a provider stream before its slot is released, within a grace period.

    The close settles through repeated caller cancellation so the slot is held
    until cleanup finishes. A close that outlives ``_STREAM_CLOSE_GRACE`` keeps
    running in the background so a hung provider cannot starve the slot.
    """
    closing = asyncio.create_task(close())
    cancelled: asyncio.CancelledError | None = None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _STREAM_CLOSE_GRACE
    while not closing.done() and (remaining := deadline - loop.time()) > 0:
        try:
            await asyncio.wait({closing}, timeout=remaining)
        except asyncio.CancelledError as exc:
            cancelled = cancelled or exc
    if not closing.done():
        logger.warning("Provider stream close exceeded %.1fs; releasing its slot", _STREAM_CLOSE_GRACE)
        _background_closes.add(closing)
        closing.add_done_callback(_finish_background_close)
    elif cancelled is None:
        closing.result()
        return
    if cancelled is not None:
        if closing.done() and not closing.cancelled() and (exc := closing.exception()) is not None:
            raise cancelled from exc
        raise cancelled


# Exception classes that are always transient and worth retrying.
_RETRYABLE_EXCEPTION_TYPES = (
    litellm.RateLimitError,
    litellm.APIConnectionError,
    litellm.InternalServerError,
    litellm.ServiceUnavailableError,
    litellm.Timeout,
)

# HTTP statuses that are transient even when litellm maps them to a generic
# APIError (e.g. Cloudflare 520–524, overloaded 529). 4xx like 400/401/403/404
# and ContextWindowExceeded are deliberately excluded — retrying them is futile.
_RETRYABLE_STATUS_CODES = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529})

# Upper bound on any single backoff/Retry-After sleep.
_MAX_RETRY_SLEEP = 60.0
# Response statuses that end a stream; ``in_progress``/``queued`` do not.
_TERMINAL_STATUSES = frozenset({"completed", "incomplete", "failed", "cancelled"})


def _is_retryable(exc: Exception) -> bool:
    """True if the exception is a transient failure worth retrying."""
    if isinstance(exc, _RETRYABLE_EXCEPTION_TYPES):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and status in _RETRYABLE_STATUS_CODES


def _retry_after_seconds(exc: Exception) -> float | None:
    """Extract a server-provided Retry-After (seconds or HTTP-date), capped."""
    val = getattr(exc, "retry_after", None)
    if isinstance(val, (int, float)) and val > 0:
        return min(float(val), _MAX_RETRY_SLEEP)
    headers = getattr(getattr(exc, "response", None), "headers", None)
    raw = None
    if headers is not None:
        try:
            raw = headers.get("retry-after") or headers.get("Retry-After")
        except Exception:
            raw = None
    if raw is None:
        return None
    try:
        return min(float(raw), _MAX_RETRY_SLEEP)
    except (TypeError, ValueError):
        try:
            when = email.utils.parsedate_to_datetime(str(raw))
            secs = when.timestamp() - time.time()
            return min(secs, _MAX_RETRY_SLEEP) if secs > 0 else None
        except Exception:
            return None


def _serialize_tool_calls(tool_calls: list[ToolCall]) -> list[dict]:
    return [
        {
            "id": call.id,
            "type": "function",
            "function": {
                "name": call.name,
                "arguments": json.dumps(call.arguments),
            },
        }
        for call in tool_calls
    ]


def _normalize_thinking_blocks(blocks) -> list[dict] | None:
    """Coerce litellm thinking blocks (pydantic models or dicts) into plain dicts.

    Plain dicts are JSON-serializable (for events/sessions) and can be echoed back
    verbatim on the next request to preserve interleaved thinking.
    """
    if not blocks:
        return None
    normalized: list[dict] = []
    for block in blocks:
        if isinstance(block, dict):
            normalized.append(block)
        elif hasattr(block, "model_dump"):
            normalized.append(block.model_dump(exclude_none=True))
        elif hasattr(block, "__dict__"):
            normalized.append({k: v for k, v in vars(block).items() if v is not None})
    return normalized or None


def _with_images(content: str, images: list[str]) -> list[dict]:
    """Build a content-block list: the text plus one image_url block per image."""
    blocks: list[dict] = [{"type": "text", "text": content or ""}]
    for uri in images:
        blocks.append({"type": "image_url", "image_url": {"url": uri}})
    return blocks


def _message_to_litellm(
    message: Message,
    include_thinking: bool = False,
    include_images: bool = False,
    include_reasoning: bool = False,
) -> dict:
    # A message carrying images renders as a multimodal content-block list (user
    # role only — portable across OpenAI/Anthropic; tool-role images aren't).
    if include_images and message.images and message.role in (Role.USER, Role.SYSTEM):
        return {"role": message.role.value, "content": _with_images(message.content, message.images)}
    if message.role == Role.ASSISTANT:
        payload: dict = {"role": "assistant", "content": message.content or None}
        if message.tool_calls:
            payload["tool_calls"] = _serialize_tool_calls(message.tool_calls)
        # Echo back the provider's thinking blocks so interleaved thinking is
        # preserved across tool-call turns (required by Anthropic when a prior
        # assistant turn produced thinking + tool_use). Only for providers that
        # accept them on the way back in — others don't need/allow it.
        if include_thinking:
            blocks = message.metadata.get("thinking_blocks")
            if blocks:
                payload["thinking_blocks"] = blocks
        # Providers outside the Anthropic thinking-block shape return their chain
        # of thought as flat `reasoning_content`. Without echoing it, a reasoning
        # model re-derives its thinking from nothing every turn: measured on the
        # 2026-07-30 4-task set, 10,770 reasoning tokens were generated, logged
        # and discarded, and two tasks rewrote the same file three times over.
        # It rides in the cached prefix, so carrying it costs ~11% of the fresh
        # input rate. `reasoning_content` is a declared field on litellm's
        # request-side assistant message, so it survives the OpenAI-compatible
        # transform rather than being dropped as an unknown key.
        elif include_reasoning:
            reasoning = message.metadata.get("reasoning_content")
            if reasoning:
                payload["reasoning_content"] = reasoning
        return payload
    if message.role == Role.TOOL:
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id or "",
            "content": message.content,
        }
    return {"role": message.role.value, "content": message.content}


def _stream_deltas_from_chunk(chunk) -> list[StreamDelta]:
    """Translate one litellm streaming chunk into zero or more StreamDeltas."""
    deltas: list[StreamDelta] = []
    choices = getattr(chunk, "choices", None) or []
    choice = choices[0] if choices else None
    delta = getattr(choice, "delta", None)
    if delta is not None:
        content = getattr(delta, "content", None)
        if content:
            deltas.append(StreamDelta(content_delta=content))
        reasoning = getattr(delta, "reasoning_content", None)
        if reasoning:
            deltas.append(StreamDelta(reasoning_delta=reasoning))
        tblocks = _normalize_thinking_blocks(getattr(delta, "thinking_blocks", None))
        if tblocks:
            deltas.append(StreamDelta(thinking_blocks=tblocks))
        for tc in getattr(delta, "tool_calls", None) or []:
            fn = getattr(tc, "function", None)
            deltas.append(
                StreamDelta(
                    tool_call_delta={
                        # Preserve a missing index as None rather than coercing to 0 —
                        # coercion is what merged every index-less call into one slot.
                        "index": getattr(tc, "index", None),
                        "id": getattr(tc, "id", None),
                        "name": getattr(fn, "name", None) if fn is not None else None,
                        "arguments": getattr(fn, "arguments", None) if fn is not None else None,
                    }
                )
            )
    finish_reason = getattr(choice, "finish_reason", None)
    status = getattr(chunk, "status", None)
    if status is None:
        status = getattr(choice, "status", None)
    if finish_reason is not None or status is not None:
        deltas.append(StreamDelta(finish_reason=finish_reason, status=status))
    return deltas


def _field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _provider_cost(response, raw_usage) -> float | None:
    """The cost the provider billed for this call, when it says so.

    Worth reaching for: a public pricing table can be stale or simply wrong for
    a given model, and a confidently wrong cost is worse than none. OpenRouter
    reports `usage.cost`; others expose it through litellm's hidden params.
    """
    for candidate in (
        _field(raw_usage, "cost"),
        _field(raw_usage, "cost_usd"),
        _field(_field(response, "_hidden_params") or {}, "response_cost"),
    ):
        if (isinstance(candidate, (int, float)) and not isinstance(candidate, bool)
                and math.isfinite(candidate) and candidate >= 0):
            return float(candidate)
    return None


def _stream_provider_cost(response_stream) -> float | None:
    """The billed cost from a finished stream's raw chunks.

    LiteLLM rebuilds the final streamed usage from token counts only, dropping
    the provider's ``usage.cost``; the raw chunks it retains still carry it.
    """
    chunks = getattr(response_stream, "chunks", None)
    for chunk in reversed(chunks if isinstance(chunks, list) else []):
        cost = _provider_cost(chunk, _field(chunk, "usage"))
        if cost is not None:
            return cost
    return None


def _extract_usage(response) -> dict[str, int | float]:
    usage: dict[str, int | float] = {}
    raw = _field(response, "usage")
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = _field(raw, name)
        # LiteLLM fills omitted token fields with zero before Garuda sees them.
        # Without wire provenance those zeros are ambiguous; explicit dict zeros
        # remain known, while normalized zeros stay unknown.
        if isinstance(raw, litellm.Usage) and value == 0:
            continue
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            usage[name] = value
    if not usage.get("total_tokens") and {"prompt_tokens", "completion_tokens"} <= usage.keys():
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    for name, value in (
        ("cache_read_tokens", _field(_field(raw, "prompt_tokens_details"), "cached_tokens")),
        ("cache_creation_tokens", _field(raw, "cache_creation_input_tokens")),
    ):
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            usage[name] = value
    cost = _provider_cost(response, raw)
    if cost is not None:
        usage["cost_usd"] = cost
    return usage


def _error_usage(exc: Exception) -> dict:
    response = getattr(exc, "response", None)
    usage = _extract_usage(response)
    if callable(getattr(response, "json", None)):
        try:
            usage.update(_extract_usage(response.json()))
        except (ValueError, TypeError, RuntimeError):
            pass
    usage.update(_extract_usage(exc))
    return usage


class LitellmModel:
    def __init__(
        self,
        model_name: str,
        api_key: str | None = None,
        api_base: str | None = None,
        # Total attempts, not retries on top of one — 5 means five calls, four of
        # them retries. Named for the constructor arg every caller already passes;
        # `_attempt_with_retries` is the one place the distinction matters.
        max_retries: int = 5,
        request_timeout: float = 600.0,
        enable_prompt_caching: bool = True,
        reasoning_effort: str | None = None,
        thinking_budget_tokens: int | None = None,
        preserve_reasoning: bool = False,
    ):
        self._model_name = model_name
        self._api_key = api_key
        self._api_base = api_base
        self._max_retries = max_retries
        self._request_timeout = request_timeout
        self._enable_prompt_caching = enable_prompt_caching
        # Extended-thinking knobs. ``reasoning_effort`` (minimal|low|medium|high)
        # is litellm's cross-provider knob; ``thinking_budget_tokens`` sets an
        # explicit Anthropic thinking budget. Either enables reasoning.
        self._reasoning_effort = reasoning_effort
        self._thinking_budget_tokens = thinking_budget_tokens
        # Echo the model's own prior reasoning back across tool-call turns.
        # Independent of whether *we* asked for reasoning: a model that thinks by
        # default (minimax-m2.5 does) produces it either way. Opt-in — see
        # AgentConfig.preserve_reasoning for the measurement behind the default.
        self._preserve_reasoning = preserve_reasoning
        self._vision_support: bool | None = None
        self._tool_cache_support: bool | None = None

    @classmethod
    def from_config(cls, model_name: str, config, **overrides) -> "LitellmModel":
        """Build a model, pulling reasoning knobs off an AgentConfig when present."""
        params = {
            "reasoning_effort": getattr(config, "reasoning_effort", None),
            "thinking_budget_tokens": getattr(config, "thinking_budget_tokens", None),
            "preserve_reasoning": getattr(config, "preserve_reasoning", True),
        }
        params.update(overrides)
        return cls(model_name=model_name, **params)

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def supports_tool_calling(self) -> bool:
        return True

    def _is_anthropic(self) -> bool:
        name = self._model_name.lower()
        return name.startswith("anthropic/") or "claude" in name

    def _supports_vision(self) -> bool:
        """Whether the model accepts image content blocks (cached)."""
        if self._vision_support is None:
            try:
                self._vision_support = bool(litellm.supports_vision(model=self._model_name))
            except Exception:
                self._vision_support = False
        return self._vision_support

    def _reasoning_enabled(self) -> bool:
        return bool(self._reasoning_effort or self._thinking_budget_tokens)

    def _supports_cache_control(self) -> bool:
        return self._enable_prompt_caching and self._is_anthropic()

    def _apply_cache_control(self, messages: list[dict]) -> list[dict]:
        """Mark Anthropic cache breakpoints on the system prompt and the history.

        * the system message: the stable prefix of the run;
        * the last message of the *previous* request — the newest message before
          the newest assistant turn. That is exactly where the previous call put
          its moving breakpoint, so this call reads it back even when the turn
          appended more content blocks than the provider's 20-block lookback
          (a parallel batch of reads plus nudges and a state card can);
        * the last message: caches the growing conversation for the next call.

        With the tool-schema breakpoint (:meth:`_cache_tools`) that is at most
        four, the provider's limit.
        """

        def mark(payload: dict) -> None:
            content = payload.get("content")
            if isinstance(content, str) and content:
                payload["content"] = [
                    {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
                ]

        def mark_last(upto: int) -> int | None:
            for index in range(upto - 1, -1, -1):
                payload = messages[index]
                if payload.get("content") and payload["role"] != "system":
                    mark(payload)
                    return index
            return None

        if messages and messages[0]["role"] == "system":
            mark(messages[0])
        last = mark_last(len(messages))
        if last is not None:
            previous_turn = next((i for i in range(last - 1, -1, -1)
                                  if messages[i]["role"] == "assistant"), None)
            if previous_turn is not None:
                mark_last(previous_turn)
        return messages

    def _tool_cache_supported(self) -> bool:
        """Whether this route accepts ``cache_control`` on a tool (cached)."""
        if self._tool_cache_support is None:
            try:
                provider = litellm.get_llm_provider(self._model_name)[1]
            except Exception:
                provider = None
            self._tool_cache_support = provider in _TOOL_CACHE_PROVIDERS
        return self._tool_cache_support

    def _cache_tools(self, tools: list[dict]) -> list[dict]:
        """A copy of ``tools`` with a breakpoint on the last schema.

        Tools precede the system prompt in Anthropic's prefix, and the toolset is
        often shared by runs whose system prompts differ (flow steps, retries,
        subagents of one profile). The system breakpoint can only be read back by a
        run with the same system prompt; this one lets those runs share the
        several thousand tokens of schemas. The caller's list is never mutated: it
        is the run's stable schema object.

        Only on routes where litellm 1.87 is known to deliver it (see
        ``_TOOL_CACHE_PROVIDERS``). Elsewhere a name containing "claude" says
        nothing about the backend: ``litellm_proxy/`` forwards the field to
        whatever the proxy fronts, OpenRouter does not document it, and the
        OpenAI-compatible configs strip it anyway. Message breakpoints still
        apply on those routes.
        """
        if not tools or not self._tool_cache_supported():
            return tools
        return [*tools[:-1], {**tools[-1], "cache_control": {"type": "ephemeral"}}]

    def _build_kwargs(
        self,
        messages: list[Message],
        tools: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        """Build the litellm request kwargs shared by ``complete`` and ``stream``.

        This is the single source of truth for message serialization,
        cache-control breakpoints, auth, tool wiring, and sampling params so the
        blocking and streaming paths never drift apart.
        """
        litellm_messages = [
            _message_to_litellm(m, **self._serialization_flags()) for m in messages
        ]
        if self._supports_cache_control():
            litellm_messages = self._apply_cache_control(litellm_messages)
        kwargs: dict = {
            "model": self._model_name,
            "messages": litellm_messages,
            "timeout": self._request_timeout,
            # Garuda owns tool and MCP execution. LiteLLM 1.87+ consumes this
            # integration flag before provider kwargs are built, keeping its
            # separate MCP gateway out of this inference-only transport path.
            "_skip_mcp_handler": True,
        }
        if self._api_key:
            kwargs["api_key"] = self._api_key
        if self._api_base:
            kwargs["api_base"] = self._api_base
        if tools:
            kwargs["tools"] = (self._cache_tools(tools) if self._supports_cache_control()
                               else tools)
            kwargs["tool_choice"] = "auto"
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        self._apply_usage_accounting(kwargs)
        self._apply_reasoning(kwargs)
        return kwargs

    def _apply_usage_accounting(self, kwargs: dict) -> None:
        """Ask OpenRouter to return what the call actually cost.

        Opt-in per request, and free: it adds a `cost` field to the usage block.
        Having the real figure removes any dependence on a public pricing table
        being right about this model — including the cache-read rate, which is
        where estimates go furthest wrong on a cache-heavy agentic run.
        """
        if not self._model_name.startswith("openrouter/"):
            return
        extra_body = kwargs.setdefault("extra_body", {})
        if isinstance(extra_body, dict):
            extra_body.setdefault("usage", {"include": True})

    def _serialization_flags(self) -> dict[str, bool]:
        """How this provider wants messages rendered.

        One source of truth so the request path and the token counter cannot
        disagree about what is in the prompt. Anthropic carries reasoning as
        thinking_blocks; everyone else as flat reasoning_content — exactly one of
        the two applies to a given provider.
        """
        return {
            "include_thinking": self._is_anthropic() and self._reasoning_enabled(),
            "include_reasoning": self._preserve_reasoning and not self._is_anthropic(),
            "include_images": self._supports_vision(),
        }

    def output_token_bounds(self, ceiling: int) -> tuple[int, int]:
        """Output ceiling and minimum that survive provider request building."""
        minimum = 1
        if self._reasoning_enabled() and self._thinking_budget_tokens:
            budget = self._thinking_budget_tokens
            ceiling = budget + 4096 if ceiling <= budget else ceiling
            minimum = budget + 1
        try:
            limit = litellm.get_model_info(self._model_name).get("max_output_tokens")
            if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
                ceiling = min(ceiling, limit)
        except Exception:
            pass  # Unknown model: retain the requested ceiling.
        if ceiling < minimum:
            raise ValueError("model output limit cannot accommodate the thinking budget")
        return ceiling, minimum

    def _apply_reasoning(self, kwargs: dict) -> None:
        """Attach extended-thinking params. ``drop_params`` lets litellm silently
        ignore them on models that don't support reasoning, so the same profile
        works across a reasoning and a non-reasoning model without 400s."""
        if not self._reasoning_enabled():
            return
        if self._thinking_budget_tokens:
            budget = self._thinking_budget_tokens
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
            # Anthropic requires max_tokens > thinking budget; ensure headroom.
            current_max = kwargs.get("max_tokens")
            kwargs["max_tokens"] = self.output_token_bounds(
                budget if current_max is None else current_max)[0]
            # Anthropic rejects temperature != 1 when thinking is on.
            kwargs.pop("temperature", None)
        elif self._reasoning_effort:
            kwargs["reasoning_effort"] = self._reasoning_effort
        kwargs["drop_params"] = True

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ModelResponse:
        kwargs = self._build_kwargs(messages, tools, temperature, max_tokens)

        attempts: list[dict] = []
        response = await self._complete_with_retries(kwargs, attempts)
        try:
            choice = response.choices[0]
            message = choice.message
            content = message.content
            tool_calls = _parse_tool_calls(message.tool_calls or [])
            reasoning_content = getattr(message, "reasoning_content", None)
            thinking_blocks = _normalize_thinking_blocks(getattr(message, "thinking_blocks", None))
        except Exception as exc:
            attempts[-1]["outcome"] = "failed"
            attach_usage(exc, attempts)
            raise

        return ModelResponse(
            content=content,
            tool_calls=tool_calls,
            raw={
                "model": self._model_name,
                "finish_reason": getattr(choice, "finish_reason", None),
                "status": getattr(response, "status", None),
            },
            usage=sum_usage(attempts),
            reasoning_content=reasoning_content,
            thinking_blocks=thinking_blocks,
            attempt_usage=attempts,
        )

    async def _complete_with_retries(
        self, kwargs: dict, attempts: list[dict] | None = None, *, stream_scope: AsyncExitStack | None = None,
    ):
        if attempts is None:
            attempts = []
        try:
            return await self._attempt_with_retries(kwargs, attempts, stream_scope=stream_scope)
        except asyncio.CancelledError as exc:
            attach_usage(exc, list(attempts))
            raise
        except litellm.ContextWindowExceededError as exc:
            # Re-raised as a provider-agnostic type so the loop can recognise the
            # one model failure it can act on — shrink the prompt and try again —
            # without importing litellm. Translated here rather than in `complete`
            # so the streaming path gets it too.
            error = ContextOverflowError(str(exc))
            attach_usage(error, attempts)
            raise error from exc

    async def _attempt_with_retries(
        self, kwargs: dict, attempt_usage: list[dict], *, stream_scope: AsyncExitStack | None,
    ):
        # At least one attempt even if max_retries is 0 (otherwise the loop body
        # never runs and we would `raise None`).
        attempts = max(1, self._max_retries)
        delay = 1.0
        last_exc: Exception | None = None
        governor = get_governor()
        provider = provider_of(self._model_name)
        for attempt in range(1, attempts + 1):
            try:
                # Acquire the slot per attempt so a request sleeping on backoff
                # releases its slot instead of starving the rest of the fleet.
                async with AsyncExitStack() as slot:
                    await slot.enter_async_context(governor.slot(provider))
                    try:
                        response = await litellm.acompletion(**kwargs)
                    except asyncio.CancelledError:
                        attempt_usage.append({**usage_attempt({}, "interrupted"), "rejected": False})
                        raise
                    if stream_scope is not None:
                        # The stream owner releases the slot after iterator cleanup.
                        stream_scope.push_async_callback(slot.pop_all().aclose)
                if not kwargs.get("stream"):
                    attempt_usage.append(usage_attempt(_extract_usage(response), "success"))
                return response
            except Exception as exc:
                attempt_usage.append({**usage_attempt(_error_usage(exc), "failed"),
                                      "rejected": is_definite_rejection(exc)})
                # Non-transient errors (400/401/404, context-window, etc.) fail fast.
                if not _is_retryable(exc):
                    attach_usage(exc, list(attempt_usage))
                    raise
                last_exc = exc
                if attempt == attempts:
                    break
                retry_after = _retry_after_seconds(exc)
                base = retry_after if retry_after is not None else min(delay, _MAX_RETRY_SLEEP)
                # Full-ish jitter so parallel subagents don't retry in lockstep.
                wait = base + random.uniform(0, min(base, 1.0))
                # Reported as attempts, not retries. `max_retries` is used as a
                # total-attempt count (see `attempts` above), so a "retry N/M" line
                # had to pick a denominator for a quantity the loop does not track:
                # it printed `attempts - 1`, which disagreed with the configured
                # number by one and made a log read as though a retry had been
                # skipped. Counting attempts describes exactly what the loop does.
                logger.warning(
                    "Model call failed (%s) on attempt %d/%d; retrying in %.1fs",
                    type(exc).__name__,
                    attempt,
                    attempts,
                    wait,
                )
                await asyncio.sleep(wait)
                delay = min(delay * 2, _MAX_RETRY_SLEEP)
        attach_usage(last_exc, list(attempt_usage))
        raise last_exc  # type: ignore[misc]

    async def stream(
        self,
        messages: list[Message],
        tools: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[StreamDelta]:
        """Yield incremental deltas from a streaming completion.

        Establishing the stream (the initial ``acompletion`` call) is retried via
        the same backoff as ``complete``; once the first byte flows, iteration
        errors are surfaced to the caller rather than retried, since a partial
        response cannot be safely restarted.
        """
        kwargs = self._build_kwargs(messages, tools, temperature, max_tokens)
        kwargs["stream"] = True
        # Ask the provider to emit a final usage chunk so streamed runs still get
        # token/cost accounting (otherwise usage is lost for TUI sessions).
        kwargs["stream_options"] = {"include_usage": True}
        attempts: list[dict] = []
        usage: dict = {}
        terminal = False
        received_anything = False
        recovered_cost = False
        response_stream = None
        try:
            async with AsyncExitStack() as stream_scope:
                response_stream = await self._complete_with_retries(kwargs, attempts, stream_scope=stream_scope)
                close = getattr(response_stream, "aclose", None)
                if close is not None:
                    stream_scope.push_async_callback(_close_provider_stream, close)
                async for chunk in response_stream:
                    # Give consumers earlier attempts before any text can be interrupted.
                    first_chunk_after_retry = not received_anything and bool(attempts)
                    received_anything = True
                    # Usage chunks are cumulative snapshots of this attempt, not deltas.
                    reported = _extract_usage(chunk)
                    usage.update(reported)
                    current = attempts + [usage_attempt(usage, "success")]
                    if reported or first_chunk_after_retry:
                        yield StreamDelta(usage=sum_usage(current), attempt_usage=current)
                    for delta in _stream_deltas_from_chunk(chunk):
                        terminal = terminal or delta.finish_reason is not None or delta.status in _TERMINAL_STATUSES
                        yield delta
                # LiteLLM may synthesize a stop when the provider closed mid-stream.
                if hasattr(response_stream, "received_finish_reason"):
                    terminal = terminal and bool(response_stream.received_finish_reason
                                                 or getattr(response_stream, "intermittent_finish_reason", None))
                if "cost_usd" not in usage and (cost := _stream_provider_cost(response_stream)) is not None:
                    usage["cost_usd"] = cost
                    recovered_cost = True
        except asyncio.CancelledError as exc:
            if response_stream is not None:
                attach_usage(exc, attempts + [{**usage_attempt(usage, "interrupted"), "rejected": False}])
            raise
        except Exception as exc:
            if response_stream is not None:
                usage.update(_error_usage(exc))
                attach_usage(exc, attempts + [{**usage_attempt(usage, "failed"),
                                              "rejected": is_definite_rejection(exc) and not received_anything}])
            raise
        current = attempts + [usage_attempt(usage, "success")]
        # Without a terminal chunk the stream ends without ``done``: a connection
        # closed cleanly mid-answer is incomplete, not an answer.
        yield StreamDelta(done=terminal,
                          usage=sum_usage(current) if recovered_cost or (not usage and attempts) else None,
                          attempt_usage=current)

    async def complete_streaming(
        self,
        messages: list[Message],
        tools: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        on_delta=None,
    ) -> ModelResponse:
        """Consume ``stream`` into a full ModelResponse.

        Invokes the optional ``on_delta(text)`` callback (sync or async) for each
        text chunk, so a caller can render tokens live and still receive the
        assembled response. Accumulation and the one non-streaming fallback are
        ``garuda.model.streaming``'s, shared with the agent loop.
        """
        # Imported here: garuda.model.streaming builds on this module's parsers.
        from garuda.model.streaming import stream_complete

        async def text_only(delta):
            if delta.kind == "text" and on_delta is not None:
                result = on_delta(delta.text)
                if inspect.isawaitable(result):
                    await result

        call = await stream_complete(self, messages, tools, temperature, max_tokens, consumer=text_only)
        return call.response

    def count_tokens(self, messages: list[Message]) -> int:
        return self.count_request_tokens(messages, None)

    def count_request_tokens(
        self, messages: list[Message], tools: list[dict] | None = None
    ) -> int:
        # Serialize exactly as the request path does. Counting a different shape
        # than we send is the undercount the fallback below warns about: once
        # reasoning is echoed back it is part of the prompt, and a counter blind
        # to it lets the window overflow instead of compacting. The same argument
        # applies to `tools`: the schemas ride on every call, so a counter that
        # ignores them is short by a fixed several thousand tokens every turn.
        try:
            return litellm.token_counter(
                model=self._model_name,
                messages=[
                    _message_to_litellm(m, **self._serialization_flags()) for m in messages
                ],
                tools=tools or None,
            )
        except Exception:
            # Content alone undercounts badly: tool-call arguments are often the
            # largest part of a turn (a full-file write_file, a long bash command),
            # and this estimate gates compaction. Undercounting here means the
            # window overflows instead of compacting.
            parts: list[str] = []
            for message in messages:
                if message.content:
                    parts.append(message.content)
                for call in getattr(message, "tool_calls", None) or []:
                    parts.append(getattr(call, "name", "") or "")
                    arguments = getattr(call, "arguments", None)
                    if arguments is not None:
                        parts.append(
                            arguments if isinstance(arguments, str) else json.dumps(
                                arguments, default=str
                            )
                        )
            return sum(len(p) for p in parts) // 4 + estimate_tools_tokens(tools)
