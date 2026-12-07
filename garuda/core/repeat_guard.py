"""Escalation for a tool call that keeps failing in exactly the same way.

The loop already nudges on a failure streak (``Steering.record_failure_streak``)
and on a recurring signature (``ActionMemo.steer_note``). Both are advice, and
both are generic: neither names what is failing, and neither ever stops a call.
A small model ignores them. Observed on Terminal-Bench: the agent ran
``ls -la /workspace`` about 25 times across 37 turns, getting ``No such file or
directory`` every time, while the failure-streak nudge fired again and again with
the same text. In another run ``ls -la /app`` failed about 15 times, interleaved
with a working ``ls -la`` — so a *consecutive* detector never fires. A
deterministic failure repeated unchanged cannot succeed, so the turns it spends
are pure waste.

This guard counts failures session-wide, keyed on a *fingerprint* (tool name
plus arguments, compared exactly except that a one-line bash command drops
output-only redirects and extra spaces) together with the *outcome* (a digest of the error
the call produced: exit code and output). It escalates in three steps:

1. **steer** — after ``steer_after`` identical failures, a specific note naming
   the call and its error, saying that further identical attempts will be
   blocked.
2. **block** — once a fingerprint has failed identically ``block_after`` times,
   the next identical call is not executed. It gets an error result saying so,
   with the original error and the turn it first failed at, so the model loses
   nothing by it.
3. **stop** — after ``stop_after`` blocked attempts the run is wound down
   through the ordinary final-turn path (one last turn to commit an answer,
   then the forced final submission), ending with reason ``repeated_failure``.

What deliberately does *not* escalate, so legitimate retries keep working:

* A call whose outcome changes (polling, a flaky network, a service coming up):
  a different error starts the count again from one.
* A call that succeeds: its fingerprint is forgotten. Successful identical reads
  are never blocked — only a recorded failure can be.
* A changed call: a different fingerprint has its own count.
* A changed workspace: any successful call that may have mutated state (a write
  tool, or a shell command not on the side-effect-free allowlist) *re-arms*
  every recorded failure: the next identical attempt runs, because it may now
  behave differently. If it then fails identically again the count carries on
  from where it was, so a write between repeats cannot hide a loop for ever,
  yet a retry after a fix is never refused. A *failed* mutating attempt
  re-arms nothing, or a model alternating a failing ``ls`` with a failing write
  would never be caught.
* Live background work (``bash_background`` or a raw ``cmd &``): blocking is
  suspended, since something outside the tool stream may change the outcome —
  for example a server the agent is waiting for. Steering still applies.
* The terminal tool (``task_complete``) is never counted or blocked; the
  completion gate has its own rejection handling.

Each threshold is configurable (``AgentConfig.repeat_failure_*``, or
``limits.repeat_failure_*`` in an agent definition); ``0`` disables that step.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from garuda.core.action_memo import NON_MUTATING_TOOLS, call_label
from garuda.types import ToolCall, ToolResult

DEFAULT_STEER_AFTER = 3
DEFAULT_BLOCK_AFTER = 4
DEFAULT_STOP_AFTER = 5

REPEAT_FAILURE_NOTE = (
    "[repeated failure] {label} has now failed {count} times with exactly the same "
    "result (first at turn {first_turn}):\n  {error}\n"
    "The failure is deterministic: running the same call again will not change it. "
    "Do not repeat it unchanged. Find out why it fails (check the path or name really "
    "exists, look at where you are with `pwd` and `ls`, re-read the error) and change "
    "the call or the approach.{block}"
)

REPEAT_FAILURE_BLOCK_WARNING = (
    " Further identical attempts will be blocked without being executed."
)

REPEAT_BLOCKED_MESSAGE = (
    "[repeat blocked] Not executed: identical to the call at turn {first_turn}, which has "
    "failed {count} times with the same result:\n"
    "  call: {label}\n  error: {error}\n"
    "Running it again cannot succeed. Change the command or arguments, or inspect why it "
    "fails (a different tool, `pwd`, `ls` of the parent directory) and work from what the "
    "error tells you.{stop}"
)

REPEAT_STOP_WARNING = (
    " Repeating blocked calls will end the run ({remaining} more allowed)."
)

REPEATED_FAILURE_FINAL_NUDGE = (
    "[repeated failure] The run is ending: you kept issuing calls that had already failed "
    "identically and were blocked. This is your FINAL turn. Do not repeat them. Commit the "
    "best answer you have now: write any required output with your best current values, "
    "then call task_complete and state honestly what is verified and what is not."
)

_WS = re.compile(r"\s+")
# The action memo may answer a repeated read with a short pointer to the earlier,
# still-visible result instead of a copy ("[unchanged] Identical <tool> call ...").
# For a failed read that pointer stands for the same failure, not a new outcome.
_MEMO_POINTER = re.compile(r"\A\s*\[unchanged\] Identical ")
_CACHE_SUFFIX = re.compile(r"\n\n\[cached\] Identical call already made.*\Z", re.DOTALL)
_SECTION_HEADER = re.compile(r"^(stdout|stderr):\s*$")
_EXIT_LINE = re.compile(r"^exit_code:\s*(-?\d+)\s*$")
# Redirections that only route or discard output. They change which stream an
# error lands on, never whether the command succeeds or what it touches, so
# `ls /app` and `ls /app 2>&1` are the same attempt.
_HARMLESS_REDIRECT = re.compile(r"(?<!\S)(?:[12]?>&[12]|(?:[12&]?>)\s*/dev/null)(?!\S)")


def _collapse_unquoted_spaces(command: str) -> str:
    """Collapse runs of spaces and tabs between words, leaving quoted text alone."""
    out: list[str] = []
    quote: str | None = None
    escaped = False
    for char in command:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote is not None:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char in " \t":
            if out and out[-1] == " ":
                continue
            char = " "
        out.append(char)
    return "".join(out)


def _strip_redirects(command: str) -> str:
    return _collapse_unquoted_spaces(_HARMLESS_REDIRECT.sub(" ", command)).strip()


def normalise_command(command: str) -> str:
    """The shell command as the fingerprint sees it.

    A one-line command drops output-only redirects (``2>&1``, ``2>/dev/null``) and
    collapses runs of spaces between words outside quotes. A multi-line command
    (a heredoc, an inline script) only loses its outer whitespace: its body is
    content, and a retry that changes only indentation really is a different call.
    """
    text = command.strip()
    if "\n" in text:
        return text
    return _strip_redirects(text)


def fingerprint(call: ToolCall) -> str:
    """Tool name plus arguments, compared exactly except for a bash ``command``.

    Only the shell command is normalised (``normalise_command``). Every other
    argument is compared as sent: for an edit's ``old_string``, a file's
    ``content`` or a code cell, whitespace is meaning, and a retry that changes
    only indentation must not be counted as an identical repeat.
    """
    arguments = dict(call.arguments or {})
    if call.name == "bash" and isinstance(arguments.get("command"), str):
        arguments["command"] = normalise_command(arguments["command"])
    try:
        args = json.dumps(arguments, sort_keys=True, default=str)
    except (TypeError, ValueError):
        args = str(call.arguments)
    return f"{call.name}:{args}"


def _outcome_text(content: Any) -> str:
    text = content if isinstance(content, str) else str(content)
    return _CACHE_SUFFIX.sub("", text)


def outcome_digest(content: Any) -> str:
    """A digest of a result: its exit code and output text, whichever stream it was on.

    Insensitive to whitespace, to the ``stdout:``/``stderr:`` headers (so a ``2>&1``
    variant compares equal) and to the action memo's cache note.
    """
    lines = [line for line in _outcome_text(content).splitlines()
             if not _SECTION_HEADER.match(line.strip())]
    body = _WS.sub(" ", "\n".join(lines)).strip()
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def error_summary(content: Any, limit: int = 240) -> str:
    """The first informative line of an error result, with its exit code if it has one."""
    exit_code = None
    for raw in _outcome_text(content).splitlines():
        line = raw.strip()
        if not line or _SECTION_HEADER.match(line):
            continue
        match = _EXIT_LINE.match(line)
        if match:
            exit_code = match.group(1)
            continue
        prefix = f"(exit {exit_code}) " if exit_code is not None else ""
        return (prefix + line)[:limit]
    return f"exit code {exit_code}" if exit_code is not None else "(no error text)"


def may_mutate(call: ToolCall) -> bool:
    """Whether a call could have changed what a later identical call would see."""
    if call.name in NON_MUTATING_TOOLS:
        return False
    if call.name == "bash":
        command = (call.arguments or {}).get("command")
        if isinstance(command, str):
            from garuda.core.evidence import is_side_effect_free

            try:
                return not is_side_effect_free(_strip_redirects(command))
            except Exception:  # classification is advisory; fail toward "mutating"
                return True
    return True


@dataclass
class _Failure:
    outcome: str
    label: str
    error: str
    first_turn: int
    count: int = 0
    blocked: int = 0
    # Set by a workspace change: the next identical attempt runs once more.
    rearmed: bool = False


@dataclass
class RepeatFailureGuard:
    """Per-run state for repeated identical failures. See the module docstring."""

    steer_after: int = DEFAULT_STEER_AFTER
    block_after: int = DEFAULT_BLOCK_AFTER
    stop_after: int = DEFAULT_STOP_AFTER
    #: Queues a steering note for the top of the next turn (``Steering.queue``).
    queue: Callable[[str], None] | None = None
    #: Records a ``repeated_failure`` event.
    emit: Callable[[dict], None] | None = None
    #: True while background work may change outcomes; blocking is suspended then.
    volatile: Callable[[], bool] | None = None
    #: Tools never counted or blocked (the run's terminal tool).
    exempt: frozenset[str] = frozenset({"task_complete"})
    turn: int = 0
    blocked_total: int = 0
    stop_requested: bool = False
    _failures: dict[str, _Failure] = field(default_factory=dict)

    # -- before execution -----------------------------------------------------

    def check(self, call: ToolCall) -> ToolResult | None:
        """An error result in place of executing ``call``, or None to let it run."""
        if self.block_after <= 0 or call.name in self.exempt:
            return None
        entry = self._failures.get(fingerprint(call))
        if entry is None or entry.count < self.block_after or entry.rearmed:
            return None
        if self.volatile is not None and self.volatile():
            return None
        entry.blocked += 1
        self.blocked_total += 1
        stop = ""
        if self.stop_after > 0:
            remaining = max(0, self.stop_after - self.blocked_total)
            stop = REPEAT_STOP_WARNING.format(remaining=remaining)
        self._event("block", call, entry)
        if self.stop_after > 0 and self.blocked_total >= self.stop_after and not self.stop_requested:
            self.stop_requested = True
            self._event("stop", call, entry)
        return ToolResult(
            tool_call_id=call.id,
            content=REPEAT_BLOCKED_MESSAGE.format(
                first_turn=entry.first_turn, count=entry.count, label=entry.label,
                error=entry.error, stop=stop),
            is_error=True,
            metadata={"repeat_blocked": True},
        )

    # -- after execution ------------------------------------------------------

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """Fold one executed call's outcome into the counts."""
        if call.name in self.exempt or (result.metadata or {}).get("repeat_blocked"):
            return
        key = fingerprint(call)
        if not result.is_error:
            self._failures.pop(key, None)
            if may_mutate(call):
                # The workspace may have changed: every recorded failure gets one
                # more real attempt, and the blocks so far no longer count to a stop.
                for entry in self._failures.values():
                    entry.rearmed = True
                self.blocked_total = 0
            return
        entry = self._failures.get(key)
        if entry is not None and _MEMO_POINTER.match(_outcome_text(result.content)):
            outcome = entry.outcome  # a memo pointer to the same recorded failure
        else:
            outcome = outcome_digest(result.content)
        if entry is None or entry.outcome != outcome:
            entry = _Failure(outcome=outcome, label=call_label(call),
                             error=error_summary(result.content), first_turn=self.turn)
            self._failures[key] = entry
        entry.rearmed = False
        entry.count += 1
        if self.steer_after > 0 and entry.count == self.steer_after:
            warn = REPEAT_FAILURE_BLOCK_WARNING if self.block_after > 0 else ""
            if self.queue is not None:
                self.queue(REPEAT_FAILURE_NOTE.format(
                    label=entry.label, count=entry.count, first_turn=entry.first_turn,
                    error=entry.error, block=warn))
            self._event("steer", call, entry)

    def failure_count(self, call: ToolCall) -> int:
        entry = self._failures.get(fingerprint(call))
        return entry.count if entry is not None else 0

    def _event(self, action: str, call: ToolCall, entry: _Failure) -> None:
        if self.emit is None:
            return
        self.emit({
            "action": action,
            "tool": call.name,
            "label": entry.label,
            "error": entry.error,
            "failures": entry.count,
            "first_turn": entry.first_turn,
            "blocked": entry.blocked,
            "blocked_total": self.blocked_total,
            "fingerprint": hashlib.sha256(fingerprint(call).encode("utf-8")).hexdigest()[:16],
            "turn": self.turn,
        })
