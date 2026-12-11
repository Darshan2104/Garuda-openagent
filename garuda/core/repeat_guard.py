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

What deliberately does *not* escalate, so legitimate retries keep working.
The rule: the guard refuses a call, or counts it toward winding the run down,
only when repeating it cannot change the outcome. Everything else is at most
steered.

* A call whose outcome may depend on time or on state outside the workspace is
  never refused (``depends_on_time``): a wait (``sleep``, ``timeout``, a
  ``while``/``until`` loop), a network client or URL, a process, port or
  service probe (``ps``, ``ss``, ``docker``, ``systemctl`` ...), an inline
  script that sleeps or opens sockets, a call that timed out, and every tool
  that is not known to depend only on the workspace (``task_output``, web,
  debugger, LSP, subagents, unknown MCP tools). For tools it fails closed: one
  not known to depend only on the workspace is never refused. Shell text and
  code are judged by what they run, so a failing ``ls`` or test still is. After
  three identical failures such a call gets a different steer: wait once, with a
  bound, instead of polling turn by turn.
* Recently launched detached work (``nohup``, ``setsid``, ``docker ... -d``,
  ``systemctl start`` ...): for ``DETACHED_WINDOW_S`` seconds of wall-clock after
  the launch no call is refused, since the service may still be coming up.
* Live background work (``bash_background`` or a raw ``cmd &``): blocking is
  suspended, since something outside the tool stream may change the outcome.
  Failures are still counted meanwhile (steered with the wait note, not the
  "will be blocked" one), and when the work ends or the detached window closes
  every recorded failure is re-armed, as after a workspace change below.
* A call whose outcome changes: a different error starts the count again.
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
  would never be caught. The same change also cancels a stop requested earlier
  in the same response.
* Nested calls from one ``code_cell``: a fingerprint counts at most once per
  cell, and a call already counted in the current cell is never refused inside
  it, so a retry loop in one cell cannot trip a refusal by itself.
* Access refusals (``permission_denied``): access can be granted out of band, so
  they are neither counted nor refused.
* The terminal tool (``task_complete``) is never counted or blocked; the
  completion gate has its own rejection handling.

Each threshold is configurable (``AgentConfig.repeat_failure_*``, or
``limits.repeat_failure_*`` in an agent definition); ``0`` disables that step.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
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
    "Nothing it depends on has changed, so running it again unchanged gives the same "
    "result. {advice}{block}"
)

REPEAT_FAILURE_BLOCK_WARNING = (
    " Further identical attempts will be blocked without being executed."
)

# For a call that waits on something outside the workspace (a service, a port, a
# process, a background task). It is never refused, only steered toward one wait.
REPEAT_POLL_NOTE = (
    "[repeated failure] {label} has now failed {count} times with the same result "
    "(first at turn {first_turn}):\n  {error}\n"
    "It checks something that changes over time, so it is not refused, but polling it once "
    "per turn spends a whole turn on each check. Wait once, with a bound: a single command "
    "that retries until it succeeds or a deadline passes (for example "
    "`for i in $(seq 30); do <check> && break; sleep 2; done`), or, for a background task, "
    "one `task_output` call with `wait_seconds` (and `until` for the line you expect). "
    "If it still fails after a generous wait, look for the cause (logs, the process "
    "state, the configuration) instead of checking again."
)

# For a call that does not itself wait on anything, failing while background work
# runs (or soon after a detached launch): that work may still change its result,
# so it is not refused yet, but only one attempt is left once the work ends.
REPEAT_SUSPENDED_NOTE = (
    "[repeated failure] {label} has now failed {count} times with the same result "
    "(first at turn {first_turn}):\n  {error}\n"
    "Background work is still running and may change this, so it is not refused for now. "
    "Instead of retrying each turn, wait for that work once: one `task_output` call with "
    "`wait_seconds` (and `until` for the line you expect). When the work has ended this "
    "call runs once more; if it then fails the same way, identical attempts after that "
    "are refused without being executed."
)

REPEAT_BLOCKED_MESSAGE = (
    "[repeat blocked] Not executed: identical to the call at turn {first_turn}, which has "
    "failed {count} times with the same result:\n"
    "  call: {label}\n  error: {error}\n"
    "Nothing it depends on has changed since, so it would fail the same way again. "
    "{advice}{stop}"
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


# Seconds after a detached launch (a daemon, ``docker ... -d``) during which no call
# is refused: what was launched may still be coming up.
DETACHED_WINDOW_S = 300.0

# Tools whose result depends only on their arguments and the workspace, so an
# identical failure with nothing changed in between is deterministic. Shell-like
# tools are judged by their command text instead (``_SHELL_TEXT``). Anything else
# (task_output, web, debugger, LSP, subagents, MCP tools) may depend on time or
# outside state, and is never refused.
WORKSPACE_ONLY_TOOLS = frozenset({
    "read_file", "write_file", "edit", "multi_edit", "grep", "glob", "ls",
    "read_pdf", "read_spreadsheet", "image_read", "python_codemod",
    "buffer_grep", "buffer_slice", "buffer_query", "buffer_list",
    "todo", "update_goal", "remember", "contract",
})
# Tool -> the argument holding the shell command or code it runs.
_SHELL_TEXT = {"bash": "command", "bash_background": "command", "tmux_exec": "command",
               "code_cell": "code"}

# Programs whose outcome depends on time, the network, or process and service
# state, wherever they appear as a command word.
_TIME_PROGRAMS = frozenset({
    # waits and retry wrappers
    "sleep", "wait", "timeout", "watch", "until", "while", "retry",
    # network clients
    "curl", "wget", "nc", "ncat", "netcat", "telnet", "ping", "ssh", "scp", "sftp",
    "rsync", "ftp", "dig", "nslookup", "host", "http", "https", "grpcurl",
    "openssl", "psql", "mysql", "redis-cli", "mongosh", "mongo",
    # process, port and service probes
    "ps", "pgrep", "pidof", "pkill", "kill", "lsof", "ss", "netstat", "fuser", "jobs",
    "top", "docker", "docker-compose", "podman", "kubectl", "systemctl", "service",
    "supervisorctl", "journalctl", "tmux", "screen",
})
_COMMAND_WORD = re.compile(
    r"(?:^|[;&|(){}`\n]|\$\(|\b(?:do|then|else|sudo|exec|nice|nohup|time|env|xargs)\s)"
    r"\s*(?:[A-Za-z_]\w*=\S*\s+)*(?:\S*/)?([A-Za-z][\w.+-]*)"
)
# Inline code (python -c, a heredoc, a code cell) that waits or talks to the network.
_TIME_CODE = re.compile(
    r"\b(?:time\.sleep|asyncio\.sleep|urlopen|urllib|requests\.|httpx|aiohttp|socket|"
    r"http\.client|time\.time|time\.monotonic)\b|\bhttps?://|\blocalhost\b|\b127\.0\.0\.1\b|\b0\.0\.0\.0\b"
)
_DETACHED = re.compile(
    r"\b(?:nohup|setsid|disown|daemon(?:ize)?)\b"
    r"|\b(?:docker|podman)(?:[ -]compose)?\b[^;&|\n]*\s(?:-d|--detach|up\s+-d)\b"
    r"|\b(?:systemctl|service|supervisorctl)\b[^;&|\n]*\b(?:start|restart|reload)\b"
)
_TIMED_OUT = re.compile(r"\btimed out\b|\btimeout\b.*\bexpired\b", re.IGNORECASE)


def _call_text(call: ToolCall) -> str | None:
    key = _SHELL_TEXT.get(call.name)
    value = (call.arguments or {}).get(key) if key else None
    return value if isinstance(value, str) else None


def depends_on_time(call: ToolCall, result: ToolResult | None = None) -> bool:
    """Whether repeating ``call`` unchanged could give a different result.

    True for a tool not known to depend only on the workspace, for shell text or
    code that waits, loops, reaches the network or probes processes, ports or
    services, and for a call whose result says it timed out. Time-dependent only
    means the call is steered instead of refused.
    """
    if result is not None and _TIMED_OUT.search(_outcome_text(result.content)):
        return True
    if call.name in WORKSPACE_ONLY_TOOLS:
        return False
    text = _call_text(call)
    if text is None:
        return True
    if _TIME_CODE.search(text):
        return True
    return any(m.group(1) in _TIME_PROGRAMS for m in _COMMAND_WORD.finditer(text))


def launches_detached(call: ToolCall) -> bool:
    """Whether the call started work that keeps running after it returns."""
    text = _call_text(call)
    return bool(text and _DETACHED.search(text))


_PATH_MISSING = re.compile(
    r"no such file|does not exist|not found|cannot access|cannot read|cannot open|"
    r"enoent|filenotfounderror|is not a directory|no such directory",
    re.IGNORECASE)
_COMMAND_MISSING = re.compile(
    r"command not found|not recognized as|no module named|modulenotfounderror|"
    r"importerror|unknown command|executable file not found", re.IGNORECASE)
_ACCESS = re.compile(r"permission denied|operation not permitted|eacces|read-only file system",
                     re.IGNORECASE)
_EDIT_TOOLS = frozenset({"edit", "multi_edit", "python_codemod"})


def failure_advice(call: ToolCall, error: str) -> str:
    """What kind of change could make the call succeed, from the tool and its error."""
    if call.name in _EDIT_TOOLS:
        return ("The edit does not match the file as it is now: re-read the current text "
                "of the file and base the edit on exactly what is there, or rewrite the "
                "section another way.")
    if _COMMAND_MISSING.search(error):
        return ("A program or module it needs is not available: check what is installed, "
                "install what is missing, or use a different tool for the job.")
    if _ACCESS.search(error):
        return ("It is not allowed to touch that location: use a location you can write "
                "to, or a different approach.")
    if _PATH_MISSING.search(error):
        return ("Something it names does not exist where it looks: find out what is "
                "really there (search for the name, list what exists) and change the "
                "call to match.")
    return ("Read the error: it says what is wrong. Fix the cause it points at first "
            "(the input, the code, the configuration), change the arguments, or take a "
            "different approach.")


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
    # Its outcome may depend on time or outside state: steered, never refused.
    time_dependent: bool = False
    # The code cell whose nested calls already counted this fingerprint.
    cell: str | None = None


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
    #: Wall-clock source, for the detached-launch window.
    clock: Callable[[], float] = time.monotonic
    turn: int = 0
    blocked_total: int = 0
    stop_requested: bool = False
    _failures: dict[str, _Failure] = field(default_factory=dict)
    _detached_at: float | None = None
    # Set while blocking is suspended; its end re-arms every recorded failure.
    _volatile_seen: bool = False

    # -- before execution -----------------------------------------------------

    def check(self, call: ToolCall, cell: str | None = None) -> ToolResult | None:
        """An error result in place of executing ``call``, or None to let it run.

        ``cell`` is the id of the code cell a nested call runs in, if any.
        """
        if self.block_after <= 0 or call.name in self.exempt:
            return None
        entry = self._failures.get(fingerprint(call))
        if entry is None or entry.count < self.block_after or entry.rearmed:
            return None
        if entry.time_dependent or (cell is not None and entry.cell == cell):
            return None
        if self._settle_volatility():
            return None
        if entry.rearmed:  # the suspension just ended: one more real attempt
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
                error=entry.error, advice=failure_advice(call, entry.error), stop=stop),
            is_error=True,
            metadata={"repeat_blocked": True},
        )

    # -- after execution ------------------------------------------------------

    def observe(self, call: ToolCall, result: ToolResult, cell: str | None = None) -> None:
        """Fold one executed call's outcome into the counts.

        ``cell`` is the id of the code cell a nested call ran in, if any: within
        one cell a fingerprint counts at most once.
        """
        metadata = result.metadata or {}
        if call.name in self.exempt or metadata.get("repeat_blocked"):
            return
        if launches_detached(call):
            self._detached_at = self.clock()
        suspended = self._settle_volatility()
        # Access can be granted out of band; the action memo re-evaluates these on
        # every attempt for the same reason, so they never lead to a refusal.
        if metadata.get("permission_denied") is True:
            return
        key = fingerprint(call)
        if not result.is_error:
            self._failures.pop(key, None)
            if may_mutate(call):
                self._rearm_all()
            return
        entry = self._failures.get(key)
        # "[unchanged] Identical ..." is the action memo's pointer to an earlier,
        # still-visible result (added by PR #991); for a failure it is the same outcome.
        if entry is not None and _MEMO_POINTER.match(_outcome_text(result.content)):
            outcome = entry.outcome  # a memo pointer to the same recorded failure
        else:
            outcome = outcome_digest(result.content)
        if entry is None or entry.outcome != outcome:
            entry = _Failure(outcome=outcome, label=call_label(call),
                             error=error_summary(result.content), first_turn=self.turn)
            self._failures[key] = entry
        elif cell is not None and entry.cell == cell:
            return  # already counted for this cell
        entry.rearmed = False
        entry.cell = cell
        entry.time_dependent = entry.time_dependent or depends_on_time(call, result)
        entry.count += 1
        if self.steer_after > 0 and entry.count == self.steer_after:
            # While background work runs nothing is refused, so the note must
            # not claim nothing has changed or that repeats will be blocked.
            if entry.time_dependent or suspended:
                template = REPEAT_POLL_NOTE if entry.time_dependent else REPEAT_SUSPENDED_NOTE
                note = template.format(
                    label=entry.label, count=entry.count, first_turn=entry.first_turn,
                    error=entry.error)
            else:
                warn = REPEAT_FAILURE_BLOCK_WARNING if self.block_after > 0 else ""
                note = REPEAT_FAILURE_NOTE.format(
                    label=entry.label, count=entry.count, first_turn=entry.first_turn,
                    error=entry.error, advice=failure_advice(call, entry.error), block=warn)
            if self.queue is not None:
                self.queue(note)
            self._event("steer", call, entry)

    def _suspended(self) -> bool:
        """Whether background work or a recent detached launch may change outcomes."""
        if self.volatile is not None and self.volatile():
            return True
        return (self._detached_at is not None
                and self.clock() - self._detached_at < DETACHED_WINDOW_S)

    def _settle_volatility(self) -> bool:
        """Whether blocking is suspended now; re-arm everything when it has just ended.

        The end of background work (or of the detached-launch window) is a
        workspace change the guard sees no call for, so failures counted during
        it each get one more real attempt, as after a successful mutating call.
        """
        if self._suspended():
            self._volatile_seen = True
            return True
        if self._volatile_seen:
            self._volatile_seen = False
            self._rearm_all()
        return False

    def _rearm_all(self) -> None:
        # The workspace may have changed: every recorded failure gets one more
        # real attempt, the blocks so far no longer count to a stop, and a stop
        # requested earlier in this response is cancelled.
        for entry in self._failures.values():
            entry.rearmed = True
        self.blocked_total = 0
        self.stop_requested = False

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
            "time_dependent": entry.time_dependent,
            "fingerprint": hashlib.sha256(fingerprint(call).encode("utf-8")).hexdigest()[:16],
            "turn": self.turn,
        })
