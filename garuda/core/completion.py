"""The completion gate: what happens when the agent calls ``task_complete``.

Split out of ``core/loop.py``. Calling ``task_complete`` asks this gate to decide
whether the run can end, according to its mode. In order:

1. **Acceptance contract** — derive checkable criteria from the task statement (once,
   lazily) and refuse while any is outstanding.
2. **Side-effect sweep** — kill processes this run started, so the gate observes the
   workspace an outside observer would.
3. **Verification** — evidence, stability, and the LLM verdict, via ``CompletionVerifier``,
   which first refuses a summary claiming a file that does not exist and that
   the session never wrote (:func:`session_writes`, #1220).

Which of these actually run is the mode's decision (``core/modes.py``); in the
default ``interactive`` posture only the structural checks do.

Every gate here has a livelock story behind it, which is why the yield-breaker in
``_check_contract`` exists: a gate that can reject forever is not a gate, it is a
way to spend the whole turn budget re-submitting.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from garuda.context.manager import ContextManager
from garuda.core.contract import derive_contract
from garuda.core.events import EventStore, EventType
from garuda.core.evidence import is_discriminating, is_side_effect_free
from garuda.core.permissions import WRITE_TOOLS, PermissionEngine
from garuda.core.side_effects import SideEffectLedger
from garuda.core.verifier import CompletionGateState, CompletionVerifier
from garuda.model.protocol import Model
from garuda.tools.protocol import Tool
from garuda.types import AgentConfig, Message, Role, ToolCall
from garuda.workspace.protocol import Environment

logger = logging.getLogger(__name__)

# Consecutive contract-gate rejections naming the identical outstanding criteria
# before the gate yields and lets verification run. The gate's job is to make the
# agent address a gap; once the same demand has bounced this many times it is no
# longer steering, and repeating it just spends the turn budget.
CONTRACT_REJECT_LIMIT = 3

# Ceiling on rejection feedback put into the conversation. A failed verification
# command's feedback carries its whole stdout/stderr, and it comes back on every
# rejected attempt. Above this the full text goes to the session buffer and the
# message carries the buffer stub: a few head lines (which command failed) and a
# long tail (the failure summary), with a pointer to page the rest.
REJECTION_FEEDBACK_MAX_BYTES = 6_144

#: Tools whose successful call edits workspace files: an edit after the run's latest
#: execution-class check leaves that check describing an older workspace (#988).
EDIT_TOOLS = frozenset(WRITE_TOOLS) | {"python_codemod"}


def latest_execution(events: EventStore, edits_since: int = 0) -> dict | None:
    """The run's most recent execution- or assertion-class shell command and its outcome.

    Read from the event log rather than the transcript because a ``tool_result``
    event carries ``is_error`` structurally (for ``bash`` that is a non-zero exit),
    and the log survives compaction. Inspection commands (`ls`, `cat`, `which`) are
    skipped — their exit codes say nothing about the work — and so are calls the
    permission policy denied, which never ran. Returns ``{"command", "failed",
    "edited_after"}`` or ``None`` when the run executed no such command;
    ``edited_after`` is whether a file-edit tool (:data:`EDIT_TOOLS`) succeeded after
    it. Edits made through ``bash`` are not seen. Only edits at event index
    ``edits_since`` or later count: a session's trail spans its earlier turns, and
    a follow-up run that edits nothing must not inherit an earlier turn's edit.
    """
    commands: dict[str, str] = {}
    latest: dict | None = None
    for index, event in enumerate(events.get_all()):
        payload = event.get("payload") or {}
        kind = event.get("type")
        if kind == EventType.TOOL_CALL.value and payload.get("name") == "bash":
            command = (payload.get("arguments") or {}).get("command")
            if isinstance(command, str) and payload.get("id"):
                commands[payload["id"]] = command
        elif kind == EventType.TOOL_RESULT.value and payload.get("name") == "bash":
            command = commands.get(payload.get("tool_call_id"))
            if command is None or payload.get("permission_denied"):
                continue
            if is_discriminating(command):
                latest = {"command": command, "failed": bool(payload.get("is_error")),
                          "edited_after": False}
        elif (kind == EventType.TOOL_RESULT.value and latest is not None
              and index >= edits_since and payload.get("name") in EDIT_TOOLS
              and not payload.get("is_error")
              and not payload.get("permission_denied")):
            latest["edited_after"] = True
    return latest


#: Write tools whose ``path`` argument names the file they wrote. The other
#: :data:`EDIT_TOOLS` apply a preview token, so their files are not in the call.
_PATH_WRITE_TOOLS = frozenset({"write_file", "edit", "multi_edit", "notebook_edit"})


def session_writes(events: EventStore) -> dict:
    """What the session's event log says may have written files (#1220).

    Returns ``{"paths", "bash"}``: the ``path`` of each write-tool call that
    succeeded, and the text of each ``bash`` command that ran and is not known
    to be side-effect free, whatever its exit code (a script can write and then
    fail). Writes the log cannot name (a script, a subagent) need no entry: the
    gate never rejects a claimed file that exists. The whole trail counts,
    earlier turns included: the claim is checked against the session, as the
    workspace delta is.
    """
    calls: dict[str, dict] = {}
    paths: list[str] = []
    bash: list[str] = []
    for event in events.get_all():
        payload = event.get("payload") or {}
        kind = event.get("type")
        if kind == EventType.TOOL_CALL.value and payload.get("id"):
            calls[payload["id"]] = payload.get("arguments") or {}
            continue
        if kind != EventType.TOOL_RESULT.value or payload.get("permission_denied"):
            continue
        name = payload.get("name")
        arguments = calls.get(payload.get("tool_call_id"), {})
        if name == "bash":
            command = arguments.get("command")
            if isinstance(command, str) and not is_side_effect_free(command):
                bash.append(command)
        elif (name in _PATH_WRITE_TOOLS and not payload.get("is_error")
              and isinstance(arguments.get("path"), str)):
            paths.append(arguments["path"])
    return {"paths": paths, "bash": bash}


# Repair turns an invalid ``result`` gets before the run fails (H.12b). They are
# ordinary turns, so they come out of the run's own turn and deadline budget.
OUTPUT_REPAIR_LIMIT = 2


@dataclass
class CompletionGate:
    """Decides whether a ``task_complete`` call ends the run.

    Holds the per-run gate memory: a rejection has to mean something on the next
    attempt, so the verdict history and the derived contract travel with the run
    rather than being rebuilt per attempt.
    """

    task: str
    config: AgentConfig
    context: ContextManager
    env: Environment
    events: EventStore
    tool_map: dict[str, Tool]
    model: Model | None = None
    permissions: PermissionEngine | None = None
    ledger: SideEffectLedger | None = None
    verifier: CompletionVerifier = field(default_factory=CompletionVerifier)
    # Entry points that record a session baseline provide this loader
    # (`garuda.workspace.evidence.begin_session_evidence`).  It reaches the
    # recorded session baseline at the actual verifier gate, never a fresh
    # inspection-time capture.
    workspace_delta_loader: object | None = None
    gate: CompletionGateState = field(default_factory=CompletionGateState)
    # Acceptance criteria are derived lazily, at the first completion attempt.
    # Deriving them up-front would put a model call in front of every run
    # including those that never finish, and the criteria matter most exactly
    # when the agent believes it is done — arriving with a rejection that
    # names what it has not shown.
    contract: object | None = None
    # Stops a run that skipped or failed derivation from paying for another
    # derive_contract model call on every subsequent completion attempt.
    contract_attempted: bool = False
    # USER-role messages this attempt wants to add, held until the tool result for
    # the `task_complete` call is in the transcript. See `_defer`.
    _deferred_notes: list[str] = field(default_factory=list)
    # Final-output schema state (H.12b): the accepted result, the invalid
    # submissions so far, and the code that ends the run once repair runs out.
    output: object | None = None
    output_failures: int = 0
    failure: str | None = None
    failure_message: str = ""
    self_check_status: str | None = None
    authoritative_grader_verdict: bool | None = None
    # Where this run starts in a trail that may hold the session's earlier turns:
    # the refuse-once stale-check latch is per run, so only this run's edits count.
    run_start: int | None = None

    def __post_init__(self) -> None:
        if self.run_start is None:
            self.run_start = len(self.events.get_all())

    def _defer(self, content: str) -> None:
        """Queue a USER-role message to append *after* the call's tool result.

        Everything in `attempt` runs while the transcript's last message is the
        assistant response carrying the `task_complete` call, and providers require
        the tool messages answering a `tool_calls` block to follow it *immediately*.
        Appending a USER message here put one in between, and OpenAI-family
        providers reject the whole request for it:

            An assistant message with 'tool_calls' must be followed by tool
            messages responding to each 'tool_call_id'.

        That killed the run outright on the first `task_complete` of any posture
        that derives a contract — i.e. every `--mode eval` run, the one whose
        product is a graded pass. The content is not the problem and is not
        dropped; only its position was wrong.
        """
        self._deferred_notes.append(content)

    def _flush_deferred(self) -> None:
        """Append the queued notes. Called once the tool result is in place."""
        for content in self._deferred_notes:
            self.context.append(Message(role=Role.USER, content=content))
        self._deferred_notes.clear()

    async def attempt(self, call: ToolCall, *, turn: int | None = None) -> tuple[bool, str]:
        """Evaluate one ``task_complete`` call.

        Returns ``(approved, summary_or_feedback)``. On rejection the feedback has
        already been appended to the transcript as the tool result, so the loop only
        has to keep going.

        ``turn`` is recorded on the verdict event so a gate rejection can be placed
        on the turn that caused it. Keyword-only and optional for the same reason as
        ``ToolRunner.record``: an out-of-tree caller keeps working, degraded.
        """
        if self.config.output_schema is not None and not self._output_valid(call, turn):
            return False, self.failure_message
        summary = call.arguments.get("summary", "")
        verification_commands = call.arguments.get("verification_commands") or []
        answer_rationale = call.arguments.get("answer_rationale")

        await self._ensure_contract()
        if await self._check_contract(call, verification_commands):
            return False, ""

        # Clean up before verifying, not after: the gate must observe the same
        # workspace an outside observer would, not one held together by processes
        # this run happens to be keeping alive.
        if self.ledger is not None and self.config.enable_side_effect_sweep:
            await self.ledger.sweep(self.env)
            self.events.append(EventType.SIDE_EFFECTS, self.ledger.summary())
            if self.ledger.swept or self.ledger.listeners_after:
                self._defer(self.ledger.render())

        result = await self.verifier.verify_with_commands(
            task=self.task,
            summary=summary,
            verification_commands=verification_commands,
            env=self.env,
            config=self.config,
            permissions=self.permissions,
            model=self.model if self.config.enable_llm_verifier else None,
            messages=self.context.get_messages(),
            answer_rationale=answer_rationale,
            gate=self.gate,
            workspace_delta_loader=self.workspace_delta_loader,
            latest_execution=latest_execution(self.events, self.run_start),
            session_writes=session_writes(self.events),
        )
        payload = {
            "approved": result.approved,
            "checklist": result.checklist,
            "feedback": result.feedback,
            "evidence": result.evidence,
            "attempt": self.gate.rejections + 1,
            "turn": turn,
        }
        self.authoritative_grader_verdict = result.authoritative_grader_verdict
        if result.authoritative_grader_verdict is not None:
            payload["authoritative_grader_verdict"] = result.authoritative_grader_verdict
        if result.workspace:
            # Separate key: `evidence` stays a list of command outputs, which
            # the judge prompt and the dashboard render as such.
            payload["workspace_delta"] = result.workspace
        if result.approved and self.config.enable_verifier:
            self.self_check_status = "passed" if result.has_command_evidence else "no_evidence"
            payload["self_check"] = self.self_check_status
        elif self.config.enable_verifier:
            self.self_check_status = "failed"
        self.events.append(EventType.VERIFICATION, payload)
        if result.approved:
            self.gate.approvals += 1
            return True, summary

        feedback = result.feedback or "Completion verification failed."
        if result.permission_denied or result.commands_unexamined:
            self.gate.record_unexamined_rejection(feedback)
        elif result.checklist.get("verification_repeat_unavailable"):
            self.gate.record_unexamined_rejection(feedback)
        else:
            self.gate.record_rejection(verification_commands, feedback)
        self._reject(call, feedback)
        return False, feedback

    def _output_valid(self, call: ToolCall, turn: int | None) -> bool:
        """Check the ``result`` against the agent's schema before anything else.

        A valid shape only earns the ordinary gates; it verifies nothing. An invalid
        one is never accepted: the model gets the reasons and up to
        ``OUTPUT_REPAIR_LIMIT`` further turns, then the run fails.
        """
        from garuda.agents.output_schema import validation_errors

        result = call.arguments.get("result")
        errors = (["`result` is required"] if "result" not in call.arguments
                  else validation_errors(self.config.output_schema, result))
        if not errors:
            self.output = result
            return True
        self.output_failures += 1
        final = self.output_failures > OUTPUT_REPAIR_LIMIT
        reasons = "; ".join(errors)
        self.events.append(EventType.OUTPUT_VALIDATION, {
            "valid": False, "attempt": self.output_failures, "turn": turn,
            "errors": errors, "final": final})
        if final:
            self.failure = "agent.output_invalid"
            feedback = (f"agent.output_invalid: the result still does not match the required "
                        f"schema after {OUTPUT_REPAIR_LIMIT} repairs: {reasons}")
        else:
            feedback = (f"Completion rejected: `result` does not match the required JSON Schema "
                        f"({reasons}). Call task_complete again with a corrected `result` "
                        f"(repair {self.output_failures} of {OUTPUT_REPAIR_LIMIT}).")
        self.failure_message = feedback
        self._reject(call, feedback)
        return False

    async def _ensure_contract(self) -> None:
        """Derive the acceptance contract on the first completion attempt, once."""
        if self.contract is not None or self.contract_attempted:
            return
        if not self.config.enable_acceptance_contract:
            return
        contract = await derive_contract(task=self.task, model=self.model, events=self.events)
        if contract is not None and contract.criteria:
            # The gate below refuses a completion while any criterion is
            # outstanding, and `contract` is the only tool that can resolve
            # one. Enforcing the criteria without giving the agent that tool
            # makes every task_complete unsatisfiable, so the run burns its
            # whole turn budget re-submitting. Bind it, or drop the contract.
            binder = getattr(self.tool_map.get("contract"), "bind", None)
            if binder is None:
                logger.warning(
                    "enable_acceptance_contract is on but the `contract` tool is not "
                    "available to this profile; skipping contract enforcement. Add "
                    "`contract` to the profile's tools to enable it."
                )
                self.events.append(
                    EventType.CONTRACT,
                    {"action": "skipped", "reason": "contract tool unavailable"},
                )
                contract = None
            else:
                binder(self.events.session_id, contract)
                self._defer(contract.render(header=True))
        self.contract = contract
        self.contract_attempted = True

    async def _check_contract(self, call: ToolCall, verification_commands: list) -> bool:
        """Refuse while acceptance criteria are outstanding. Returns True if rejected.

        Every stated requirement must be resolved before evidence is even run:
        an unaddressed criterion is the cheapest failure to catch and the one
        most often missed, because the agent is reasoning about what it built
        rather than about what it was asked for.
        """
        contract = self.contract
        if contract is None or not contract.outstanding or self.gate.contract_yielded:
            return False
        outstanding = contract.outstanding
        ids = [c.id for c in outstanding]
        # A demand the agent has failed to act on several times running is not
        # steering it any more. Stop repeating it and let the remaining checks
        # (evidence, stability, LLM verdict) decide, rather than spending the
        # rest of the turn budget on an exchange that has stopped moving.
        streak = self.gate.note_contract_rejection(ids)
        if streak > CONTRACT_REJECT_LIMIT:
            self.gate.contract_yielded = True
            logger.warning(
                "Contract gate rejected %d consecutive attempts with the same %d "
                "outstanding criteria; proceeding to verification.",
                streak - 1,
                len(ids),
            )
            self.events.append(
                EventType.CONTRACT,
                {"action": "gate_yield", "outstanding": ids, "attempts": streak - 1},
            )
            self._defer(
                f"{len(ids)} acceptance criterion(s) remain unresolved after "
                f"{streak - 1} attempts. Proceeding to verification; the summary "
                "should state plainly which requirements you could not confirm."
            )
            return False

        listing = "\n".join(f"  - [{c.id}] {c.text}" for c in outstanding[:12])
        feedback = (
            f"Completion rejected: {len(outstanding)} acceptance criterion(s) from the task "
            f"statement are still unresolved:\n{listing}\n\n"
            "For each one either verify it and mark it verified with the command you ran, "
            "or mark it unverifiable with a reason (use the `contract` tool). Do not mark a "
            "criterion verified without having run something that would have failed if it "
            "were wrong."
        )
        self.events.append(EventType.CONTRACT, {"action": "gate_reject", "outstanding": ids})
        # Not record_rejection: this refusal never looked at the commands, so
        # filing them as rejected evidence would lock out the very resubmission
        # the feedback asks for. See CompletionGateState.record_contract_rejection.
        self.gate.record_contract_rejection(feedback)
        self._reject(call, feedback)
        return True

    def _reject(self, call: ToolCall, feedback: str) -> None:
        content, metadata = self._bounded_feedback(call, feedback)
        self.context.append(
            Message(
                role=Role.TOOL,
                content=content,
                name="task_complete",
                tool_call_id=call.id,
                metadata=metadata,
            )
        )
        # The call is answered, so the queued notes now have a valid position.
        self._flush_deferred()

    def _bounded_feedback(self, call: ToolCall, feedback: str) -> tuple[str, dict]:
        """Cap rejection feedback, keeping the full text retrievable in the buffer."""
        size = len(feedback.encode("utf-8"))
        if size <= REJECTION_FEEDBACK_MAX_BYTES:
            return feedback, {}
        budget = getattr(self.context, "output_budget", None)
        limit = min(REJECTION_FEEDBACK_MAX_BYTES, budget(is_error=True)) if budget else \
            REJECTION_FEEDBACK_MAX_BYTES
        buffer = getattr(self.context, "buffer", None)
        if buffer is not None:
            import hashlib

            from garuda.core.buffer import format_buffer_stub

            seed = f"task_complete:{call.id}:{self.gate.rejections}"
            buffer_id = "buf_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]
            try:
                ref = buffer.store(
                    buffer_id, feedback, tool_name="task_complete", is_error=True,
                    producer_session_id=buffer.session_id,
                )
                return format_buffer_stub(ref), {"artifact_capture": ref.artifact}
            except Exception:
                logger.warning("Buffer store failed for rejection feedback", exc_info=True)
        from garuda.context.shaper import shape_observation

        return shape_observation(feedback, limit, is_error=True), {}

    def flush_notes(self) -> None:
        """Append any queued notes once the caller has closed the transcript.

        Only the rejection paths answer the call themselves; on an *approved*
        completion the loop writes the tool result (``RunState.answer_open_calls``)
        after ``attempt`` has returned, so the loop is the only place that knows
        when the notes are safe to add. A no-op when nothing is queued.
        """
        self._flush_deferred()
