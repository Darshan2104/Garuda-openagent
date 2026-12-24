"""Native-loop roles in an ``orchestrate`` step (#1238): what they need that an ACP role does not.

:mod:`garuda.flows.orchestrate` runs the step; this module holds the native parts.

- **Limits.** The native loop has no silence watchdog, and its own deadline is read
  between turns, so a hung model call would never end. Every native session gets a
  deadline (:func:`limits`, :data:`DEADLINE_SEC` when the step sets none), and
  :func:`start` cancels one still running :data:`STOP_GRACE_SEC` after it.
- **Starting.** A session refused by its configuration (an untrusted or unready
  required MCP server, an unusable model setting) never started: a failed result
  with a ``refusal``, so one agent's configuration fails its task, not the step.
- **The lead's reply** (:class:`LeadReply`). A native lead gets two tools,
  ``submit_tasks`` and ``submit_summary``, whose JSON schemas a provider or a local
  model server can enforce: one tool call is what a small model does dependably,
  while a JSON list inside a text block inside ``task_complete`` is not. The
  submitted values become the same reply text an ACP lead writes, so one parser
  (``_Orchestration.parse_lead``) validates both. An accepted call is final and ends
  the session's turn there (``ToolResult.ends_turn``, #1261): no later call runs, and no
  completion check can reject it. Blocks in the ``task_complete`` summary still work.
- **Notes** (:func:`built_notes`) for an agent that finished without a ``notes`` block.
- **Caches** (:func:`drop_caches`, for every agent since #1250): untracked bytecode and
  tool caches running code leaves in a copy are no part of the task's work.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from garuda.tools.protocol import ToolEffect
from garuda.types import ToolResult

logger = logging.getLogger(__name__)

#: A native session's deadline when the step's ``limits`` set none, in seconds.
DEADLINE_SEC = 3600.0
#: How long past its deadline a native session may take to wind down before it is cancelled.
STOP_GRACE_SEC = 120.0
#: The refusal code of a native session its configuration kept from starting.
START_REFUSED = "flow.orchestrate_session_refused"
#: The same refusal as an owned worker reports it (a worker never reports a flow's code).
WORKER_REFUSED = "config.invalid"
#: How a lead's session may end without ``task_complete`` and still be read as a reply
#: (its one fresh retry applies); any other failure stops the step as an ACP lead's does.
SOFT_ENDS = frozenset({"max_turns", "no_tool_calls", "repeated_failure"})
#: Directories that hold only caches, wherever they are.
CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})


def is_native(plan) -> bool:
    return plan is not None and plan.kind != "acp"


def limits(step_limits):
    """``step_limits`` with a deadline: its own, else :data:`DEADLINE_SEC`."""
    from garuda.flows.engine import StepLimits

    found = step_limits or StepLimits()
    return found if found.deadline_sec else replace(found, deadline_sec=DEADLINE_SEC)


async def start(launcher, launch):
    """The launcher's result for a native session, cancelled when it outlives its
    deadline and failed (never raised) when its configuration kept it from starting."""
    from garuda.context.redact import redact_text
    from garuda.flows.engine import StepResult
    from garuda.model.config import ConfigError

    window = asyncio.timeout(launch.limits.deadline_sec + STOP_GRACE_SEC)
    try:
        if getattr(launch, "require_owned", False):
            # Its worker holds the same window (#1247): cancelled from here, a session that
            # is only late would read as an interrupted flow.
            outcome = await launcher(launch)
            if outcome.refusal is not None and outcome.refusal["code"] == WORKER_REFUSED:
                outcome.refusal = {**outcome.refusal, "code": START_REFUSED}
        else:
            async with window:
                outcome = await launcher(launch)
        if not outcome.success and outcome.native_end and not outcome.error:
            said = " ".join(redact_text(outcome.output)[0].split())[:300]
            outcome.error = f"{outcome.native_end}: {said}" if said else outcome.native_end
        return outcome
    except TimeoutError:
        if not window.expired():
            raise
        return StepResult("", False, "", liveness="deadline",
                          error="the session did not stop at its deadline and was cancelled")
    except ConfigError as exc:
        why = " ".join(redact_text(str(exc))[0].split())[:600]
        return StepResult("", False, "", error=why,
                          refusal={"code": START_REFUSED, "message": refused_message(exc)})


def refused_message(exc: BaseException) -> str:
    from garuda.context.redact import redact_text

    why = " ".join(redact_text(str(exc))[0].split())[:600]
    return f"the native session could not start: {why}"


# --- the lead's reply ----------------------------------------------------------------------


def _block(kind: str, text: str) -> str:
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


class _SubmitTool:
    effect = ToolEffect.READ_ONLY

    def __init__(self, box: "LeadReply"):
        self._box = box

    async def execute(self, arguments: dict, env, ctx) -> ToolResult:
        problem = self._box.submit(self.compose(arguments))
        if problem:
            return ToolResult(tool_call_id="", is_error=True, content=(
                f"Not accepted: {problem}. Call {self.name} again with this corrected."))
        return ToolResult(tool_call_id="", ends_turn=True, content=(
            "Accepted. This decision is final and your turn is over."))


class SubmitTasksTool(_SubmitTool):
    name = "submit_tasks"
    description = ("Give the next round of tasks to your agents. An accepted call ends your turn: "
                   "the agents run then, and you get their notes on your next turn.")

    def __init__(self, box, agents, max_tasks: int, max_inputs: int):
        super().__init__(box)
        self.parameters = {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array", "minItems": 1, "maxItems": max(1, max_tasks),
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description":
                                   "A short new id: lower-case letters, digits and hyphens."},
                            "agent": {"type": "string", "enum": list(agents)},
                            "task": {"type": "string", "description":
                                     "What the agent does. It sees nothing else you know."},
                            "paths": {"type": "array", "items": {"type": "string"},
                                      "description": "The files or folders the task may change; "
                                      "[] for a task that changes none. No two tasks share one."},
                            "inputs": {"type": "array", "items": {"type": "string"},
                                       "maxItems": max_inputs, "description":
                                       "Ids of finished earlier tasks whose notes the agent "
                                       "gets, such as r1-scan; [] for none."},
                        },
                        "required": ["id", "agent", "task", "paths", "inputs"],
                        "additionalProperties": False,
                    },
                },
                "plan": {"type": "string", "description":
                         "Optional: your plan, given back to you on your next turn."},
            },
            "required": ["tasks"],
        }

    def compose(self, arguments: dict) -> str:
        tasks = arguments.get("tasks")
        # A list some models send as its own JSON text is that list.
        text = tasks if isinstance(tasks, str) else json.dumps(tasks, ensure_ascii=False)
        plan = arguments.get("plan")
        head = _block("plan", plan) + "\n" if isinstance(plan, str) and plan.strip() else ""
        return head + _block("tasks", text)


class SubmitSummaryTool(_SubmitTool):
    name = "submit_summary"
    description = ("Finish the whole task with your final answer. An accepted call ends your turn "
                   "and no agent runs after it; Garuda then applies every accepted change.")
    parameters = {"type": "object",
                  "properties": {"summary": {"type": "string", "description":
                                             "What was done, and which tasks failed, if any."}},
                  "required": ["summary"]}

    def compose(self, arguments: dict) -> str:
        summary = arguments.get("summary")
        return _block("summary", summary) if isinstance(summary, str) and summary.strip() else ""


class LeadReply:
    """One native lead session's submitted decision and the tools that take it.

    ``check`` is the step's own validation of a reply (its problem, or None), so a
    refused submission is explained in the session and can be corrected there. The
    first accepted submission is final and ends the turn (#1261); without one, the last
    refused one goes to the step's fresh retry. ``forced`` is a turn that can only end in
    a summary: only ``submit_summary`` is offered and a plain reply is the summary.

    In an owned run (#1247) the tools live in the session's worker: the launch carries
    :meth:`record`, the worker rebuilds them (:meth:`from_record`) and its result says
    whether its text is an accepted or a refused submission (:attr:`state`).
    """

    def __init__(self, check: Callable[[str], str | None], *, agents, max_tasks: int,
                 max_inputs: int, forced: bool, rules: Callable[[], Any] | None = None):
        self._check = check
        self._rules = rules
        self._offer = {"agents": list(agents), "max_tasks": max_tasks,
                       "max_inputs": max_inputs, "forced": forced}
        self.forced = forced
        self.accepted: str | None = None
        self.refused: str | None = None
        self.tools: tuple = (SubmitSummaryTool(self),) if forced else (
            SubmitTasksTool(self, agents, max_tasks, max_inputs), SubmitSummaryTool(self))

    def record(self) -> dict:
        """The tools as plain values, with the rules a submission is checked by now."""
        return {**self._offer, "rules": self._rules().record()}

    @classmethod
    def from_record(cls, value: dict) -> "LeadReply":
        from garuda.flows.orchestrate import ReplyRules

        rules = ReplyRules.from_record(value["rules"])

        def check(reply: str) -> str | None:
            problem = rules.parse(reply)[1]
            return problem[1] if problem is not None else None

        return cls(check, **{key: value[key] for key in (
            "agents", "max_tasks", "max_inputs", "forced")})

    @property
    def state(self) -> str | None:
        return ("accepted" if self.accepted is not None else
                "refused" if self.refused is not None else None)

    def submit(self, reply: str) -> str | None:
        if self.accepted is not None:
            return "your decision was already accepted and is final"
        problem = self._check(reply)
        if problem is None:
            self.accepted = reply
        else:
            self.refused = reply
        return problem

    def settle(self, outcome) -> tuple[Any, bool]:
        """``(outcome, plain)``: the session's result with the submitted reply as its
        output, and whether a plain reply may be read as the summary."""
        if outcome.reply == "accepted":  # an owned worker's (#1247); parsed again as any reply
            self.accepted = outcome.output
        elif outcome.reply == "refused":
            self.refused = outcome.output
        if self.accepted is not None:
            # Decided: how the session wound down afterwards changes nothing.
            return replace(outcome, success=True, output=self.accepted, error="",
                           liveness=None), False
        ended = outcome.success or outcome.native_end in SOFT_ENDS
        if not ended:
            return outcome, False
        if self.refused is not None:
            return replace(outcome, success=True, output=self.refused, error=""), False
        return replace(outcome, success=True, error=""), self.forced and outcome.success


# --- an agent's notes and files --------------------------------------------------------------


def built_notes(summary: str, changed, limit: int) -> str:
    """The notes of a native agent that finished without a ``notes`` block: what it said
    in ``task_complete`` and the files Garuda measured as changed (at most ``limit``
    characters; a longer summary is cut)."""
    listed = list(changed[:50])
    files = ", ".join(listed) or "none"
    if len(changed) > len(listed):
        files += f" (and {len(changed) - len(listed)} more)"
    files = files[:limit // 2]
    tail = f"\nfiles changed (measured by Garuda): {files}"
    head = "status: finished (Garuda built these notes; the agent wrote no notes block)\n" \
           "what the agent said: "
    room = limit - len(head) - len(tail)
    summary = summary.strip()
    if len(summary) > room:
        summary = summary[:room - 6] + " [cut]"
    return head + summary + tail


def _cached(path: str) -> bool:
    return any(part in CACHE_DIRS for part in path.split("/")[:-1])


def tracked_caches(workspace: Path) -> frozenset[str]:
    """The files under a cache directory that the workspace's own Git index tracks: part of
    the project, so a change to one counts like any other (#1250)."""
    from garuda.flows.combine import git

    listed = git(Path(workspace), "ls-files", "-z").stdout.decode("utf-8", "surrogateescape")
    return frozenset(path for path in listed.split("\0") if _cached(path))


def drop_caches(work: Path, base, tracked: frozenset[str] = frozenset()) -> None:
    """Put the untracked files under every cache directory of ``work`` back as ``base``
    holds them, for any agent, on the native loop or not (#1250): new files go, one the
    workspace already had is restored. Only :data:`CACHE_DIRS`, and never a file in
    ``tracked`` (:func:`tracked_caches`), a symlink, or a file or link that is itself named
    like a cache directory: those, and every other stray file, stay for the task's scope
    check. ``work`` is the session's throwaway copy, whose session has ended."""
    from garuda.flows.combine import git

    work = Path(work)
    had = {entry.path: entry.mode for entry in base.snapshot.entries
           if entry.mode and _cached(entry.path)}
    for folder, dirs, files in os.walk(work):
        at = Path(folder)
        if at == work:
            dirs[:] = [name for name in dirs if name != ".git"]
        for name in files:
            path = (at / name).relative_to(work).as_posix()
            if (_cached(path) and path not in had and path not in tracked
                    and not (at / name).is_symlink()):
                (at / name).unlink(missing_ok=True)
    for path, mode in had.items():
        target = work / path
        if (path in tracked or mode == "120000" or target.is_symlink() or target.is_dir()
                or target.parent.resolve() != work.resolve() / Path(path).parent
                or any(p.exists() and not p.is_dir() for p in target.parents)):
            continue  # a link or a replaced folder is a change the scope check reports
        blob = git(Path(base.repo), "cat-file", "blob", f"{base.tree}:{path}").stdout
        runs = mode == "100755"
        if (not target.is_file() or target.read_bytes() != blob
                or bool(target.stat().st_mode & 0o100) != runs):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            target.chmod(0o755 if runs else 0o644)


def drop_python_cache(work: Path) -> None:
    """Remove the bytecode cache folder an MCP server's launch made for this copy in the
    user's Garuda home (:func:`garuda.mcp.launch_files.python_launch_environment`)."""
    from garuda.config.agent_home import global_settings_path

    identity = hashlib.sha256(str(Path(work).resolve()).encode()).hexdigest()
    home = global_settings_path().expanduser().parent.resolve()
    shutil.rmtree(home / "cache" / "mcp-python" / identity, ignore_errors=True)
