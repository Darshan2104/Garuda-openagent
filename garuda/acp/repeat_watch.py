"""An opt-in watch for a harness turn that repeats one failing tool call (#1206).

The native loop's ``RepeatFailureGuard`` refuses a call that keeps failing the
same way. An ACP harness runs its own tools, so Garuda cannot block them; it
can only notice the repeats after the fact. :class:`RepeatWatch` is fed the raw
``session/update`` dicts of one harness session and reports when one tool call
has failed ``limit`` times in one turn with the same input and the same
outcome, so the adapter can end the turn. It reuses the native guard's
normalisation, digest, time-dependence and may-mutate rules rather than
copying them, and it must never end a turn the native guard would not have
refused. So, as the native guard re-arms its recorded failures:

- a shell wrapper (``bash -lc '<script>'``, as a string or Codex's
  ``[shell, -c|-lc, script]`` list) is read as its script, and every rule
  applies to the script; a command it cannot read is never counted;
- the outcome is only what the update that ends the call reports (its content
  text, else its ``rawOutput``); a call that ends without one is not counted;
- every count starts again after a call that succeeded and may have changed
  something (a shell command that is not side-effect free, an edit, or any
  call of a kind the watch does not count), after any time-dependent call
  (a wait or poll, the network, processes or services, a timeout), whether it
  succeeded or failed, when the window after a detached launch closes, and at
  the start of every turn (:meth:`RepeatWatch.new_turn`). A failed call clears
  nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import time
from collections import OrderedDict
from typing import Any, Callable

from garuda.acp.allow_list import SHELLS, command_of
from garuda.acp.normalize import content_text, normalize_tool_kind
from garuda.core.action_memo import call_label
from garuda.core.repeat_guard import (
    DETACHED_WINDOW_S,
    depends_on_time,
    error_summary,
    launches_detached,
    may_mutate,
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

#: A safety cap on the evidence's call and error text. It is far above the
#: bounds a consumer prints (300): a consumer redacts the whole text first and
#: bounds it afterwards, so a secret is never cut short of its redaction pattern.
_EVIDENCE_CAP = 8_000
_TRAILING_WORD = re.compile(r"\S+\Z")


def _capped(text: str) -> str:
    """``text`` within :data:`_EVIDENCE_CAP`; a cut drops its partial last word.

    A word cut at the cap could be a secret shortened below its redaction
    pattern, so the cut never keeps one.
    """
    if len(text) <= _EVIDENCE_CAP:
        return text
    return _TRAILING_WORD.sub("", text[:_EVIDENCE_CAP]).rstrip()


#: A lone trailing ``&`` (background), not ``&&``.
_BACKGROUND = re.compile(r"(?<!&)&\s*$")
#: The native tool each counted ACP kind stands for.
_NATIVE_TOOL = {"execute": "bash", "read": "read_file", "search": "grep", "edit": "edit"}
_OUTPUT_KEYS = ("exit_code", "exitCode", "stdout", "stderr", "output",
                "aggregated_output", "formatted_output", "error")


#: Kinds whose success never changes what a later identical call would see.
_READ_ONLY_KINDS = ("read", "search")


def _unwrap_shell(command: str) -> str:
    """The script of a ``bash -lc '<script>'`` string; anything else as it is."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return command
    if len(parts) == 3 and os.path.basename(parts[0]) in SHELLS and parts[1] in ("-c", "-lc"):
        return parts[2]
    return command


def _command_text(raw_input: dict) -> str | None:
    """The command an ``execute`` call runs, its shell wrapper removed; ``None`` if unreadable."""
    command = command_of({"rawInput": raw_input})
    if command is None:
        return None
    command = _unwrap_shell(command)
    return command if command.strip() else None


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
    __slots__ = ("kind", "raw_input")

    def __init__(self) -> None:
        self.kind: str | None = None
        self.raw_input: dict | None = None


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

    def new_turn(self) -> None:
        """A turn starts: every count starts again (the issue is a loop inside one turn)."""
        self._counts.clear()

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
        if self._detached_until is not None and self._clock() >= self._detached_until:
            # The detached work's window ended: as native, every failure re-arms.
            self._detached_until = None
            self._counts.clear()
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

        mapped = self._mapped(call, call_id)
        if mapped is not None and self._launches_detached(call, mapped):
            self._detached_until = self._clock() + DETACHED_WINDOW_S

        status = update.get("status")
        if status not in ("completed", "failed"):
            return None
        self._calls.pop(call_id, None)  # judged once
        if call_id in self._denied:
            return None  # it never ran
        if mapped is None:
            # Never counted; a success of any kind but a read or search may have
            # changed something (fail-safe), so every count starts again.
            if status == "completed" and call.kind not in _READ_ONLY_KINDS:
                self._counts.clear()
            return None
        # Only the update that ends the call reports its outcome.
        outcome = content_text(update.get("content"))
        if not outcome.strip():
            outcome = _raw_output_text(update.get("rawOutput"))
        if depends_on_time(mapped, ToolResult(call_id, outcome, is_error=status == "failed")):
            self._counts.clear()  # time passed, or state outside the workspace was probed
            return None
        fingerprint = self._fingerprint(call, mapped)
        if status == "completed":
            if may_mutate(mapped):
                self._counts.clear()
            else:
                self._counts.pop(fingerprint, None)
            return None
        return self._failed(call, call_id, mapped, fingerprint, outcome)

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
                fingerprint: str, outcome: str) -> dict | None:
        if not outcome.strip():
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
                "call": _capped(call_label(mapped, limit=_EVIDENCE_CAP + 1)),
                "count": count,
                "outcome": digest[:16],
                "error": _capped(error_summary(outcome, limit=_EVIDENCE_CAP + 1)),
                "tool_call_id": call_id,
            }
        self._counts[fingerprint] = (digest, count)
        self._counts.move_to_end(fingerprint)
        while len(self._counts) > MAX_FINGERPRINTS:
            self._counts.popitem(last=False)
        return None
