"""Run setup and the state a run carries.

Split out of ``core/loop.py``, where this was ~140 lines of preamble followed by
twenty loose locals threaded through helper methods by hand. ``prepare_run`` does
the assembly; ``RunState`` is what the turn loop reads and writes.

Nothing here decides anything about a turn. If a change belongs to *driving* the
loop it goes in ``loop.py``; if it belongs to *setting up* the run, here.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from uuid import uuid4

from garuda.context.manager import ContextManager
from garuda.context.state_card import WorkingState
from garuda.core.action_memo import ActionMemo
from garuda.core.completion import CompletionGate
from garuda.core.events import EventStore, EventType
from garuda.core.metrics import RunMetrics, aggregate_model_metrics, stopwatch
from garuda.core.modes import describe_config
from garuda.core.permissions import PermissionEngine
from garuda.core.side_effects import SideEffectLedger
from garuda.core.steering import Steering
from garuda.core.termination import TaskCompletionStrategy, TerminalStrategy
from garuda.core.tool_runner import ToolRunner
from garuda.plugins.hooks import HookRegistry
from garuda.tools.protocol import EXPLICIT_TOOL_ATTR, Tool, ToolContext, ToolEffect
from garuda.types import (
    DEFAULT_SYSTEM_PROMPT,
    AgentConfig,
    AgentResult,
    Message,
    Role,
)
from garuda.workspace.health import EnvironmentUnavailableError, monitored
from garuda.workspace.paths import workspace_relative
from garuda.workspace.protocol import Environment

logger = logging.getLogger(__name__)


@dataclass
class RunState:
    """Everything one run of the loop needs, assembled once by :func:`prepare_run`."""

    task: str
    config: AgentConfig
    events: EventStore
    context: ContextManager
    tools: list[Tool]
    tool_map: dict[str, Tool]
    runner: ToolRunner
    terminal: TerminalStrategy
    steering: Steering
    memo: ActionMemo
    ledger: SideEffectLedger
    emit_session_events: bool
    # Snapshot of the compiled native execution that owns prompt measurements.
    agent_segment: dict = field(default_factory=dict)
    checkpoint: object | None = None
    # Persists the working state next to the messages. Separate from ``checkpoint``
    # because the transcript is not a superset of it: after a compaction the card is
    # the only remaining record of which files were touched and which checks passed.
    state_checkpoint: object | None = None
    # Single-writer context-pack publisher (P0.9, issue #17). When set, the run
    # compiles `WorkingState` into the session's `current-task.md` + `handoff.md` at
    # the checkpoint/compaction boundaries via `ContextPackManager` — the only
    # production writer of those files. None disables the publish (unit paths
    # that never configured a workspace), never fails the run.
    pack_manager: object | None = None
    pack_source_runtime: str = "native"
    pack_git_evidence: str = ""
    metrics: RunMetrics = field(default_factory=RunMetrics)
    # The tool schemas sent with every model call, built once (see
    # ``build_tools_schema``). Held here so the loop sends the same object each
    # turn and the context budget can cache its cost against it.
    tools_schema: list[dict] = field(default_factory=list)
    #: The turn in progress (1-based); 0 before the first. A delegated child's
    #: turns are bounded by what the parent has left (H.6).
    turn: int = 0
    # The run's deterministic self-knowledge: goal, todos, files touched, checks
    # run, criteria. Re-pinned after compaction and fed to the summarizer as given
    # facts, so the model is not asked to remember what the harness already knows.
    state: WorkingState = field(default_factory=WorkingState)

    # Opt-in receiver of live text/reasoning deltas (``garuda.model.streaming``).
    # None keeps every model call on ``complete()``.
    delta_consumer: object | None = None

    usage_totals: dict[str, int] = field(default_factory=dict)
    final_message: str = ""
    # The last substantive thing the model said. After a forced final turn this
    # usually holds the best answer the run produced, so an exhausted run reports
    # it rather than a bare "max turns exceeded" that discards real work.
    last_assistant_text: str = ""
    # The run's advisor (#385), recent tool failures it is briefed with, and
    # whether a checkpoint fired during the current tool step.
    advisor: object = None
    advisor_failures: list = field(default_factory=list)
    advisor_pending: bool = False
    advisor_plan: str = ""

    def accumulate_usage(self, usage: dict[str, int]) -> None:
        self.metrics.note_usage(usage)
        for key, value in (usage or {}).items():
            if key == "cost_usd":
                # Provider-reported spend: a float, and summed as one. Coercing it to
                # int here would silently round every sub-dollar call to zero.
                self.usage_totals[key] = self.usage_totals.get(key, 0.0) + float(value)
                continue
            self.usage_totals[key] = self.usage_totals.get(key, 0) + int(value)

    def flush_turn_metrics(self) -> None:
        """Append the open turn's metrics event, once.

        Called both from the loop after each turn and from the result builders below,
        because a turn that ends the run builds its result from inside the tool walk
        and that result snapshots the event list. Emitting only from the loop left the
        final turn's metrics out of every consumer reading ``metadata["events"]``.
        """
        record = self.metrics.current
        if record is None or record.emitted:
            return
        record.emitted = True
        self.events.append(EventType.TURN_METRICS, record.to_dict())

    def answer_open_calls(
        self,
        calls: list,
        accepted,
        reason: str | None = None,
        terminal_name: str = "task_complete",
    ) -> None:
        """Close out a response's calls when an accepted terminal call ends the run.

        Providers require every ``tool_calls`` entry to have a matching tool result,
        and an accepted ``task_complete`` used to return straight out of the tool walk
        — leaving its own call unanswered along with any sibling calls the model made
        in the same response, which the run never got to. The transcript that lands in
        ``AgentResult.messages`` was therefore malformed at exactly the point it is
        most likely to be reused: resume it, hand it to a judge, or replay it from a
        checkpoint, and the next provider call is a 400.

        Only fills gaps: calls that already produced a result keep it. ``accepted``
        may be None on the paths that end the run without an accepted completion
        (the final submission turn declining to submit, or its submission being
        rejected), where ``reason`` supplies the text for every open call.
        """
        answered = {
            message.tool_call_id
            for message in self.context.get_messages()
            if message.role == Role.TOOL and message.tool_call_id
        }
        default_reason = reason or (
            f"Not executed: the run ended when {terminal_name} was accepted."
        )
        for call in calls:
            if call.id in answered:
                continue
            content = (
                f"{terminal_name} accepted — the run ended here."
                if accepted is not None
                and (call is accepted or call.id == getattr(accepted, "id", None))
                else default_reason
            )
            self.context.append(
                Message(
                    role=Role.TOOL,
                    content=content,
                    name=call.name,
                    tool_call_id=call.id,
                )
            )

    def result(self, success: bool, final_message: str, turns: int, *, output=None,
               error_code: str | None = None, ended_by: str | None = None) -> AgentResult:
        """Build the AgentResult, surfacing how the run behaved in metadata.

        Repetition, cleanup, and which stated requirements were actually
        established are on the result so a caller can see them without replaying
        the event log. ``ended_by`` names the tool whose result ended the run
        (``ToolResult.ends_turn``): the completion gate validated no output then.
        """
        if self.emit_session_events and self.steering.reminders is not None:
            self.steering.reminders.finish()
        self.flush_turn_metrics()
        metric_summary = self.metrics.summary()
        metric_summary.update(aggregate_model_metrics(self.events.get_all()))
        gate = getattr(self.terminal, "completion_gate", None)
        metadata: dict = {
            "session_id": self.events.session_id,
            "events": self.events.get_all(),
            "usage": dict(self.usage_totals),
            "mode": self.config.mode,
            "metrics": metric_summary,
            "action_memo": self.memo.stats(),
            "side_effects": self.ledger.summary(),
            # Provenance for the session's verification state (B.2): whether the
            # native gate judged the run, and whether an authoritative grader
            # stood behind it. A gate pass alone is a self-check, not verification.
            "completion_gate": {
                "verifier": bool(self.config.enable_verifier),
                "authoritative_grader_verdict": getattr(gate, "authoritative_grader_verdict", None),
                "self_check": getattr(gate, "self_check_status", None),
            },
        }
        contract = self.completion_contract
        if contract is not None:
            metadata["acceptance"] = {
                **contract.stats(),
                "criteria": contract.to_dict()["criteria"],
            }
        if error_code:
            metadata["error_code"] = error_code
        if ended_by:
            metadata["ended_by_tool"] = ended_by
        if self.config.output_schema is not None:
            from garuda.core.child_result import (
                accepted_output_contract,
                declared_output_contract,
            )

            output_contract = (
                accepted_output_contract(self.config.output_schema, output)
                if success and not ended_by
                else declared_output_contract(self.config.output_schema)
            )
            output_contract["agent_name"] = (
                self.config.agent_name or self.agent_segment.get("name")
            )
            if self.config.agent_digest:
                output_contract["agent_digest"] = self.config.agent_digest
            metadata["output_contract"] = output_contract
        return AgentResult(
            success=success,
            final_message=final_message,
            messages=self.context.get_messages(),
            turns=turns,
            metadata=metadata,
            output=output,
        )

    def bare_result(self, success: bool, final_message: str, turns: int) -> AgentResult:
        """Result without run-behaviour metadata, for failures that happened before
        the run produced any: a model error or a dead workspace."""
        if self.emit_session_events and self.steering.reminders is not None:
            self.steering.reminders.finish()
        self.flush_turn_metrics()
        metric_summary = self.metrics.summary()
        metric_summary.update(aggregate_model_metrics(self.events.get_all()))
        metadata = {
            "session_id": self.events.session_id,
            "events": self.events.get_all(),
            "usage": dict(self.usage_totals),
            "mode": self.config.mode,
            # Included even here: how long a run spent before dying on a model
            # error or a dead workspace is exactly what you want to see.
            "metrics": metric_summary,
        }
        if self.config.output_schema is not None:
            from garuda.core.child_result import declared_output_contract

            output_contract = declared_output_contract(self.config.output_schema)
            output_contract["agent_name"] = (
                self.config.agent_name or self.agent_segment.get("name")
            )
            if self.config.agent_digest:
                output_contract["agent_digest"] = self.config.agent_digest
            metadata["output_contract"] = output_contract
        return AgentResult(
            success=success,
            final_message=final_message,
            messages=self.context.get_messages(),
            turns=turns,
            metadata=metadata,
        )

    @property
    def completion_contract(self):
        """The default gate's contract, absent for specialized strategies."""
        gate = getattr(self.terminal, "completion_gate", None)
        return getattr(gate, "contract", None)

    def abort_environment_dead(
        self, exc: EnvironmentUnavailableError, turn: int
    ) -> AgentResult:
        """End the run immediately when the workspace is gone.

        Deliberately reports failure rather than letting the model summarise: a
        run that cannot observe its own workspace has no basis for claiming the
        task succeeded, however much work happened before the environment died.
        """
        logger.error("Aborting run at turn %d: %s", turn, exc)
        self.events.append(
            EventType.ENVIRONMENT_UNAVAILABLE,
            {"turn": turn, "reason": exc.reason, "detail": exc.detail},
        )
        if self.emit_session_events:
            self.events.append(
                EventType.SESSION_END,
                {"success": False, "reason": "environment_unavailable", "detail": exc.reason},
            )
        return self.bare_result(
            False,
            (
                f"Run aborted at turn {turn}: the workspace became unavailable "
                f"({exc.reason}). Work completed before this point could not be verified."
            ),
            turn,
        )

    def save_checkpoint(self) -> None:
        """Persist the conversation so a crash/kill mid-run is still resumable from
        the last completed turn. Best-effort; never breaks the run."""
        if (
            self.checkpoint is None
            and self.state_checkpoint is None
            and self.pack_manager is None
        ):
            return
        try:
            with stopwatch() as elapsed:
                if self.checkpoint is not None:
                    self.checkpoint(self.context.get_messages())
                if self.state_checkpoint is not None:
                    self.state_checkpoint(self.refresh_state().to_dict())
                self._sync_pack()
        except Exception:
            logger.warning("Session checkpoint failed", exc_info=True)
        # Recorded because this write is O(transcript) every turn, so it grows with
        # the run. If it ever shows up against model and tool time, that is the
        # number that justifies replacing it with an append-only delta log.
        record = self.metrics.current
        if record is not None:
            record.checkpoint_ms = round(record.checkpoint_ms + elapsed[0], 3)

    async def compact_if_needed(self, turn: int) -> bool:
        """Compact if the next request would not fit, and re-pin what compaction drops.

        Called twice per turn: once at the top of the loop, and once immediately
        before the model call. The second check is what makes the budget honest —
        steering nudges, re-pinned state and the previous turn's tool results all
        land between the two, so the first check measures a prompt that is never
        the one sent. Cheap when there is nothing to do: the condenser's first gate
        is a compare against an already-anchored gauge.
        """
        with stopwatch() as elapsed:
            summarized = await self.context.maybe_summarize()
        if not summarized:
            return False
        record = self.metrics.current
        if record is not None:
            record.compaction_ms = round(record.compaction_ms + elapsed[0], 3)
        # Turn and duration alone could not distinguish a cheap in-place prune from a
        # full summarize-and-rebuild that cost three model calls and dropped half the
        # history — the two most different things compaction does. The context reports
        # what it did; `or {}` keeps the event's original shape if it reported nothing.
        self.events.append(
            EventType.SUMMARIZATION,
            {
                "turn": turn,
                "duration_ms": elapsed[0],
                **(self.context.last_compaction or {}),
            },
        )
        # Compaction can summarize away the goal and todo list; re-pin them so long
        # tasks keep their north star and don't re-derive their plan (which would
        # waste turns and tokens).
        self.reinject_pinned_state()
        # Re-publish the pack from the preserved WorkingState: recompilation is
        # deterministic, so identical bytes prove compaction preserved the facts.
        try:
            self._sync_pack()
        except Exception:
            logger.warning("Context pack re-sync after compaction failed", exc_info=True)
        return True

    def _sync_pack(self) -> None:
        """Publish current-task/handoff via the single writer. Best-effort.

        Called at the checkpoint boundary (inside `save_checkpoint`'s guard) and
        after every compaction. Never raises past this point: a pack failure
        must degrade provenance, not end the run. Raises only when there is no
        manager configured (the caller already guards) — kept explicit so a
        direct call without a workspace is a programming error, not silence.
        """
        if self.pack_manager is None:
            return
        try:
            from garuda.context.pack import sync_context_pack
        except ImportError:
            logger.debug("Context pack module unavailable; skipping sync")
            return
        try:
            sync_context_pack(
                self.pack_manager,
                self.refresh_state(),
                source_runtime=self.pack_source_runtime or "native",
                session_id=self.events.session_id,
                native_session_id=self.events.session_id,
                git_evidence=self.pack_git_evidence or "",
            )
        except Exception:
            logger.warning("Context pack sync failed", exc_info=True)

    def note_context_budget(self, turn: int) -> None:
        """Record what the request about to be sent will cost.

        Every compaction decision is made on the harness's own view of the budget,
        and until now that view appeared nowhere in a trajectory — only the
        provider's after-the-fact count did. Best-effort: a gauge must never be
        able to end a run.
        """
        try:
            payload = self.context.budget_snapshot()
        except Exception:
            logger.debug("Context budget snapshot failed", exc_info=True)
            return
        self.events.append(
            EventType.BUDGET, {"stage": "context", "turn": turn, **payload}
        )

    def refresh_state(self) -> WorkingState:
        """Pull the run's live facts into the working state and return it.

        Reads the sources rather than mirroring them: the goal tool, the todo tool,
        the side-effect ledger and the contract are each already the authority on
        their own field, and a second copy kept in sync by hand is a second copy
        that can be wrong.

        Restart-preserving: live sources overwrite only when they actually hold
        something. A fresh restart has an empty ledger and no todos/goals for the
        new session id yet — overwriting unconditionally would discard the
        persisted card that `initial_state` just restored (and the pack compiler
        renders from this card, so the pack would lose its facts on resume).
        Files accumulate by union so pre-restart edits stay distinct from new ones.
        """
        state = self.state
        state.task = self.task
        contract = self.completion_contract
        if contract is not None and contract.criteria:
            state.acceptance = contract.render()
        # Else keep the restored acceptance: no contract yet means "no new
        # information", not "the criteria were deleted".
        goal_tool = self.tool_map.get("update_goal")
        if goal_tool is not None:
            live_goal = goal_tool.get_goal(self.events.session_id) or ""
            if live_goal:
                state.goal = live_goal
        todo_tool = self.tool_map.get("todo")
        if todo_tool is not None:
            live_todos = todo_tool.get_todos(self.events.session_id)
            if live_todos:
                state.todos = live_todos
        # Union, not overwrite: the ledger only knows this process's writes.
        merged = set(state.files_modified or [])
        merged.update(self.ledger.files_written or [])
        # A write tool may be given an absolute in-workspace path; the pack's
        # changed_files must be workspace-relative or its safety check rejects
        # the whole sync (#1155). Paths outside the workspace keep their spelling.
        root = getattr(getattr(self.runner, "env", None), "workspace_root", None)
        if isinstance(root, str) and root:
            merged = {workspace_relative(root, path) or path for path in merged}
        state.files_modified = sorted(merged)
        return state

    def render_state_card(self) -> str:
        """The current working state as it would appear in context."""
        return self.refresh_state().render()

    def reinject_pinned_state(self) -> None:
        """Re-pin this run's goal, todos and acceptance criteria after a compaction."""
        reinject_pinned_state(
            self.context,
            self.tool_map,
            self.events.session_id,
            contract=self.completion_contract,
            state=self.refresh_state() if self.config.enable_working_state_card or self.state.context_fork else None,
        )


def _already_pinned(context: ContextManager, rendered: str) -> bool:
    """True when this exact card text is already somewhere in the live context.

    Deliberately the whole history, not a tail window. The summary rebuild embeds
    the card near the front of the rebuilt list, and the re-pin that follows would
    append the same text again — a tail-only check cannot see the copy it is about
    to duplicate. Position does not matter for the decision anyway: if the text is
    byte-identical then no observed fact has changed since it was written, and
    there is nothing for a second copy to tell the model. The moment anything does
    change, ``render()`` differs and the card is pinned again.
    """
    try:
        messages = context.get_messages()
    except Exception:
        return False
    return any(rendered in (message.content or "") for message in messages)


def reinject_pinned_state(
    context: ContextManager,
    tool_map: dict[str, Tool],
    session_id: str,
    contract=None,
    state: WorkingState | None = None,
) -> None:
    """Re-surface what compaction is allowed to drop, as compact messages. Safe at
    the top of a turn (the prior turn's tool-result block is already complete).
    No-op when there is nothing pinned.

    Given a ``WorkingState``, this is one message: the card already carries goal,
    todos and criteria alongside the files and checks the run has to its name, and
    three separate messages saying pieces of the same thing cost more and read as
    three unrelated interruptions. Without one, it falls back to the original
    per-source messages so a caller that never built a card still gets its state back.

    A free function, not just a ``RunState`` method: it depends on nothing but its
    arguments, and keeping it callable without a whole run assembled is what makes
    it directly testable.
    """
    if state is not None:
        if state.is_empty():
            return
        rendered = state.render()
        # Idempotent: the budget is now checked twice a turn, and a condenser that
        # still has prunable content reports "changed" both times, so this can be
        # reached twice with nothing having happened in between. It is also reached
        # right after a summary rebuild, which already embeds the card. Re-pinning
        # text that is verbatim present is pure cost — and two identical cards back
        # to back read as two separate updates that happen to agree.
        if _already_pinned(context, rendered):
            return
        context.append(Message(role=Role.USER, content=rendered))
        return
    if contract is not None and contract.criteria:
        # The criteria are what the completion gate checks; losing them to
        # compaction is how a long run forgets what it was asked for.
        context.append(
            Message(
                role=Role.USER,
                content=(
                    f"[acceptance criteria — retained across compaction]\n{contract.render()}"
                ),
            )
        )
    goal_tool = tool_map.get("update_goal")
    if goal_tool is not None:
        goal = goal_tool.get_goal(session_id)
        if goal:
            context.append(
                Message(
                    role=Role.USER,
                    content=f"[current goal — retained across compaction]\n{goal}",
                )
            )
    todo_tool = tool_map.get("todo")
    if todo_tool is not None:
        todos = todo_tool.get_todos(session_id)
        if todos:
            from garuda.tools.todo import render_todos

            context.append(
                Message(
                    role=Role.USER,
                    content=f"[todo list — retained across compaction]\n{render_todos(todos)}",
                )
            )


def reserved_output_tokens(config: AgentConfig) -> int:
    """Window to hold back for the model's own response.

    Prefers a figure the run actually commits to over the configured guess:

    * a thinking budget raises a missing or too-small explicit ceiling to
      ``budget + 4096``, matching ``LitellmModel._apply_reasoning``;
    * an explicit ``max_tokens`` is the real ceiling on the response, so reserve
      exactly that rather than a default that is probably too large;
    * otherwise fall back to the configured reserve.

    A reserve that is too big is not free: it moves every compaction trigger
    earlier, and compactions cost summary calls and latency.
    """
    budget = getattr(config, "thinking_budget_tokens", None)
    max_tokens = getattr(config, "max_tokens", None)
    if budget:
        if max_tokens:
            return int(max_tokens) if max_tokens > budget else int(budget) + 4096
        return max(config.reserved_output_tokens, int(budget) + 4096)
    if max_tokens:
        return int(max_tokens)
    return config.reserved_output_tokens


def build_tools_schema(tools: list[Tool]) -> list[dict]:
    """The tool schemas sent with every model call.

    Built once per run rather than per turn. Two reasons beyond the obvious: the
    context budget needs a stable object to cache its token cost against, and an
    identical list object turn after turn keeps the request's cached prefix
    byte-identical, which is the same reason ``_filter_tools`` preserves order.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


def _drop_unusable_tools(tools: list[Tool], config: AgentConfig, buffer) -> list[Tool]:
    """Leave out built-in tools that can only fail in this run's posture.

    Every schema is sent on every call, so a tool the run cannot use costs its
    schema in every request and invites a turn spent on an error:

    * ``contract`` (about 2 KB of schema) resolves acceptance criteria, which
      exist only when ``enable_acceptance_contract`` is on. Off, the completion
      gate never binds a contract and the tool can only answer "no criteria".
    * the ``buffer_*`` readers need the session buffer; without one
      (``buffer_tool_output`` off and none inherited) nothing is ever spilled
      to read back.

    Matched by type, not name, so a caller's own tool that happens to share a
    name is never removed. Order is preserved for a stable cached prefix.
    """
    from garuda.tools.buffer_tools import (
        BufferGrepTool,
        BufferListTool,
        BufferQueryTool,
        BufferSliceTool,
    )
    from garuda.tools.contract import ContractTool

    unusable: tuple[type, ...] = ()
    if not config.enable_acceptance_contract:
        unusable += (ContractTool,)
    if buffer is None:
        unusable += (BufferGrepTool, BufferListTool, BufferQueryTool, BufferSliceTool)
    if not unusable:
        return tools
    return [tool for tool in tools if not isinstance(tool, unusable)]


def _filter_tools(tools: list[Tool], allowed_names: list[str]) -> list[Tool]:
    """Restrict the toolset to the profile's list, keeping what a run cannot work without."""
    allowed = set(allowed_names)
    # Always keep task_complete (a verifier-gated run can never finish without
    # it), the lazy-discovery meta-tools (they replace the MCP tool list), and
    # MCP tools (their names aren't in the static profile list).
    allowed.add("task_complete")
    allowed.add("search_tool")
    allowed.add("use_tool")
    for tool in tools:
        if tool.name.startswith("mcp__"):
            allowed.add(tool.name)
        # And a tool the caller supplied explicitly. This allowlist selects among
        # discovered tools; a registered one is not a candidate to be selected, it
        # is a decision already made. Dropping it here is what made
        # `register_tool` and `--load-project-tools` silent no-ops on `build`,
        # whose list names 27 tools and so matched nothing the user added.
        elif getattr(tool, EXPLICIT_TOOL_ATTR, False):
            allowed.add(tool.name)
    # Filter in the original order so the tool-schema sequence is deterministic
    # across runs (a stable prefix keeps prompt caching warm).
    return [t for t in tools if t.name in allowed]


async def prepare_run(
    *,
    task: str,
    profile_name: str,
    model,
    env: Environment,
    tools: list[Tool],
    config: AgentConfig | None,
    events: EventStore | None,
    permissions: PermissionEngine | None,
    hooks: HookRegistry | None,
    subagent_runner,
    agents_dir,
    context: ContextManager | None,
    checkpoint,
    buffer,
    state_checkpoint=None,
    emit_session_events: bool,
    pack_manager=None,
    pack_source_runtime: str = "native",
    pack_git_evidence: str = "",
    initial_state: dict | WorkingState | None = None,
    workspace_delta_loader=None,
    terminal_strategy: TerminalStrategy | None = None,
    collection_model=None,
    collection_policy=None,
    allowed_tool_effects: frozenset[ToolEffect] | None = None,
    model_delta_consumer=None,
    deadline_at: float | None = None,
) -> RunState:
    """Assemble everything a run needs and return the state the loop drives."""
    config = config or AgentConfig()
    events = events or EventStore()
    # Every native controller response is attributable even when the caller
    # supplied its own EventStore. Collection children override this on their
    # separate stores, and fallback collector calls deliberately use the
    # reasoning binding with collector purpose.
    if events.model_binding_role is None:
        events.model_binding_role = "reasoning"
    if events.call_purpose is None:
        events.call_purpose = "controller"
    if events.model_name is None:
        events.model_name = model.model_name
    permissions = permissions or PermissionEngine(mode=config.permission_mode)
    hooks = hooks or HookRegistry()
    # Every environment touch from here on is screened for transport-level
    # death, so a vanished container aborts the run instead of producing a
    # long tail of failing calls that the model mistakes for task failures.
    env = monitored(env)
    # Inner runs (rigorous plan/executor attempts, subagents) share the parent's
    # event store; suppressing their session_start/end avoids nested/duplicate
    # SESSION_END success events that confuse trajectory consumers.
    if emit_session_events:
        events.append(
            EventType.SESSION_START,
            {
                "task": task,
                "model": model.model_name,
                "agent": profile_name,
                "mode": config.mode,
                # The engine's mode, not the config's. They can differ: a caller may
                # hand in a PermissionEngine built separately (the harbor adapter
                # rebuilds one from its own kwarg), and what gated the tools is the
                # engine. The config's copy stays inside `config` below, so a
                # divergence between the two is visible rather than averaged away.
                "permission_mode": permissions.mode,
                "config": describe_config(config),
                **(
                    {"diagnostics": list(config.prompt_diagnostics)}
                    if getattr(config, "prompt_diagnostics", None)
                    else {}
                ),
            },
        )

    # Run-scoped dynamic tools are supplied only by the trusted assembler.
    # A caller/project tool cannot bypass their admission or replace their
    # implementation by supplying a reserved name.
    reserved_names = {"delegate_collection", "fan_out_editing_workers"}
    if terminal_strategy is None or terminal_strategy.tool_name != "submit_collection":
        reserved_names.add("submit_collection")
    available_tools = [tool for tool in tools if tool.name not in reserved_names]
    tools = available_tools
    if config.allowed_tools:
        tools = _filter_tools(tools, config.allowed_tools)

    # A caller (e.g. a forked subagent) may pass its parent's buffer so inherited
    # [buffer:...] stubs resolve; otherwise create one for this session. Created
    # before the context manager so condensation can demote pruned/dropped
    # history into it instead of destroying it.
    if buffer is None and config.buffer_tool_output:
        from garuda.core.buffer import ToolOutputBuffer

        buffer = ToolOutputBuffer(
            session_id=events.session_id,
            threshold_bytes=config.buffer_threshold_bytes,
        )

    if context is None:
        system_prompt = config.system_prompt or DEFAULT_SYSTEM_PROMPT
        # Probe the environment once and fold the snapshot into the first-turn
        # system prompt so the model skips 2-5 turns of "what am I working with"
        # discovery. Cached on env, so rigorous plan/execute probe at most once.
        if config.bootstrap_environment:
            from garuda.core.bootstrap import environment_snapshot

            snapshot = await environment_snapshot(env)
            if snapshot:
                system_prompt = f"{system_prompt}\n\n{snapshot}"
                events.append(EventType.ENVIRONMENT_SNAPSHOT, {"chars": len(snapshot)})
        context = ContextManager(
            model=model,
            max_output_bytes=config.max_output_bytes,
            proactive_threshold=config.proactive_summarize_threshold,
            max_context_tokens=config.max_context_tokens,
            enable_three_step_summary=config.enable_three_step_summary,
            task=task,
            condenser=config.condenser,
            buffer=buffer,
            reserved_output_tokens=reserved_output_tokens(config),
            safety_margin_tokens=config.context_safety_margin_tokens,
            adaptive_output=config.enable_adaptive_output,
            min_output_bytes=config.min_output_bytes,
        )
        context.seed(
            [
                Message(role=Role.SYSTEM, content=system_prompt),
                Message(role=Role.USER, content=task),
            ]
        )
    else:
        context.attach_buffer(buffer)
    # Wall-clock budget. Turn count alone cannot express "80% of my time is
    # gone", which is the condition that actually matters when a single
    # command can block for minutes.
    started_at = time.monotonic()
    if config.deadline_sec:
        # An inherited run deadline (rigorous phases) never widens this run's own limit.
        own = started_at + config.deadline_sec
        deadline_at = own if deadline_at is None else min(deadline_at, own)
    # One spend gate per run tree: created at the root, inherited by children.
    from garuda.core.spend import gate_for

    gate_for(config)

    # Session-wide record of what has already been asked and whether a writer is
    # loose. The collection coordinator samples the same object before/after a
    # child so strict modes can fail closed and interactive reports can be stale.
    memo = ActionMemo()
    collection_coordinator = None
    if (
        collection_model is not None
        and collection_policy is not None
        and collection_policy.enabled
    ):
        from garuda.core.collection import CollectionCoordinator
        from garuda.tools.collection import DelegateCollectionTool

        collection_coordinator = CollectionCoordinator(
            model=collection_model,
            reasoning_model=model,
            policy=collection_policy,
            env=env,
            events=events,
            parent_context=context,
            parent_buffer=buffer,
            base_tools=available_tools,
            parent_permissions=permissions,
            parent_task=task,
            agents_dir=agents_dir,
            network_enabled=config.sandbox_allow_network,
            deadline_monotonic=deadline_at,
            parent_mode=config.mode,
            background_writer=lambda: memo.filesystem_is_volatile,
        )
        # Insert only after ordinary profile filtering. Existing profiles do not
        # need to list a dynamic tool that single-model runs never expose.
        tools = [*tools, DelegateCollectionTool()]

    if config.subagents is not None and any(t.name == "invoke_subagent" for t in tools):
        # The schema enumerates exactly the allowed agents; the runner enforces it too.
        from garuda.tools.subagent import InvokeSubagentTool

        limited = InvokeSubagentTool.limited_to(config.subagents)
        tools = [limited if t.name == "invoke_subagent" else t for t in tools]
    if config.editing_workers is not None and any(t.name == "invoke_subagent" for t in tools):
        from garuda.tools.subagent import IntegrateEditingWorkerTool, InvokeSubagentTool

        tools = [InvokeSubagentTool.with_editing_workers(t) if t.name == "invoke_subagent" else t
                 for t in tools]
        tools = [*tools, IntegrateEditingWorkerTool(config.editing_workers)]
    from garuda.core.editing_fanout import fanout_exposure_refusal

    fanout_refusal = fanout_exposure_refusal(
        config, permissions=permissions, tool_names={t.name for t in tools},
        allowed_tool_effects=allowed_tool_effects,
    )
    if fanout_refusal is None:
        from garuda.tools.editing_fanout import FanOutEditingWorkersTool

        tools = [*tools, FanOutEditingWorkersTool.for_service(
            config.editing_workers.max_concurrent, config.subagents,
        )]
    else:
        logger.debug("fan_out_editing_workers not offered: %s", fanout_refusal)
    notes_ledger = None
    if config.memory_notes == "propose":
        # Reviewed notes (H.9): one ledger for the whole task tree, so the limit on
        # proposals is per root task. A failure to set it up leaves the agent
        # without `remember`, never with an unchecked one.
        try:
            from garuda.context.notes import NotesLedger
            from garuda.tools.remember import RememberTool

            notes_ledger = config.notes_ledger or NotesLedger.for_environment(env, events.session_id)
            if not any(t.name == "remember" for t in tools):
                tools = [*tools, RememberTool()]
        except Exception:
            logger.warning("memory.notes: propose is unavailable for this run", exc_info=True)
            notes_ledger = None
    consult_context = None
    if config.consult_service is not None and config.consult_targets:
        # Consults (G.2): the tool is present only for a role the user granted targets, and
        # the service re-authorizes from the session record on every call.
        from garuda.tools.consult import ConsultContext, ConsultTool

        def _quiesce() -> None:
            if run_state_ref and run_state_ref[0].ledger.processes:
                from garuda.consult.errors import ConsultRefused

                raise ConsultRefused(
                    "consult.snapshot_unstable",
                    "a background process this run started may still be writing; stop it first")

        run_state_ref: list = []
        consult_context = ConsultContext(
            service=config.consult_service, asker_session=events.session_id,
            root_session=config.consult_root or events.session_id,
            targets=tuple(config.consult_targets),
            workspace=str(getattr(env, "workspace_root", None) or "."), quiesce=_quiesce,
            turn=lambda: run_state_ref[0].turn if run_state_ref else None)
        if not any(t.name == "consult" for t in tools):
            tools = [*tools, ConsultTool().limited_to(consult_context.targets)]
    if terminal_strategy is None:
        # The terminal tool carries the agent's output schema, or none: a child
        # delegated the parent's tools must not inherit the parent's schema.
        from garuda.tools.task_complete import TaskCompleteTool

        tools = [TaskCompleteTool.with_output(config.output_schema)
                 if type(t) is TaskCompleteTool else t for t in tools]
    # Subagents delegate from the full set: a child's posture may differ (an eval
    # child of an interactive parent needs `contract`), and its own prepare_run
    # drops what it cannot use.
    delegable = list(tools)
    tools = _drop_unusable_tools(tools, config, buffer)
    tool_map = {tool.name: tool for tool in tools}
    tools_schema = build_tools_schema(tools)
    # Told to the context after dynamic tool insertion: a reused context has the
    # caller's current toolkit, and budgeting the wrong schemas is unsafe.
    context.set_tools(tools_schema)
    events.append(EventType.USER_MESSAGE, {"content": task})

    built_runner = subagent_runner is None and "invoke_subagent" in tool_map
    if built_runner:
        from garuda.core.subagent import SubagentRunner

        subagent_runner = SubagentRunner(
            model=model,
            env=env,
            events=events,
            agents_dir=agents_dir,
            skills_dirs=config.skills_dirs,
            workspace_root=getattr(env, "workspace_root", None),
            parent_context=context,
            parent_buffer=buffer,
            parent_output_budget=lambda: context.output_budget(False),
            approval_handler=permissions.approval_handler,
            hooks=hooks,
            parent_permissions=permissions,
            parent_tools=delegable,
            allowed=config.subagents,
            notes=notes_ledger,
            depth=config.delegation_depth + 1,
            budget=config.delegation_budget,
            spend_gate=config.spend_gate,
            editing_workers=config.editing_workers,
            editing_max_tokens=config.max_tokens,
            parent_delta_consumer=(model_delta_consumer if config.stream_subagent_deltas else None),
            deadline_monotonic=deadline_at,
            workspace_kind=config.workspace_kind,
            workspace_evidence_root=(
                getattr(env, "host_workspace_root", None)
                if config.workspace_kind == "docker"
                else getattr(env, "workspace_root", None)
            ),
        )

    ctx = ToolContext(
        session_id=events.session_id,
        agent_profile=profile_name,
        model=model,
        subagent_runner=subagent_runner,
        collection_coordinator=collection_coordinator,
        buffer=buffer,
        output_budget=lambda is_error=False: context.output_budget(is_error),
        post_edit_diagnostics=config.post_edit_diagnostics,
        post_edit_lint=config.post_edit_lint,
        persistent_shell=config.persistent_shell,
        permissions=permissions,
        allowed_tool_effects=allowed_tool_effects,
        tool_options=dict(config.tool_options or {}),
        removed_tools=frozenset(config.removed_tools or ()),
        notes=notes_ledger,
        consult=consult_context,
    )
    ctx.deadline_monotonic = deadline_at
    ledger = SideEffectLedger()
    ctx.side_effects = ledger
    # ``memo`` was created before collection assembly so both paths observe the
    # same background-writer state.
    # Shared by the loop (turn boundaries, model and compaction time) and the tool
    # runner (per-call and per-segment time), so neither has to thread numbers back
    # through return values to reach the other.
    metrics = RunMetrics()
    # Assembled here rather than inside RunState so the tool runner can be handed
    # the same object: the runner is what sees every command and every error, and
    # threading those back out through return values would put a state argument on
    # four signatures to save one attribute.
    if isinstance(initial_state, WorkingState):
        state = initial_state
        state.task = task or state.task
    elif isinstance(initial_state, dict) and initial_state:
        try:
            state = WorkingState.from_dict(initial_state)
            if task:
                state.task = task
        except Exception:
            logger.warning("Unusable persisted working state; starting fresh", exc_info=True)
            state = WorkingState(task=task)
    else:
        state = WorkingState(task=task)

    if terminal_strategy is None:
        terminal_strategy = TaskCompletionStrategy(
            CompletionGate(
                task=task,
                config=config,
                context=context,
                env=env,
                events=events,
                tool_map=tool_map,
                model=model,
                permissions=permissions,
                ledger=ledger,
                workspace_delta_loader=workspace_delta_loader,
            )
        )

    from garuda.core.advisor import build_advisor

    run_state = RunState(
        advisor=build_advisor(config, consult_context, events),
        agent_segment={"id": str(uuid4()), "name": config.agent_name or profile_name,
                       "digest": config.agent_digest, "runtime": "native",
                       "kind": "native_execution",
                       "runtime_tenure": (dict(events.runtime_tenure)
                                          if isinstance(events.runtime_tenure, dict) else None)},
        task=task,
        config=config,
        events=events,
        context=context,
        tools=tools,
        tool_map=tool_map,
        runner=ToolRunner(
            tool_map=tool_map,
            env=env,
            ctx=ctx,
            context=context,
            permissions=permissions,
            hooks=hooks,
            events=events,
            memo=memo,
            ledger=ledger,
            metrics=metrics,
            max_parallel_reads=config.max_parallel_reads,
            state=state if config.enable_working_state_card or state.context_fork else None,
        ),
        terminal=terminal_strategy,
        steering=Steering(
            max_turns=config.max_turns,
            started_at=started_at,
            deadline_at=deadline_at,
            no_tool_stop_after=max(0, int(config.no_tool_stop_after)),
        ),
        memo=memo,
        ledger=ledger,
        emit_session_events=emit_session_events,
        checkpoint=checkpoint,
        state_checkpoint=state_checkpoint if config.enable_working_state_card or state.context_fork else None,
        pack_manager=pack_manager,
        pack_source_runtime=pack_source_runtime or "native",
        pack_git_evidence=pack_git_evidence or "",
        metrics=metrics,
        tools_schema=tools_schema,
        state=state,
    )
    if config.enable_working_state_card or state.context_fork:
        # A callable, not the object: the card needs the contract and the tool map,
        # which only exist once the run is assembled — and passing a callable keeps
        # garuda/context from having to import garuda/core to read them.
        context.set_state_provider(run_state.render_state_card)
    _bind_repeat_guard(run_state, config, events, memo)
    if hooks.reminders.rules:
        from garuda.plugins.reminders import bind_reminders

        reminders = bind_reminders(hooks.reminders, events)
        run_state.runner.reminders = reminders
        run_state.steering.reminders = reminders
    if built_runner:
        # A child never outruns the turns its parent has left.
        subagent_runner.turns_left = lambda: max(1, config.max_turns - run_state.turn)
    if consult_context is not None:
        run_state_ref.append(run_state)  # the quiesce check and the source turn read it
    return run_state


def _bind_repeat_guard(run_state, config, events, memo) -> None:
    """Share one repeat guard between the runner (block) and steering (steer, stop)."""
    from garuda.core.repeat_guard import RepeatFailureGuard

    steer = max(0, int(config.repeat_failure_steer_after))
    block = max(0, int(config.repeat_failure_block_after))
    stop = max(0, int(config.repeat_failure_stop_after))
    if not (steer or block):
        return
    guard = RepeatFailureGuard(
        steer_after=steer,
        block_after=block,
        # Nothing to count toward a stop when nothing is ever blocked.
        stop_after=stop if block else 0,
        queue=run_state.steering.queue,
        emit=lambda payload: events.append(EventType.REPEATED_FAILURE, payload),
        volatile=lambda: memo.filesystem_is_volatile,
        # The completion gate owns rejected submissions; never block one.
        exempt=frozenset({"task_complete", getattr(run_state.terminal, "tool_name", "task_complete")}),
    )
    run_state.runner.repeat_guard = guard
    run_state.steering.repeat_guard = guard
