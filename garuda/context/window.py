"""The context window a run budgets against, and the thresholds that scale with it.

A flat 128k default was wrong in both directions: a 200k Claude window was a
third unused, and a 32k local model overflowed first and leaned on the provider
rejecting the prompt plus ``force_compact``. When the agent definition does not
set ``context.max_tokens``, the window comes from the model's own metadata
(litellm's ``max_input_tokens``) and falls back to 128k when that is unknown.
An explicit value always wins and is never clamped.

A derived window is capped at ``MAX_DERIVED_WINDOW`` and never raised: a model
whose table entry says 4k is budgeted at 4k, because budgeting above the real
window only moves the overflow to the provider. The cap is a cost decision, not a capability one: cache reads make a long
context cheap to carry, but compaction only starts paying for itself somewhere
past 150k tokens, and a 1M window that is never compacted carries every token
of a long run on every call. Set ``context.max_tokens`` to go above it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DEFAULT_CONTEXT_TOKENS = 128_000
MAX_DERIVED_WINDOW = 200_000

# Where a window came from, as reported on the run's budget events.
SOURCE_CONFIG = "config"
SOURCE_MODEL = "model"
SOURCE_DEFAULT = "default"

# Summarize when free prompt tokens fall below this share of the prompt
# capacity. 0.07 keeps today's 128k behaviour (8k free of a 110k capacity is
# 7.3%) and scales it: about 12.7k free on a 200k window, about 1.1k on 32k.
# Summarization is a late guard on purpose; pruning old tool output at 75% of
# capacity comes first and costs no model call.
SUMMARIZE_FREE_FRACTION = 0.07
# Never let the derived threshold sit so close to the wall that one tool result
# overflows, nor so far from it that a small window summarizes before pruning.
SUMMARIZE_FREE_FLOOR = 2_000
SUMMARIZE_FREE_CEILING_FRACTION = 0.25
# An explicit threshold is the user's choice, but one at or above the prompt
# capacity means "free is always below it": the summarizing condenser would run
# on every turn. Above half the capacity it is clamped (the manager logs it).
SUMMARIZE_EXPLICIT_CEILING_FRACTION = 0.5


@dataclass(frozen=True)
class ContextWindow:
    tokens: int
    source: str


def _model_window(model_name: str) -> int | None:
    """``max_input_tokens`` from litellm's model table, or None when unknown."""
    if not model_name:
        return None
    try:
        import litellm
    except Exception:  # pragma: no cover - litellm is a hard dependency
        return None
    candidates = [model_name]
    # OpenRouter ids wrap a provider id litellm often knows on its own.
    if model_name.startswith("openrouter/"):
        candidates.append(model_name.removeprefix("openrouter/"))
    # An unknown name makes litellm print its provider list to stdout, which
    # corrupts any command whose stdout is machine-read (--json output).
    quiet = getattr(litellm, "suppress_debug_info", False)
    litellm.suppress_debug_info = True
    try:
        for name in candidates:
            try:
                info = litellm.get_model_info(name)
            except Exception:
                continue
            value = info.get("max_input_tokens") if isinstance(info, dict) else None
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
    finally:
        litellm.suppress_debug_info = quiet
    return None


def resolve_context_window(configured: int | None, model_name: str | None) -> ContextWindow:
    """The window to budget against, and where it came from."""
    if configured is not None and configured > 0:
        return ContextWindow(int(configured), SOURCE_CONFIG)
    derived = _model_window(model_name or "")
    if derived is None:
        return ContextWindow(DEFAULT_CONTEXT_TOKENS, SOURCE_DEFAULT)
    # Capped, never raised: budgeting above the model's real window overflows.
    clamped = min(MAX_DERIVED_WINDOW, derived)
    if clamped != derived:
        logger.debug("Context window for %s: model reports %d, capped at %d",
                     model_name, derived, clamped)
    return ContextWindow(clamped, SOURCE_MODEL)


def derived_reserve(window: ContextWindow, reserved: int, margin: int) -> int:
    """The output reserve, kept from eating a derived window.

    The default 16k reserve is a quarter of nothing on 200k and half of a 32k
    window. For a window the user did not choose, keep at least half of it for
    the prompt; an explicit window is the user's arithmetic and is left alone
    (agent compilation already refuses a reserve that does not fit it).

    The reserve is also the ceiling on what is requested: when it is below an
    explicit ``model.max_output_tokens``, ``ContextManager.output_ceiling``
    clamps the request to it, so prompt plus output never exceed the window.
    """
    if window.source == SOURCE_CONFIG:
        return reserved
    return max(0, min(reserved, window.tokens // 2 - margin))


def summarize_free_threshold(configured: int | None, capacity: int) -> int:
    """Free tokens below which the condenser may summarize.

    An explicit ``context.summarize_when_free_below_tokens`` is used as is up to
    half the prompt capacity and clamped there. It can only be checked against
    the real window now, and a value at or above the capacity would summarize
    on every turn. Otherwise the threshold is a fraction of the prompt capacity,
    so it scales with the window.
    """
    if configured is not None:
        return max(0, min(int(configured), explicit_summarize_ceiling(capacity)))
    scaled = max(SUMMARIZE_FREE_FLOOR, round(capacity * SUMMARIZE_FREE_FRACTION))
    return min(scaled, int(capacity * SUMMARIZE_FREE_CEILING_FRACTION))


def explicit_summarize_ceiling(capacity: int) -> int:
    """The largest explicit summarize threshold a prompt capacity allows."""
    return int(capacity * SUMMARIZE_EXPLICIT_CEILING_FRACTION)
