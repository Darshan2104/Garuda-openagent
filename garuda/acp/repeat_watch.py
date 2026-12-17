"""An opt-in watch for a harness turn that repeats one failing tool call (#1206).

The native loop's ``RepeatFailureGuard`` refuses a call that keeps failing the
same way. An ACP harness runs its own tools, so Garuda cannot block them; it
can only notice the repeats after the fact. :class:`RepeatWatch` is fed the raw
``session/update`` dicts of one harness session and reports when one tool call
has failed ``limit`` times with the same outcome, so the adapter can end the
turn. It reuses the native guard's normalisation, digest and time-dependence
rules rather than copying them.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from typing import Any, Callable

from garuda.acp.normalize import content_text, normalize_tool_kind
from garuda.core.action_memo import call_label
from garuda.core.repeat_guard import (
    DETACHED_WINDOW_S,
    depends_on_time,
    error_summary,
    launches_detached,
    normalise_command,
    outcome_digest,
)
from garuda.types import ToolCall, ToolResult

# One more than the native guard's DEFAULT_BLOCK_AFTER (4): the attempt the
# native loop would no longer have executed.
DEFAULT_LIMIT = 5

#: Bounds on what is remembered (the oldest is dropped first).
MAX_LIVE_CALLS = 256
MAX_FINGERPRINTS = 256
MAX_DENIED = 256

_EVIDENCE_BOUND = 300
#: A lone trailing ``&`` (background), not ``&&``.
_BACKGROUND = re.compile(r"(?<!&)&\s*$")
#: The native tool each counted ACP kind stands for.
_NATIVE_TOOL = {"execute": "bash", "read": "read_file", "search": "grep", "edit": "edit"}
_OUTPUT_KEYS = ("exit_code", "exitCode", "stdout", "stderr", "output",
                "aggregated_output", "formatted_output", "error")


def _command_text(raw_input: dict) -> str | None:
    command = raw_input.get("command")
    if isinstance(command, list) and command and all(isinstance(p, str) for p in command):
        command = " ".join(command)
    return command if isinstance(command, str) and command.strip() else None


def _raw_output_text(raw_output: Any) -> str:
    if isinstance(raw_output, str):
        return raw_output
    if not isinstance(raw_output, dict):
        return ""
    parts = []
    for key in _OUTPUT_KEYS:
        value = raw_output.get(key)
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            continue
        if key in ("exit_code", "exitCode"):
            parts.append(f"exit_code: {value}")
        elif str(value).strip():
            parts.append(str(value))
    return "\n".join(parts)


class _Call:
    __slots__ = ("kind", "raw_input", "text", "raw_output")

    def __init__(self) -> None:
        self.kind: str | None = None
        self.raw_input: dict | None = None
        self.text = ""
        self.raw_output: Any = None


class RepeatWatch:
    """Counts identical tool calls that failed with the same outcome."""

    def __init__(self, limit: int = DEFAULT_LIMIT,
                 clock: Callable[[], float] = time.monotonic):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 2:
            raise ValueError("the repeat limit must be an int >= 2")
        self.limit = limit
        self._clock = clock
        self._calls: OrderedDict[str, _Call] = OrderedDict()
        #: fingerprint hash -> (outcome digest, count)
        self._counts: OrderedDict[str, tuple[str, int]] = OrderedDict()
        self._denied: OrderedDict[str, None] = OrderedDict()
        self._detached_until: float | None = None

    def denied(self, tool_call_id: str) -> None:
        """Garuda refused this call's permission request: it is never counted."""
        if not isinstance(tool_call_id, str) or not tool_call_id:
            return
        self._denied[tool_call_id] = None
        self._denied.move_to_end(tool_call_id)
        while len(self._denied) > MAX_DENIED:
            self._denied.popitem(last=False)

    def observe(self, update: dict) -> dict | None:
        """Feed one ``session/update`` ``update``; evidence when a call hits the limit."""
        try:
            return self._observe(update)
        except Exception:  # noqa: BLE001 - a watch must never break the turn
            return None

    def _observe(self, update: Any) -> dict | None:
        if not isinstance(update, dict):
            return None
        if update.get("sessionUpdate") not in ("tool_call", "tool_call_update"):
            return None
        call_id = update.get("toolCallId")
        if not isinstance(call_id, str) or not call_id:
            return None
        call = self._calls.get(call_id)
        if call is None:
            call = self._calls[call_id] = _Call()
            while len(self._calls) > MAX_LIVE_CALLS:
                self._calls.popitem(last=False)
        else:
            self._calls.move_to_end(call_id)
        if "kind" in update:
            call.kind = normalize_tool_kind(update.get("kind"))
        raw_input = update.get("rawInput")
        if isinstance(raw_input, dict) and raw_input:
            call.raw_input = raw_input
        text = content_text(update.get("content"))
        if text.strip():
            call.text = text
        if update.get("rawOutput") is not None:
            call.raw_output = update.get("rawOutput")

        mapped = self._mapped(call, call_id)
        if mapped is not None and self._launches_detached(call, mapped):
            self._detached_until = self._clock() + DETACHED_WINDOW_S

        status = update.get("status")
        if status not in ("completed", "failed"):
            return None
        self._calls.pop(call_id, None)  # judged once
        if mapped is None or call_id in self._denied:
            return None
        fingerprint = self._fingerprint(call, mapped)
        if status == "completed":
            self._counts.pop(fingerprint, None)
            return None
        return self._failed(call, call_id, mapped, fingerprint)

    @staticmethod
    def _mapped(call: _Call, call_id: str) -> ToolCall | None:
        """The native call this one stands for; ``None`` when it can never count."""
        tool = _NATIVE_TOOL.get(call.kind or "")
        if tool is None or call.raw_input is None:
            return None
        if tool == "bash":
            command = _command_text(call.raw_input)
            if command is None:
                return None
            return ToolCall(call_id, "bash", {"command": command})
        return ToolCall(call_id, tool, dict(call.raw_input))

    def _launches_detached(self, call: _Call, mapped: ToolCall) -> bool:
        if launches_detached(mapped):
            return True
        if call.kind != "execute":
            return False
        if call.raw_input is not None and call.raw_input.get("run_in_background") is True:
            return True
        return bool(_BACKGROUND.search(str(mapped.arguments.get("command", ""))))

    @staticmethod
    def _fingerprint(call: _Call, mapped: ToolCall) -> str:
        assert call.raw_input is not None
        if call.kind == "execute":
            parts: list[Any] = [call.kind, normalise_command(mapped.arguments["command"])]
            for key in ("cwd", "workdir"):
                value = call.raw_input.get(key)
                parts.append(value if isinstance(value, str) else None)
        else:
            rest = {k: v for k, v in call.raw_input.items() if k != "description"}
            parts = [call.kind, json.dumps(rest, sort_keys=True, default=str)]
        return hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()

    def _failed(self, call: _Call, call_id: str, mapped: ToolCall,
                fingerprint: str) -> dict | None:
        outcome = call.text if call.text.strip() else _raw_output_text(call.raw_output)
        if not outcome.strip():
            return None
        if depends_on_time(mapped, ToolResult(call_id, outcome, is_error=True)):
            return None
        if self._detached_until is not None and self._clock() < self._detached_until:
            return None
        digest = outcome_digest(outcome)
        previous = self._counts.get(fingerprint)
        count = previous[1] + 1 if previous is not None and previous[0] == digest else 1
        if count >= self.limit:
            self._counts.pop(fingerprint, None)
            return {
                "kind": call.kind,
                "call": call_label(mapped)[:_EVIDENCE_BOUND],
                "count": count,
                "outcome": digest[:16],
                "error": error_summary(outcome, limit=_EVIDENCE_BOUND)[:_EVIDENCE_BOUND],
                "tool_call_id": call_id,
            }
        self._counts[fingerprint] = (digest, count)
        self._counts.move_to_end(fingerprint)
        while len(self._counts) > MAX_FINGERPRINTS:
            self._counts.popitem(last=False)
        return None
