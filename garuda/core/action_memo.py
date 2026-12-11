"""Session-wide memory of tool calls already made.

The loop's existing repeat detector compares each call against the *immediately
preceding* one, so it only catches back-to-back repetition. Most wasted work is
not back-to-back: an agent re-reads the same file, or re-runs the same expensive
command, many turns apart, having forgotten it already has the answer.

Two mechanisms, deliberately separated by safety:

* **Memo** — for tools that cannot change the workspace, return the earlier
  observation instead of executing again. Any mutating call invalidates the
  whole memo, so a cached read can never outlive the state it described. While
  the earlier result is still intact in the live window, the hit is a short
  "unchanged, see above" pointer rather than a second copy of the same bytes.
* **Repetition counter** — for *every* tool, count how often each exact
  signature has been issued across the session and steer the model once a call
  keeps coming back. Mutating calls are never served from cache; re-running them
  may be legitimate, so the intervention is advice, not substitution.

Invalidate-on-mutation rests on an assumption that a background task breaks: that
the tool stream is the only writer. A build or server started with
``bash_background`` keeps writing between calls, so *no* call has to intervene for
a cached read to go stale — polling it with ``task_output`` is enough, and so is
doing nothing at all. While any background task is live, filesystem reads are
therefore executed rather than remembered. The id-keyed buffer reads keep their
cache; they answer from in-process state that a background process cannot reach.
``buffer_list`` is never cached: any spilled result adds a buffer to its answer.

A raw ``bash("make build &")`` is the same hazard with none of the bookkeeping.
Nothing reports when it finishes, so there is no count to decrement and no moment
at which caching is known to be safe again. Detected launches therefore suspend
filesystem memoization for the rest of the session. That is deliberately
pessimistic: the alternative is serving a read that a process nobody is tracking
has already invalidated, and the cost of being wrong is not symmetric.
"""

import json
import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field

from garuda.core.side_effects import is_backgrounding
from garuda.types import ToolCall, ToolResult

logger = logging.getLogger(__name__)

# Read-only tools whose answer comes from the filesystem. Cacheable, but only
# while the tool stream is the *only* thing writing to it — see
# ``background_tasks`` below.
WORKSPACE_READ_TOOLS = frozenset(
    {
        "read_file",
        "grep",
        "glob",
        "ls",
        "read_pdf",
        "read_spreadsheet",
        "image_read",
    }
)

# Read-only tools that answer from in-process state (the output buffer), keyed
# by a ``buffer_id`` whose stored content never changes. Always safe to serve
# from cache. ``buffer_list`` is not one of them: see NON_MUTATING_TOOLS.
BUFFER_READ_TOOLS = frozenset(
    {
        "buffer_grep",
        "buffer_slice",
        "buffer_query",
    }
)

# Tools with no workspace side effects, safe to serve from cache. A superset of
# the loop's PARALLEL_SAFE_TOOLS minus anything whose value is time-dependent.
CACHEABLE_TOOLS = WORKSPACE_READ_TOOLS | BUFFER_READ_TOOLS

# Tools that never touch the workspace and therefore must not invalidate the
# memo when they run (bookkeeping, planning, completion signalling).
NON_MUTATING_TOOLS = CACHEABLE_TOOLS | frozenset(
    {
        "todo",
        "update_goal",
        "task_complete",
        "contract",
        "think",
        "web_search",
        "web_fetch",
        "search_tool",
        "task_output",
        # Never memoized: any oversized result (including a read-only tool's,
        # the completion gate's feedback or an archived context) is spilled to
        # a new buffer without passing through the memo, so a cached listing
        # would go stale (#1019).
        "buffer_list",
    }
)

# Tools that launch background work *and* report when it ends. Their commands are
# excluded from the sticky untracked-writer detection: they have a live count, so
# treating them as permanently volatile would give up caching for the whole
# session over work that finished two turns ago.
_MANAGED_BACKGROUND_TOOLS = frozenset({"bash_background"})

# How many times an identical signature may appear before the model is steered.
REPEAT_STEER_THRESHOLD = 3

REPEAT_STEER_NOTE = (
    "[repetition] You have now issued this exact call {count} times in this session "
    "(first at step {first}): {label}\n"
    "You already have its result — re-running it will not produce new information. "
    "Use what you learned the first time, or change the call so it answers a question "
    "you have not yet answered."
)

CACHE_HIT_SUFFIX = (
    "\n\n[cached] Identical call already made at step {first}; the workspace has not been "
    "modified since, so this is the same result. Avoid re-reading unchanged state."
)


# A memo hit whose first result is still in the live window, unchanged, gets this
# pointer instead of a second copy: serving the cache saves the execution, and
# this saves the tokens. When the earlier result was pruned, summarized or
# rewritten the full content is served again, since "above" would point at nothing.
UNCHANGED_STUB = (
    "[unchanged] Identical {tool} call already made at step {first}{ref}; the workspace "
    "has not been modified since, and that full result is still in the conversation "
    "above. Use it instead of re-reading."
)
# Provider tool-call ids can run to ~1 KB; only short ones are worth quoting.
_MAX_QUOTED_CALL_ID = 64

# A pointer must never outlive its target. The pointer is far below the prune
# size, so the condenser pass that prunes or summarizes away the original also
# rewrites any pointer at it (same pass, so no extra prompt-cache rewrite).
UNCHANGED_PREFIX = "[unchanged] Identical "
_UNCHANGED_LIVE_CLAUSE = (
    "and that full result is still in the conversation above. Use it instead of re-reading."
)
_UNCHANGED_GONE_CLAUSE = (
    "but that result has since been pruned or summarized out of the conversation, so it "
    "is no longer above. Re-run the call if you still need its content."
)
assert _UNCHANGED_LIVE_CLAUSE in UNCHANGED_STUB and UNCHANGED_STUB.startswith(UNCHANGED_PREFIX)


def retire_unchanged_pointer(content: str) -> str:
    """Rewrite an ``[unchanged]`` pointer whose target left the context."""
    if _UNCHANGED_LIVE_CLAUSE in content:
        return content.replace(_UNCHANGED_LIVE_CLAUSE, _UNCHANGED_GONE_CLAUSE)
    return f"{content.rstrip()} {_UNCHANGED_GONE_CLAUSE}"


def call_signature(call: ToolCall) -> str:
    try:
        args = json.dumps(call.arguments, sort_keys=True, default=str)
    except (TypeError, ValueError):
        args = str(call.arguments)
    return f"{call.name}:{args}"


def call_label(call: ToolCall, limit: int = 160) -> str:
    """Short human-readable rendering of a call, for steering messages."""
    args = call.arguments or {}
    for key in ("command", "path", "pattern", "file_path"):
        if isinstance(args.get(key), str):
            text = args[key].strip().replace("\n", " ")
            return f"{call.name}({text[:limit]})"
    try:
        blob = json.dumps(args, sort_keys=True, default=str)
    except (TypeError, ValueError):
        blob = str(args)
    return f"{call.name}({blob[:limit]})"


@dataclass
class _Entry:
    content: str
    is_error: bool
    first_step: int
    artifact_capture: dict | None = None
    # The call whose TOOL message carries this result, and the exact text it
    # carries, so a later hit can check that message is still live and intact.
    tool_call_id: str = ""
    delivered: str | None = None


@dataclass
class ActionMemo:
    """Per-session record of what has already been asked and answered."""

    _entries: dict[str, _Entry] = field(default_factory=dict)
    _counts: dict[str, int] = field(default_factory=dict)
    _first_seen: dict[str, int] = field(default_factory=dict)
    _steered: set[str] = field(default_factory=set)
    step: int = 0
    hits: int = 0
    invalidations: int = 0
    # Background tasks currently running for this session, as reported by the
    # background tools. Non-zero means something outside the tool stream may be
    # writing to the workspace at any moment.
    background_tasks: int = 0
    # A raw `cmd &` was seen. Sticky: nothing reports its exit, so there is no
    # later call that could clear it honestly.
    untracked_writer: bool = False

    @property
    def filesystem_is_volatile(self) -> bool:
        """Something outside the tool stream may be writing to the workspace."""
        return bool(self.background_tasks or self.untracked_writer)

    def observe(self, call: ToolCall) -> tuple[str, int]:
        """Record that ``call`` is about to run. Returns (signature, occurrence)."""
        self.step += 1
        signature = call_signature(call)
        count = self._counts.get(signature, 0) + 1
        self._counts[signature] = count
        self._first_seen.setdefault(signature, self.step)
        return signature, count

    def lookup(self, call: ToolCall, signature: str) -> tuple[str, bool] | None:
        """Compatibility view of a cached observation without its metadata."""
        result = self.lookup_result(call, signature)
        return (result.content, result.is_error) if result is not None else None

    def lookup_result(
        self,
        call: ToolCall,
        signature: str,
        in_context: Callable[[str, str], bool] | None = None,
        *,
        annotate: bool = True,
    ) -> ToolResult | None:
        """Return cached content with its bounded capture evidence, if eligible.

        ``in_context(tool_call_id, content)`` reports whether the earlier result
        is still present, in full, in the live window. When it is, the hit is a
        short pointer to it instead of a second copy of the same bytes.

        ``annotate=False`` serves the cached body verbatim: no pointer, no
        ``[cached]`` note, and the entry is left untouched, because the caller
        (a call nested in a code cell) is a program that cannot read the
        transcript and whose copy never enters it.
        """
        if call.name not in CACHEABLE_TOOLS:
            return None
        if call.name == "read_file" and (call.arguments or {}).get("outline", False) is not False:
            # Re-read through Environment before consulting the digest-only AST cache.
            return None
        if call.name == "buffer_slice" and any(
            key in (call.arguments or {})
            for key in ("child_result_reference", "start_char", "end_char")
        ):
            # Framed reads require exact bytes and metadata. Receipt-aware reads
            # also re-check the current stored bytes on every call.
            return None
        if self.filesystem_is_volatile and call.name in WORKSPACE_READ_TOOLS:
            return None
        entry = self._entries.get(signature)
        if entry is None:
            return None
        self.hits += 1
        metadata = ({"artifact_capture": deepcopy(entry.artifact_capture)}
                    if entry.artifact_capture is not None else {})
        if not annotate:
            return ToolResult(
                tool_call_id=call.id, content=entry.content, is_error=entry.is_error, metadata=metadata,
            )
        delivered = entry.content if entry.delivered is None else entry.delivered
        if in_context is not None and entry.tool_call_id:
            try:
                live = in_context(entry.tool_call_id, delivered)
            except Exception:
                logger.debug("Memo context probe failed", exc_info=True)
                live = False
            if live:
                ref = (f" (call {entry.tool_call_id})"
                       if len(entry.tool_call_id) <= _MAX_QUOTED_CALL_ID else "")
                return ToolResult(
                    tool_call_id=call.id,
                    content=UNCHANGED_STUB.format(tool=call.name, first=entry.first_step, ref=ref),
                    is_error=entry.is_error,
                    metadata=metadata,
                )
        content = entry.content + CACHE_HIT_SUFFIX.format(first=entry.first_step)
        if in_context is not None:
            # This copy becomes the live one: a later repeat can point back at it.
            entry.tool_call_id = call.id
            entry.delivered = content
        return ToolResult(
            tool_call_id=call.id, content=content, is_error=entry.is_error, metadata=metadata,
        )

    def record(
        self,
        call: ToolCall,
        signature: str,
        content: str,
        is_error: bool,
        metadata: dict | None = None,
    ) -> None:
        """Store a result and, if the call mutated anything, drop cached reads."""
        self._note_background(call, metadata)
        from garuda.core.artifact_read_model import validate_descriptor

        capture = validate_descriptor((metadata or {}).get("artifact_capture"))
        if call.name == "read_file" and (call.arguments or {}).get("outline", False) is not False:
            return
        if call.name in WORKSPACE_READ_TOOLS:
            # Not stored at all while a background task runs: storing it now and
            # declining to serve it is the same thing until the task ends, at
            # which point the stale entry would become servable again.
            if not self.filesystem_is_volatile:
                self._entries.setdefault(
                    signature, _Entry(content=content, is_error=is_error, first_step=self.step,
                                      artifact_capture=capture, tool_call_id=call.id or "")
                )
            return
        if call.name in BUFFER_READ_TOOLS:
            if call.name == "buffer_slice" and any(
                key in (call.arguments or {})
                for key in ("child_result_reference", "start_char", "end_char")
            ):
                return
            self._entries.setdefault(
                signature, _Entry(content=content, is_error=is_error, first_step=self.step,
                                  artifact_capture=capture, tool_call_id=call.id or "")
            )
            return
        if call.name not in NON_MUTATING_TOOLS:
            self.invalidate()

    def _note_background(self, call: ToolCall, metadata: dict | None) -> None:
        """Note anything that leaves a writer running behind this call.

        Two sources, because there are two ways to get one. The background tools
        report a live count, and any change to it is a workspace-visible event: a
        launch means writes may start, an exit means whatever it wrote is now
        final and previously cached reads describe a workspace that no longer
        exists. A shell command that backgrounds its own work reports nothing at
        all, so it is detected from the command text — the same detection the
        side-effect ledger uses to decide what to sweep.
        """
        command = (call.arguments or {}).get("command")
        if (
            not self.untracked_writer
            and call.name not in _MANAGED_BACKGROUND_TOOLS
            and isinstance(command, str)
            and is_backgrounding(command)
        ):
            self.untracked_writer = True
            self.invalidate()

        count = (metadata or {}).get("background_tasks")
        if not isinstance(count, int) or isinstance(count, bool):
            return
        count = max(count, 0)
        if count == self.background_tasks:
            return
        self.background_tasks = count
        self.invalidate()

    def count_for(self, signature: str) -> int:
        """How many times this exact signature has been issued this session."""
        return self._counts.get(signature, 0)

    def invalidate(self) -> None:
        """Forget every cached read (the workspace may have changed)."""
        if self._entries:
            self.invalidations += 1
            self._entries.clear()

    def steer_note(self, call: ToolCall, signature: str, count: int) -> str | None:
        """A nudge when a signature keeps recurring — emitted once per signature."""
        if count < REPEAT_STEER_THRESHOLD or signature in self._steered:
            return None
        self._steered.add(signature)
        return REPEAT_STEER_NOTE.format(
            count=count, first=self._first_seen.get(signature, 1), label=call_label(call)
        )

    def stats(self) -> dict[str, int]:
        repeats = sum(count - 1 for count in self._counts.values() if count > 1)
        total = sum(self._counts.values())
        return {
            "distinct_calls": len(self._counts),
            "total_calls": total,
            "repeat_calls": repeats,
            "cache_hits": self.hits,
            "invalidations": self.invalidations,
        }
