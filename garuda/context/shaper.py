"""Head/tail truncation of a single tool observation.

The one place a tool result is made to fit. Lossy by construction — the buffer
(``core/buffer.py``) is the lossless alternative and is tried first; this is what
happens when there is no buffer, or when storing to it failed.
"""

from dataclasses import dataclass

# Ceiling on one tool result in the context window, shared by every caller that
# used to redeclare the literal, so the cap can be reasoned about in one place.
#
# 16 KiB (was 30 KiB). Measured over 3,516 tool results in 443 agent steps: p50
# 659 chars, p90 5,950, p99 23,423. Only ~2.4% of results exceed 16k, but the top
# 5% hold 41% of all result chars, and the largest are whole-file reads (`cat` of
# whole files is 26% of all chars and 40% of the top-5% chars). Every result
# stays in the window and is re-sent on each later call, so those few dominate.
# Above the ceiling the full body is spilled to the session buffer (lossless) with
# a head+tail preview, so lowering it costs a ranged read-back at worst. Below
# ~8k the measured read-back rate eats most of the saving; 16k keeps an ordinary
# ~300-line source window inline. Explicit read_file windows get twice this (see
# ToolRunner._shape_or_buffer).
DEFAULT_MAX_OUTPUT_BYTES = 16_384

# Errors are truncated tail-heavy on purpose: a traceback's exception line, a
# compiler's error summary, and pytest's failure block are all at the *end* of the
# output, so an even split throws away the half that says what went wrong.
ERROR_HEAD_FRACTION = 0.3


@dataclass(frozen=True)
class ObservationShape:
    content: str
    omitted_bytes: int


def shape_observation(
    text: str, max_bytes: int, is_error: bool = False, head_fraction: float | None = None
) -> str:
    return shape_observation_evidence(text, max_bytes, is_error, head_fraction).content


def shape_observation_evidence(
    text: str, max_bytes: int, is_error: bool = False, head_fraction: float | None = None
) -> ObservationShape:
    if not text:
        return ObservationShape("(command failed with no output)" if is_error else "(no output)", 0)
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return ObservationShape(text, 0)
    if head_fraction is None:
        head_fraction = ERROR_HEAD_FRACTION if is_error else 0.5
    head_bytes = max(0, min(max_bytes, int(max_bytes * head_fraction)))
    tail_bytes = max_bytes - head_bytes
    head = encoded[:head_bytes].decode("utf-8", errors="ignore")
    tail = encoded[-tail_bytes:].decode("utf-8", errors="ignore") if tail_bytes else ""
    omitted = len(encoded) - len(head.encode("utf-8")) - len(tail.encode("utf-8"))
    return ObservationShape(f"{head}\n\n...[truncated {omitted} bytes]...\n\n{tail}", omitted)
