"""A ``delegate`` flow step: a lead plans and delegates, workers research in parallel.

The step's ``delegate`` names a ``lead`` and a ``worker`` role and bounds the
work (``max_workers`` tasks per round, ``max_rounds`` worker rounds). The lead
takes up to ``max_rounds + 1`` turns, each a fresh session; Garuda re-sends
what it recorded (the lead's latest plan, the tasks issued so far, every
worker's notes, the failed tasks and how many rounds remain), so nothing
depends on a session's own context.

* Lead turn 1 must end with a ``tasks`` block (strict JSON, at most
  ``max_workers`` tasks, see :func:`validate_tasks`); the last turn must end
  with a ``summary`` block; any other turn ends with exactly one of the two.
  An optional ``plan`` block is kept and re-sent (the latest wins). A reply
  Garuda cannot use gets one more lead session for that turn with a
  ``[garuda]`` note naming the problem; still unusable, the step stops with
  ``flow.tasks_invalid`` (bad tasks) or ``flow.output_missing`` (no summary).
* A ``tasks`` reply starts round ``k``: one worker session per task, at most
  ``min(max_workers, harnesses.<worker harness>.max_parallel)`` at once (the
  rest wait for a slot; a launch refused for harness capacity gives its slot
  back and tries again while the round's one capacity budget lasts, which
  starts at the round's first capacity refusal, :class:`_CapacityWait`). A worker returns one ``notes`` block
  (at most :data:`~garuda.flows.prompting.DELEGATE_NOTES_MAX` characters,
  with the existing one-turn repair for a missing or malformed block). A
  worker that fails is reported to the lead by task id with Garuda's one-line
  reason; when every worker of a round failed the step stops
  (``flow.step_failed``).
* With a ``citer`` role, the lead's accepted summary then gets one **citation
  pass**: a citer session, launched like a lead session (nothing approved),
  reads the summary and every worker's notes (fenced) and returns the cited
  ``summary``, which becomes the step's ``summary`` output; the lead's uncited
  summary stays stored and named in the receipt's ``citation`` block. A reply
  Garuda cannot use gets one repair session, then ``flow.output_missing`` (or
  the artifact code of a malformed or too-large block).
* A usage limit in any session stops the step with the code a plain step
  gets (``flow.quota_wait`` for a pausing harness, else ``flow.step_failed``);
  a lead's or the citer's deadline or silence stop is the step's; a worker's
  is a failed worker.

**The guardrail, not confinement.** Every session launches with
``no_edits=False`` and no lease capability, in its own empty scratch directory
under the flow directory, with the harness's ask-before-change mode forced
(:data:`FORCED_MODES`) whatever the role names, and without the role's
``approvals.allow``. The lead's permission requests are all denied; a
worker's are denied except ACP tool kind ``fetch`` when an allow-once option is
offered and the ask is a search or a public http(s) URL
(:func:`garuda.acp.fetch_policy.public_fetch`), approved and recorded by
:meth:`garuda.acp.broker.ApprovalBroker.allow_kinds`. The user's workspace is
compared before and after the whole step (``flow.no_edits_changed`` withholds
the outputs; no baseline refuses before any session,
``flow.workspace_uncheckable``), and each scratch directory must still be empty
afterwards. The citer's requests are all denied, as the lead's are. Tools the
harness runs without asking, allow rules in the user's own harness settings,
writes elsewhere on the host and a web page steering a worker remain possible:
this is a guardrail, never a sandbox. Only ``claude`` roles with
``permissions: smart`` may lead, work or cite (``flow.delegate_role_unsupported``).
No reply a model writes can leave the attempt unsettled: from receiving a reply to
appending its progress record, any exception (never a cancellation) ends in an
invalid reply, a failed worker or a settled ``flow.step_failed``; text that is not
valid Unicode is refused like any invalid block. Only the launcher's own failure
keeps the engine's usual handling (an intent without a receipt).

**Records.** One journal ``intent`` and one ``receipt`` per attempt. A
progress file ``progress/<step>-<attempt>.delegate.jsonl`` (appended and
fsynced like the journal) holds one record per settled lead turn and per
settled worker, after a ``start`` record naming the attempt's context (the
delegate settings, step prompt, task and input digests). A new attempt
(``flow resume`` after a stopped attempt) reads the latest earlier attempt's
progress, which holds its whole chain, and only when its context is the same:
settled lead turns and workers are reused, so
it continues from the first unsettled lead turn, runs only the workers of
the open round that have no record, or runs only the citation pass. The
context leaves the citer out; a settled citation pass is reused only for the
same citer role and the same summary and notes, by digest
(:meth:`_Delegate.citer_context`, :meth:`_Delegate.citer_inputs`). A round whose recorded workers all failed
runs again in full. An attempt whose workspace check failed is withdrawn and
never reused. The ``tasks`` block is not an artifact type
(:func:`garuda.flows.artifacts.store` refuses it): tasks live, redacted, in
the progress file, and the receipt carries their digests.

**Checked flows (#1172).** With ``approvals.owned_delegate: true`` in the user
``garuda.yaml``, ``garuda flow run --check`` (and its ``flow resume``) runs this
step on Linux (the engine admits it, :meth:`garuda.flows.engine.FlowRunner._owned_delegate_gate`;
anything else still refuses with ``flow.delegate_verification_unavailable``). Each
session is then an owned worker (:mod:`garuda.runtime.owned_role`) under the Linux
subreaper, in the same scratch directory and with the same forced mode, approved
kinds and denials, borrowing the flow's lease through its own capability
(``<flow>:<step>:<label>:<attempt>``). The attempt keeps its one intent and one
receipt; its receipt adds ``closures`` (each session's bound closure, proved
before anything reads its reply) and one ``evidence_boundary``, taken after every
session closed and the workspace check. A closure that cannot be proved stops the
heartbeat and quarantines the flow (``flow.cleanup_unproved``). An interruption
(SIGTERM, Ctrl-C) whose every launched session closed provably settles the attempt
as a stopped ``flow.interrupted`` receipt, which ``flow resume`` continues as a new
attempt that reuses the settled records; any unproved session leaves the intent
unsettled, which is never replayed. A crash of the flow's process mid-attempt is
never continued (:func:`garuda.flows.crash.prove`).

**Dashboard starts (#1172 part 3).** The same setting admits a dashboard flow start
or owned resume, checked or not. Each session is then bound to the operation: the
launch passes the operation's workspace identity (checked against the workspace
the capability lends, never the scratch directory), and the closure names the lent
workspace, the scratch directory (``session_workspace_identity``) and the operation
(``operation_id``), each of which the parent verifies
(:meth:`garuda.flows.engine.FlowRunner._delegate_binding`). The dashboard's approval
broker is never attached: asks are denied as from a terminal. A stop of the
dashboard settles a proved interruption (with or without checks) for its owned
resume.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

from garuda.config.garuda_yaml import ARTIFACTS
from garuda.context.redact import redact_text
from garuda.flows import artifacts as art
from garuda.flows import measure, prompting, stray_changes

ROLE_STOP = "flow.delegate_role_unsupported"
TASKS_STOP = "flow.tasks_invalid"
OUTPUT_STOP = "flow.output_missing"
#: The harness's ask-before-change permission mode a delegate session runs in. Only
#: Claude in this version: Codex's read-only mode runs read-only commands in its own
#: sandbox without asking, so Garuda's guardrail cannot be shown to hold there.
FORCED_MODES = {"claude": "default"}
#: The stop when the workspace cannot be compared before and after the step.
UNCHECKABLE_STOP = "flow.workspace_uncheckable"
#: ACP tool kinds a worker may use without a person (web search and fetch).
WORKER_KINDS = ("fetch",)
TASK_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
OBJECTIVE_MAX = 2_000
FIELD_MAX = 1_000
#: How long a session refused for harness capacity waits for a slot, and how often it asks.
CAPACITY_WAIT_SEC = 600.0
CAPACITY_POLL_SEC = 5.0
CAPACITY_CODE = "delegate.capacity_unavailable"
#: The longest raw tasks block read at all, per allowed task (every field at its bound,
#: JSON-escaped), and never more than an artifact may be.
TASK_BLOCK_CHARS_PER_TASK = 2 * (32 + OBJECTIVE_MAX + 3 * FIELD_MAX + 200)
PROGRESS_SUFFIX = ".delegate.jsonl"
MAX_PROGRESS_BYTES = 4 * 1024 * 1024


#: The clock and sleep the capacity wait uses (tests replace them).
_clock = time.monotonic
_sleep = asyncio.sleep


def _encodable(text) -> bool:
    """Whether ``text`` is a string that encodes as UTF-8 (no lone surrogates)."""
    if not isinstance(text, str):
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _reraise_cancellation() -> None:
    """Re-raise a cancellation an ``except Exception`` handler must not absorb.

    ``_settled_sync`` waits for its thread even when cancelled and then surfaces
    the thread's own exception; the task still counts the cancel request.
    """
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


class _LaunchError(Exception):
    """The launcher itself raised (not a capacity refusal): the attempt keeps the
    engine's usual handling, an intent without a receipt, as for any step."""

    def __init__(self, exc: BaseException):
        super().__init__(str(exc))
        self.exc = exc


class _CapacityWait:
    """One capacity wait budget, shared by a round's workers (or one lead session).

    The budget (:data:`CAPACITY_WAIT_SEC`, or the step's ``deadline_min`` when
    shorter) starts when the round first meets a capacity refusal, not when the
    round starts, so a worker that reaches its slot late still gets the wait."""

    def __init__(self, budget: float):
        self.budget = budget
        self.deadline: float | None = None

    def left(self) -> float:
        if self.deadline is None:
            self.deadline = _clock() + self.budget
        return self.deadline - _clock()


def _stopped(code: str, message: str, step: str, cause: dict | None = None):
    from garuda.flows.engine import FlowStopped

    return FlowStopped(code, message, step=step, cause=cause)


def _unsupported(plan, spec: dict) -> str | None:
    """Why a role cannot lead or work in a delegate step, or None."""
    runtime = getattr(plan, "runtime_id", None)
    if plan is not None and plan.kind == "acp" and runtime == "codex":
        return ("runs on codex, whose read-only mode runs read-only commands in its own sandbox "
                "without asking Garuda, so the delegate guardrail cannot be shown to hold; a "
                "delegate step runs only claude roles in this version")
    if plan is None or plan.kind != "acp" or runtime not in FORCED_MODES:
        return (f"runs on {runtime or 'the native loop'}; a delegate step runs only claude "
                "roles in this version")
    if (plan.write_policy == "no-edits" or spec.get("write_policy") == "no-edits"
            or plan.permissions == "readonly"):
        return ("is read-only (permissions: readonly or write_policy: no-edits), which promises "
                "Docker confinement; a delegate step runs its sessions on the host under the "
                "ask-before-change guardrail, not in confinement, so give the role "
                "permissions: smart")
    if (plan.permissions or "smart") != "smart":
        return (f"has permissions: {plan.permissions}, whose harness mode may approve requests "
                "before Garuda's policy sees them; give the role permissions: smart")
    return None


def session_plans(runner, step: dict):
    """The lead's, the worker's and the citer's (``None`` without one) role plans as
    their sessions run: the harness's ask-before-change mode forced and no
    ``approvals.allow``. Refuses a role a delegate step cannot use
    (``flow.delegate_role_unsupported``)."""
    from garuda.runtime.roles import RoleRefused, harness_mode

    plans = []
    keys = ("lead", "worker") + (("citer",) if step["delegate"].get("citer") else ())
    for key in keys:
        role = step["delegate"][key]
        plan = runner._role_plan(role, step=step["id"])
        spec = runner.resolved.config.get("roles", {}).get(role, {})
        why = _unsupported(plan, spec)
        if why:
            raise _stopped(ROLE_STOP, f"the {key} role {role} {why}", step["id"])
        forced = replace(plan, harness_mode=FORCED_MODES[plan.runtime_id], approvals_allow=())
        try:
            harness_mode(forced)
        except RoleRefused as exc:
            raise _stopped(ROLE_STOP, f"the {key} role {role}: {exc}", step["id"]) from exc
        plans.append(forced)
    return plans[0], plans[1], (plans[2] if len(plans) > 2 else None)


@dataclass(frozen=True)
class TaskSchema:
    """The keys of one task in a ``tasks`` block and how :func:`validate_tasks` reads them.

    ``fields`` lists every key in order, ``id`` first and ``objective`` second (the
    second key's name is ``objective`` unless the schema says otherwise). A
    key in ``readers`` is read by its function, which takes the parsed JSON value
    and returns ``(value, None)`` or ``(None, why)`` (``why`` follows "task N", e.g.
    "has an invalid paths entry"); it must not raise, and an exception counts as an
    unreadable value. Every other key is a non-empty string, at most
    :data:`OBJECTIVE_MAX` characters for ``objective`` and :data:`FIELD_MAX` for the
    rest, stored redacted. ``check_list``, when given, judges the whole accepted
    list and returns why it is invalid or ``None``. ``chars_per_task`` bounds the
    raw block (:func:`tasks_block_limit`).
    """

    fields: tuple[str, ...]
    readers: Mapping[str, Callable[[Any], tuple[Any, str | None]]] = \
        field(default_factory=lambda: MappingProxyType({}))
    check_list: Callable[[list[dict]], str | None] | None = None
    chars_per_task: int = TASK_BLOCK_CHARS_PER_TASK
    #: The key of the long text field (at most :data:`OBJECTIVE_MAX` characters): the
    #: second of ``fields``. An orchestrate step's tasks name it ``task`` (#1234).
    objective: str = "objective"


#: The research mode's tasks: five strings (:data:`garuda.flows.prompting.TASK_FIELDS`).
RESEARCH_TASKS = TaskSchema(prompting.TASK_FIELDS)


def tasks_block_limit(max_workers: int, schema: TaskSchema = RESEARCH_TASKS) -> int:
    """The longest raw ``tasks`` block :func:`validate_tasks` reads."""
    return min(art.MAX_ARTIFACT_CHARS, max_workers * schema.chars_per_task)


def validate_tasks(text: str, max_workers: int,
                   schema: TaskSchema = RESEARCH_TASKS) -> tuple[list[dict] | None, str | None]:
    """A ``tasks`` block as redacted tasks, or why it is invalid (Garuda's words only).

    Never raises on what the lead wrote: a block longer than
    :func:`tasks_block_limit` is refused before parsing, and any parse failure
    (deep nesting included) is an invalid block. ``schema`` names the keys of a
    task (:class:`TaskSchema`; the research mode's by default).
    """
    if not isinstance(text, str):
        return None, "the tasks block cannot be read"
    limit = tasks_block_limit(max_workers, schema)
    if len(text) > limit:
        return None, (f"the tasks block is {len(text)} characters; at most "
                      f"{limit} for {max_workers} tasks")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError, MemoryError):
        return None, "the tasks block is not valid JSON"
    if not isinstance(data, list) or not data:
        return None, "the tasks block must be a non-empty JSON list of task objects"
    if len(data) > max_workers:
        return None, (f"the tasks block lists {len(data)} tasks; at most {max_workers} may run "
                      "in one round")
    keys = set(schema.fields)
    texts = [key for key in schema.fields if key not in schema.readers]
    seen: set[str] = set()
    out = []
    for number, item in enumerate(data, 1):
        if not isinstance(item, dict) or set(item) != keys:
            return None, (f"task {number} must be an object with exactly the keys "
                          f"{', '.join(schema.fields)}")
        if any(not isinstance(item[key], str) or not item[key].strip() for key in texts):
            return None, f"task {number} has an empty or non-string value"
        if not all(_encodable(item[key]) for key in texts):
            return None, f"task {number} has text that is not valid Unicode (a lone surrogate)"
        if not TASK_ID.fullmatch(item["id"]):
            return None, (f"task {number} has an invalid id (lower-case letters, digits and "
                          "hyphens, starting with a letter or digit, at most 32 characters)")
        if item["id"] in seen:
            return None, f"task {number} repeats the id of an earlier task"
        seen.add(item["id"])
        if len(item[schema.objective]) > OBJECTIVE_MAX:
            what = ("an objective" if schema.objective == "objective"
                    else f"a {schema.objective}")
            return None, f"task {number} has {what} longer than {OBJECTIVE_MAX} characters"
        for key in texts[2:]:
            if len(item[key]) > FIELD_MAX:
                return None, f"task {number} has a {key} longer than {FIELD_MAX} characters"
        read: dict[str, Any] = {}
        for key, reader in schema.readers.items():
            try:
                read[key], why = reader(item[key])
            except Exception:  # a reader bug is an invalid block, never a raise
                read[key], why = None, f"has a {key} that cannot be read"
            if why:
                return None, f"task {number} {why}"
        out.append({"id": item["id"], **{key: read[key] if key in read
                                         else redact_text(item[key])[0]
                                         for key in schema.fields[1:]}})
    if schema.check_list is not None:
        try:
            why = schema.check_list(out)
        except Exception:
            why = "the tasks block cannot be read"
        if why:
            return None, why
    return out, None


def task_digest(task: dict) -> str:
    return "sha256:" + hashlib.sha256(
        json.dumps(task, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def progress_path(flow_dir: Path, step_id: str, attempt: int) -> Path:
    return flow_dir / "progress" / f"{step_id}-{attempt}{PROGRESS_SUFFIX}"


def read_progress(path: Path) -> list[dict]:
    """The records of one progress file (bounded; a malformed line is skipped)."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_PROGRESS_BYTES + 1)
    except FileNotFoundError:
        return []
    lines = data[:MAX_PROGRESS_BYTES].splitlines()
    if len(data) > MAX_PROGRESS_BYTES and lines:
        lines.pop()
    out = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def _scratch_written(path: Path) -> bool:
    """Whether a session left anything in its scratch directory (unreadable counts)."""
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is not None
    except OSError:
        return True


def _settles_interruption(runner) -> bool:
    """Whether an interrupted owned attempt can settle as a resumable stop (#1172): a
    checked flow with its evidence, or a dashboard flow without checks (part 3), as
    for a role step (:meth:`garuda.flows.engine.FlowRunner._run_step`)."""
    return (getattr(runner, "owned_delegate", False)
            and ((runner.verification_cli_checks is not None and runner._evidence is not None)
                 or (runner.owned_flow and runner.verification_request is None)))


async def _owned_boundary(runner, lease, step_id: str, attempt: int) -> dict | None:
    """The attempt's one evidence boundary, after every session closed (#1172)."""
    from garuda.flows.engine import FlowStopped
    from garuda.runtime.process_supervision import CleanupUncertain

    if runner._evidence is None:
        return None
    try:
        boundary = await runner._evidence.boundary(runner._evidence_count, step_id, attempt)
    except CleanupUncertain:
        await lease.stop_heartbeat()
        raise
    except Exception as exc:
        # Every session is proved closed, but evidence publication is not. No
        # later candidate may be verified from this attempt.
        await lease.stop_heartbeat()
        raise FlowStopped("flow.evidence_unavailable",
                          "complete attempt evidence could not be published",
                          step=step_id) from exc
    runner._evidence_count += 1
    return boundary


class _Quarantine(Exception):
    """A session's launch left its harness unproved gone; the attempt is quarantined."""

    def __init__(self, exc: BaseException, role: str):
        super().__init__(str(exc))
        self.exc = exc
        self.role = role


class _Delegate:
    """One attempt of a delegate step.

    A subclass (:mod:`garuda.flows.delegate_edit`) changes the task keys
    (:attr:`task_schema`), a worker's prompt (:meth:`worker_prompt`) and approved
    kinds (:attr:`worker_kinds`), and adds fields to a worker's record
    (:meth:`_worker_record`'s ``extra``).
    """

    #: The keys of one task (:class:`TaskSchema`).
    task_schema: TaskSchema = RESEARCH_TASKS
    #: ACP tool kinds a worker session approves without a person.
    worker_kinds: tuple = WORKER_KINDS

    def __init__(self, runner, step: dict, done: list[dict], *, attempt: int, plans):
        from garuda.flows.engine import step_limits

        self.runner = runner
        self.step = step
        self.done = done
        self.attempt = attempt
        self.settings = dict(step["delegate"])
        self.lead_plan, self.worker_plan, self.citer_plan = plans
        self.max_turns = self.settings["max_rounds"] + 1
        self.limits = step_limits(runner.flow, step, protections=runner.protections)
        self.progress = progress_path(runner.dir, step["id"], attempt)
        self.scratch_root = runner.dir / "delegate" / f"{step['id']}-{attempt}"
        ceiling = (self.worker_plan.harness or {}).get("max_parallel")
        self.slots = min(self.settings["max_workers"],
                         ceiling if isinstance(ceiling, int) and ceiling > 0
                         else self.settings["max_workers"])
        self.inputs: list = []
        self.attached: dict = {}
        self.version: str | None = None
        #: What the step has so far: the latest plan ref, the rounds' tasks and workers.
        self.plan_ref: dict | None = None
        self.issued: list[tuple[int, list[dict]]] = []
        self.workers: list[dict] = []
        self.rounds: list[dict] = []
        self.members: list[dict] = []
        self.outcomes: list = []
        self.first_prompt: tuple[str, list] | None = None
        self.final: dict | None = None
        self.summary_ref: dict | None = None
        self.limit_cause: dict | None = None
        #: The citation pass (a citer is set): its record for the receipt.
        self.citation: dict | None = None
        # Earlier attempts' settled records, reused while this attempt follows them.
        self.reuse_leads: dict[int, dict] = {}
        self.reuse_workers: dict[tuple[int, str], dict] = {}
        self.reuse_citer: dict | None = None
        self.reusing = True
        #: An owned attempt (``approvals.owned_delegate`` in a checked flow, #1172): the
        #: flow's lease, each launched session's proved closure, and whether any
        #: launched session ended without one (its attempt then never settles).
        self.owned = bool(getattr(runner, "owned_delegate", False))
        self.lease = None
        self.closures: list[dict] = []
        self.unproved = False
        #: The stop of the first session whose closure was not proved: it decides the
        #: attempt even when a sibling worker of the round fails on the quarantined lease.
        self.unproved_stop = None

    # -- records -----------------------------------------------------------------------

    def context_digest(self) -> str:
        """What a reusable lead turn or worker depends on beyond its own turn: the
        delegate settings, the step's prompt, the lead and worker roles, the task and
        the inputs (by digest). The citer is left out (its pass has its own digest,
        :meth:`citer_context`), so adding, removing or changing it keeps the research
        reusable and a definition without one keeps its earlier digest."""
        return "sha256:" + hashlib.sha256(json.dumps({
            "delegate": {k: v for k, v in self.settings.items() if k != "citer"},
            "prompt": self.step.get("prompt"),
            "roles": [[plan.role, plan.runtime_id, plan.model_id, plan.effort]
                      for plan in (self.lead_plan, self.worker_plan)],
            "task": self.runner.task,
            "inputs": [[ref.type, ref.digest] for ref, _ in self.inputs]},
            sort_keys=True).encode("utf-8")).hexdigest()

    def citer_context(self) -> str | None:
        """What a settled citation pass depends on besides its inputs: the citer role
        (name, harness, model, effort). ``None`` without a citer."""
        plan = self.citer_plan
        if plan is None:
            return None
        return "sha256:" + hashlib.sha256(json.dumps(
            [plan.role, plan.runtime_id, plan.model_id, plan.effort]).encode("utf-8")).hexdigest()

    def citer_inputs(self, uncited: dict) -> dict:
        """What the citer works from, by digest: the uncited summary and every finished
        worker's notes (by label, sorted, so the order workers finished in never matters)."""
        return {"summary": (uncited or {}).get("digest"),
                "notes": sorted([w["label"], (w.get("output") or {}).get("digest")]
                                for w in self.workers if w["status"] == "done")}

    def load_earlier(self) -> None:
        """Reusable records: only the latest earlier attempt's, which hold its whole
        chain (it copied every record it reused), and only when it ran with the same
        context and its workspace check did not withdraw it."""
        rows: list[dict] = []
        for earlier in range(self.attempt - 1, 0, -1):
            found = self._earlier_rows(earlier)
            if found is not None:
                rows = found
                break
        start = next((row for row in rows if row.get("event") == "start"), None)
        if (start is None or start.get("context") != self.context_digest()
                or any(row.get("event") == "withdrawn" for row in rows)):
            return
        for row in rows:
                if row.get("event") == "lead" and row.get("status") == "settled" \
                        and type(row.get("turn")) is int:
                    self.reuse_leads[row["turn"]] = row
                elif row.get("event") == "worker" and row.get("status") in ("done", "failed") \
                        and type(row.get("round")) is int and isinstance(row.get("task"), str):
                    self.reuse_workers[(row["round"], row["task"])] = row
                elif row.get("event") == "citer" and row.get("status") == "settled" \
                        and isinstance(row.get("summary"), dict):
                    self.reuse_citer = row

    def _earlier_rows(self, earlier: int) -> list[dict] | None:
        """An earlier attempt's progress records, or None when it has none (the next
        earlier attempt is looked at). An editing step locked to its copies (#1183)
        returns ``[]`` for records it cannot trust: nothing is reused."""
        return read_progress(progress_path(self.runner.dir, self.step["id"], earlier)) or None

    def record(self, entry: dict) -> None:
        from garuda.flows.engine import _append, _now

        self.progress.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _append(self.progress, {**entry, "at": _now()})

    @staticmethod
    def _copy(row: dict) -> dict:
        """An earlier attempt's record as this attempt reuses it: a fresh ``at``, the
        original's kept as ``settled_at``."""
        return {**row, "reused_from": row.get("attempt"),
                "settled_at": row.get("settled_at", row.get("at"))}

    async def _record(self, entry: dict) -> None:
        from garuda.flows.engine import _settled_sync

        await _settled_sync(self.record, entry)

    async def _record_settled(self, entry: dict) -> None:
        """A progress record written on the way to a settled outcome: a failure to
        write it is not raised (the receipt still settles the attempt; a later
        attempt then reuses less)."""
        try:
            await self._record(entry)
        except Exception:  # noqa: BLE001
            _reraise_cancellation()

    def _load(self, ref: dict) -> str:
        return art.load(self.runner.dir, art.ArtifactRef.from_dict(ref),
                        workspace_version=self.version)

    # -- sessions ----------------------------------------------------------------------

    def _scratch(self, label: str) -> Path:
        (self.runner.dir / "delegate").mkdir(mode=0o700, exist_ok=True)
        self.scratch_root.mkdir(mode=0o700, exist_ok=True)
        path = self.scratch_root / label
        path.mkdir(mode=0o700)
        return path

    def capacity_wait(self) -> _CapacityWait:
        """A lead session's or a round's capacity wait: :data:`CAPACITY_WAIT_SEC`, or
        the step's own ``deadline_min`` when shorter, from the first refusal."""
        budget = CAPACITY_WAIT_SEC
        if self.limits is not None and self.limits.deadline_sec:
            budget = min(budget, self.limits.deadline_sec)
        return _CapacityWait(budget)

    async def _launch(self, launch, *, wait: _CapacityWait, slots=None):
        """The launcher's result. A launch refused for harness capacity gives its
        round slot back and tries again while ``wait`` (shared by a round's workers)
        has time left, then fails with Garuda's reason; the wait is cancellable.
        Anything else the launcher raises is a :class:`_LaunchError`."""
        from garuda.flows.engine import StepCleanupUnproved, StepResult
        from garuda.runtime.capacity import CapacityUnavailable
        from garuda.runtime.roles import RoleRefused

        while True:
            try:
                if slots is None:
                    return await self._call(launch)
                async with slots:
                    return await self._call(launch)
            except CapacityUnavailable:
                left = wait.left()
                if left <= 0:
                    return StepResult("", False, "", error=(
                        f"no {launch.role_plan.runtime_id} capacity became free before the "
                        "wait for capacity ended"), error_code=CAPACITY_CODE)
            except _LaunchError:
                raise
            except (RoleRefused, StepCleanupUnproved) as exc:
                raise _Quarantine(exc, launch.role_plan.role) from exc
            except Exception as exc:
                raise _LaunchError(exc) from exc
            await _sleep(min(CAPACITY_POLL_SEC, max(left, 0.0)))

    async def _call(self, launch):
        """One launch. An owned session (#1172) returns only with its closure proved and
        recorded; a refusal before its worker started is a failed session with the
        refusal's code (as an in-process harness's proved start refusal is)."""
        if not launch.require_owned:
            return await self.runner.launcher(launch)
        from garuda.flows.engine import StepResult
        from garuda.flows.launch import start_refusal
        from garuda.runtime.capacity import CapacityUnavailable
        from garuda.runtime.owned_role import StepInterrupted
        from garuda.runtime.roles import RoleRefused

        try:
            outcome = await self.runner.launcher(launch)
        except StepInterrupted as exc:
            # Its worker tree closed under the signal: kept for an interrupted receipt.
            await self._prove_closure(launch, exc.result, interrupted=True)
            raise
        except CapacityUnavailable:
            raise  # refused before its worker started: no session
        except RoleRefused as exc:
            if exc.harness_closed is not True:
                self.unproved = True
                raise
            if not isinstance(getattr(exc, "result", None), StepResult):
                # Refused before its worker started (prepare_owned_step): no session.
                refusal = start_refusal(exc)
                return StepResult("", False, "", error=f"{refusal['code']}: {refusal['message']}",
                                  refusal=refusal)
            # Refused after its worker tree was proved closed (flow.authority_changed).
            outcome = exc.result
        except BaseException as exc:
            # Only a session cancelled while its container was being prepared, with
            # everything it had started proved gone, says so (#1253).
            if getattr(exc, "nothing_started", False) is not True:
                self.unproved = True
            raise
        await self._prove_closure(launch, outcome)
        return outcome

    def _contained(self, launch) -> bool:
        """Whether an owned session's closure must prove its Docker containers gone: never
        here, where no role is read-only (an orchestrate step's may be, #1253)."""
        return False

    def _session_directory(self, launch):
        """The directory an owned session's closure must name as its own
        (``session_workspace_identity``): its scratch directory. An editing step
        names the copy its progress file recorded for the session instead
        (:meth:`garuda.flows.delegate_edit._EditDelegate._session_directory`)."""
        return launch.workspace

    async def _prove_closure(self, launch, outcome, *, interrupted: bool = False) -> None:
        """Verify and record an owned session's bound closure (#1172). Unproved, the
        flow's heartbeat stops (its lease stays quarantined) and the attempt never
        settles: a launch error that propagates, or, for an interrupted session, the
        cancellation itself."""
        from garuda.flows.engine import FlowStopped

        try:
            try:
                # Read without awaiting, so a second signal cannot leave a closed
                # session unrecorded (an editing step reads one bounded progress file).
                directory = self._session_directory(launch)
                if directory is None:
                    raise OSError("not the session's recorded directory")
                info = os.stat(directory)
                scratch = [info.st_dev, info.st_ino]
            except OSError:
                scratch = [-1, -1]  # its scratch directory is gone: never proved
            closure = self.runner._closed_step(outcome, self.step, self.attempt,
                                               interrupted=interrupted,
                                               session_step=launch.step_id,
                                               session_workspace=scratch,
                                               contained=self._contained(launch))
        except FlowStopped as stop:
            self.unproved = True
            if self.unproved_stop is None:
                self.unproved_stop = stop
            await self.lease.stop_heartbeat()
            if interrupted:
                return
            raise _LaunchError(stop) from None
        self.closures.append({"label": launch.step_id.partition(":")[2],
                              "session_id": outcome.session_id, "closure": closure,
                              **({"interrupted": True} if interrupted else {})})
        if interrupted:
            # Its worker and every descendant are proved closed: its session record
            # reads cancelled, not running, whether the attempt then settles as
            # ``flow.interrupted`` or the cancellation stands (as a plain owned
            # step's does, :func:`garuda.flows.engine._settle_interrupted_step`).
            from garuda.flows.engine import _settle_interrupted_step, _settled_sync

            await _settled_sync(_settle_interrupted_step, self.runner.store,
                                outcome.session_id, complete_on_cancel=True)

    async def session(self, label: str, plan, prompt: str, *, approve: tuple, turns=None,
                      wait: _CapacityWait | None = None, slots=None):
        """Run one session in its own empty scratch directory: ``(outcome, wrote)``."""
        from garuda.flows.engine import StepLaunch, _settled_sync

        scratch = await _settled_sync(self._scratch, label)
        launch = StepLaunch(
            flow_session=self.runner.flow_session, step_id=f"{self.step['id']}:{label}",
            role=plan.role, role_plan=plan, prompt=prompt, workspace=str(scratch),
            capability=None, attempt=self.attempt, no_edits=False, store=self.runner.store,
            limits=self.limits, turns=turns, approve_kinds=approve,
            harness_mode=plan.harness_mode)
        outcome = await self._owned_launch(launch, wait=wait, slots=slots)
        self.outcomes.append(outcome)
        return outcome, await _settled_sync(_scratch_written, scratch)

    async def _owned_launch(self, launch, *, wait=None, slots=None):
        """Launch one session; an owned attempt's (#1172) as an owned worker.

        The owned worker runs in the session's own directory (a scratch directory,
        or an editing step's copy), borrowing the flow's lease through its own
        capability, revoked on every exit; no approval handler, so every ask its
        role or approved kinds do not cover is denied, as in-process."""
        if self.owned:
            # A dashboard flow's session (#1172 part 3) is bound to the operation: the
            # lent workspace must still be the admitted one, and its closure names
            # the operation. The dashboard's approval broker is never attached: every
            # ask outside the approved kinds is denied, as from a terminal.
            binding = self.runner.operation_binding
            execution = self.runner.execution_workspace
            launch = replace(
                launch, require_owned=True, delegate_session=True,
                capability=self.lease.delegate(
                    f"{self.runner.flow_session}:{launch.step_id}:{self.attempt}"),
                runtime_catalog=self.runner.runtime_catalog,
                authority_sources=self.runner.configuration_sources,
                workspace_identity=(execution["identity"] if execution else
                                    binding["workspace_identity"] if binding else None),
                operation_id=binding["operation_id"] if binding else None)
        try:
            return await self._launch(launch, wait=wait or self.capacity_wait(), slots=slots)
        finally:
            if self.owned and launch.capability is not None:
                self.lease.revoke(launch.capability)

    async def _cause(self, outcome):
        from garuda.flows.engine import _settled_sync

        return await _settled_sync(self.runner._step_cause, outcome)

    def _member(self, label: str, plan, outcome, *, outputs=(), status: str,
                reason: str | None = None, reused: int | None = None,
                session_id: str | None = None) -> dict:
        sid = session_id if outcome is None else (outcome.session_id or None)
        member = {"role": label, "role_name": plan.role, "session_id": sid,
                  "success": status in ("done", "settled"), "status": status,
                  "outputs": list(outputs), "role_plan": plan.record()}
        if reason:
            member["reason"] = reason
        if reused is not None:
            member["reused_from"] = reused
        self.members.append(member)
        return member

    # -- the lead ----------------------------------------------------------------------

    def lead_prompt(self, turn: int, note: str | None, sizes: list) -> str:
        notes = [(w["label"], self._load(w["output"])) for w in self.workers
                 if w["status"] == "done"]
        failed = [(w["label"], w["reason"]) for w in self.workers if w["status"] == "failed"]
        return prompting.assemble_lead(
            task=self.runner.task, flow=self.runner.name, step=self.step,
            role=self.lead_plan.role, inputs=self.inputs, turn=turn, max_turns=self.max_turns,
            max_workers=self.settings["max_workers"],
            plan=self._load(self.plan_ref) if self.plan_ref else None, issued=self.issued,
            notes=notes, failed=failed, note=note, attached=self.attached, sizes=sizes)

    def parse_lead(self, reply: str, turn: int) -> tuple[dict | None, tuple[str, str] | None]:
        """The lead's decision, or ``(code, problem)`` in Garuda's words."""
        first, last = turn == 1, turn == self.max_turns
        try:
            found = art.extract(reply, types=ARTIFACTS + ("tasks",))
        except art.ArtifactError as exc:
            return None, (exc.code, "its artifact blocks are malformed (a stray or unclosed "
                          "<garuda-artifact> tag)")
        tasks, summary = found.get("tasks"), found.get("summary")
        expected = OUTPUT_STOP if last else TASKS_STOP
        for kind in ("plan", "tasks", "summary"):
            if found.get(kind) is not None and not _encodable(found[kind]):
                return None, (TASKS_STOP if kind == "tasks" else expected,
                              f"its {kind} block has text that is not valid Unicode "
                              "(a lone surrogate)")
        if tasks is not None and summary is not None:
            return None, (expected, "it has both a tasks block and a summary block; give "
                          "exactly one")
        if first and tasks is None:
            return None, (TASKS_STOP, "the first turn must delegate: give a tasks block"
                          + (", not a summary block" if summary is not None else ""))
        if last and summary is None:
            return None, (OUTPUT_STOP, "this is the last turn: give a summary block"
                          + (", not a tasks block" if tasks is not None else ""))
        if tasks is None and summary is None:
            return None, (OUTPUT_STOP, "it has neither a tasks block nor a summary block")
        decision: dict[str, Any] = {"plan": found.get("plan")}
        if tasks is not None:
            valid, why = validate_tasks(tasks, self.settings["max_workers"], self.task_schema)
            if why:
                return None, (TASKS_STOP, why)
            decision.update(decision="tasks", tasks=valid)
        else:
            size = len(summary) if len(summary) > 4 * art.MAX_ARTIFACT_CHARS \
                else len(redact_text(summary)[0])
            if size > art.MAX_ARTIFACT_CHARS:
                return None, ("flow.artifact_too_large", f"its summary block is {size} "
                              f"characters (at most {art.MAX_ARTIFACT_CHARS})")
            decision.update(decision="summary", summary=summary)
        return decision, None

    async def lead_turn(self, turn: int):
        """Run (or reuse) lead turn ``turn``: its progress record, or a stop."""
        step_id = self.step["id"]
        reused = self.reuse_leads.get(turn) if self.reusing else None
        if reused is not None and self._reusable_lead(reused):
            reused = self._copy(reused)
            await self._record_settled(reused)
            self._member(f"lead-{turn}", self.lead_plan, None, status="settled",
                         reused=reused.get("attempt"),
                         session_id=(reused.get("session_ids") or [None])[-1],
                         outputs=[ref for ref in (reused.get("plan"), reused.get("summary"))
                                  if ref])
            return reused, None
        self.reusing = False
        note, sessions = None, []
        for tries in (0, 1):
            label = f"lead-{turn}" + ("-repair" if tries else "")
            sizes: list[dict] = []
            try:
                prompt = self.lead_prompt(turn, note, sizes)
            except art.ArtifactError as exc:
                return None, _stopped(exc.code, str(exc), step_id)
            except Exception as exc:  # noqa: BLE001 - recorded text never unsettles the step
                _reraise_cancellation()
                return None, _stopped("flow.step_failed", f"the prompt for lead turn {turn} "
                                      f"could not be built ({type(exc).__name__})", step_id)
            if self.first_prompt is None:
                self.first_prompt = (prompt, sizes)
            outcome, wrote = await self.session(label, self.lead_plan, prompt, approve=())
            sessions.append(outcome.session_id)
            try:
                handled = await self._lead_reply(turn, tries, label, outcome, wrote, sessions)
            except Exception as exc:  # noqa: BLE001 - a lead's reply never unsettles the step
                _reraise_cancellation()
                await self._record_settled({"event": "lead", "turn": turn,
                                            "attempt": self.attempt, "status": "failed",
                                            "session_ids": sessions,
                                            "reason": "flow.step_failed"})
                return None, _stopped("flow.step_failed", f"Garuda could not handle the reply "
                                      f"of lead turn {turn} ({type(exc).__name__})", step_id)
            if handled[0] == "done":
                return handled[1], handled[2]
            note = handled[1]
        raise AssertionError("the repair session always settles the turn")

    async def _lead_reply(self, turn: int, tries: int, label: str, outcome, wrote: bool,
                          sessions: list):
        """One lead session's reply: ``("done", record, stop)`` or ``("repair", note)``."""
        from garuda.flows.engine import _failed, _liveness_stop, _settled_sync

        step_id = self.step["id"]
        repaired = bool(tries)
        what = f"lead turn {turn} of step {step_id}"
        stop = None
        if not outcome.success:
            cause = await self._cause(outcome)
            if outcome.refusal is not None:
                stop = _stopped(outcome.refusal["code"], outcome.refusal["message"], step_id)
                stop.settled_refusal = True
            elif outcome.quota_wait or self.runner._limit_pause(self.lead_plan, cause):
                stop = _stopped("flow.quota_wait", _failed(what, outcome, cause), step_id,
                                cause)
            else:
                stop = _liveness_stop(what, outcome, self.limits, step_id, cause,
                                      self.runner._resume_hint()) \
                    or await _settled_sync(self.runner._infra_stop, step_id,
                                           _failed(what, outcome, cause), cause) \
                    or _stopped("flow.step_failed", _failed(what, outcome, cause), step_id,
                                cause)
        elif wrote:
            stop = _stopped("flow.step_failed", f"{what} wrote to its scratch directory; "
                            "its reply is withheld", step_id)
        if stop is not None:
            self._member(label, self.lead_plan, outcome, status="failed",
                         reason=stop.code)
            await self._record_settled({"event": "lead", "turn": turn,
                                        "attempt": self.attempt, "status": "failed",
                                        "session_ids": sessions, "reason": stop.code})
            return "done", None, stop
        try:
            decision, problem = self.parse_lead(outcome.output, turn)
        except Exception:  # noqa: BLE001 - the lead's reply never escapes the step
            _reraise_cancellation()
            decision, problem = None, (OUTPUT_STOP if turn == self.max_turns
                                       else TASKS_STOP, "it could not be read")
        if problem is None:
            member = self._member(label, self.lead_plan, outcome, status="settled")
        else:
            self._member(label, self.lead_plan, outcome, status="invalid",
                         reason=problem[0])
            if tries:
                await self._record_settled({"event": "lead", "turn": turn,
                                            "attempt": self.attempt, "status": "invalid",
                                            "session_ids": sessions, "reason": problem[0]})
                return "done", None, _stopped(
                    problem[0], f"the lead's reply on turn {turn} could not be used after "
                    f"one repair: {problem[1]}", step_id)
            return "repair", (f"[garuda] Your last reply could not be used: {problem[1]}. "
                              "Reply again in full, ending with the blocks described above.")
        record: dict[str, Any] = {"event": "lead", "turn": turn, "attempt": self.attempt,
                                  "status": "settled", "session_ids": sessions,
                                  "decision": decision["decision"], "repaired": repaired,
                                  "plan": None, "summary": None}
        stored = await self._store_lead(decision, turn, sessions[-1])
        if isinstance(stored, BaseException):
            return "done", None, stored
        record.update(stored)
        member["outputs"] = [ref for ref in (record["plan"], record["summary"]) if ref]
        if decision["decision"] == "tasks":
            record["tasks"] = decision["tasks"]
            record["task_digests"] = {t["id"]: task_digest(t) for t in decision["tasks"]}
        await self._record_settled(record)
        return "done", record, None

    def _reusable_lead(self, row: dict) -> bool:
        if row.get("decision") == "summary":
            return isinstance(row.get("summary"), dict)
        if row.get("decision") != "tasks":
            return False
        tasks, why = validate_tasks(json.dumps(row.get("tasks")), self.settings["max_workers"],
                                    self.task_schema)
        return why is None and tasks == row.get("tasks")

    async def _store_lead(self, decision: dict, turn: int, session_id: str):
        from garuda.flows.engine import _settled_sync

        out: dict[str, Any] = {}
        try:
            if decision.get("plan"):
                ref = await _settled_sync(
                    art.store, self.runner.dir, type="plan", content=decision["plan"],
                    step=f"{self.step['id']}-lead-{turn}", session_id=session_id,
                    attempt=self.attempt, workspace_version=self.version)
                out["plan"] = ref.to_dict()
            if decision["decision"] == "summary":
                ref = await _settled_sync(
                    art.store, self.runner.dir, type="summary", content=decision["summary"],
                    step=self.step["id"], session_id=session_id, attempt=self.attempt,
                    workspace_version=self.version)
                out["summary"] = ref.to_dict()
        except art.ArtifactError as exc:
            return _stopped(exc.code, str(exc), self.step["id"])
        except Exception as exc:  # noqa: BLE001 - settled as a failed step, never unsettled
            _reraise_cancellation()
            return _stopped("flow.step_failed", f"the lead's output could not be stored "
                            f"({type(exc).__name__})", self.step["id"])
        return out

    # -- the workers -------------------------------------------------------------------

    def worker_prompt(self, label: str, task: dict) -> str:
        """One worker's prompt (its assignment, fenced)."""
        return prompting.assemble_worker(task=self.runner.task, flow=self.runner.name,
                                         step=self.step, role=self.worker_plan.role,
                                         label=label, brief=task)

    async def worker(self, turn: int, task: dict, digest: str, *, wait: _CapacityWait,
                     slots=None) -> dict:
        """One worker: its settled record whatever its reply holds (only a launcher
        failure, a quarantine or a cancellation leaves without one)."""
        from garuda.flows import long_step

        label = f"r{turn}-{task['id']}"
        try:
            prompt = self.worker_prompt(label, task)
            spec = long_step.turn_spec(step=label, attempt=self.attempt, outputs=["notes"],
                                       run=None, progress_path=None, baseline_session=None)
        except Exception:  # noqa: BLE001 - the lead's task text never unsettles the step
            _reraise_cancellation()
            return await self._worker_record(turn, task, digest, label, None, "failed",
                                             "its assignment could not be prepared")
        outcome, wrote = await self.session(label, self.worker_plan, prompt,
                                            approve=self.worker_kinds, turns=spec,
                                            wait=wait, slots=slots)
        try:
            return await self._worker_reply(turn, task, digest, label, outcome, wrote)
        except Exception:  # noqa: BLE001 - a worker's reply never unsettles the step
            _reraise_cancellation()
            return await self._worker_record(turn, task, digest, label, outcome, "failed",
                                             "its reply could not be read")

    async def _worker_record(self, turn, task, digest, label, outcome, status, reason, *,
                             ref=None, cause=None, infra=False, extra=None) -> dict:
        record = {"event": "worker", "round": turn, "task": task["id"], "label": label,
                  "digest": digest, "attempt": self.attempt,
                  "session_id": (outcome.session_id or None) if outcome is not None else None,
                  "status": status, "reason": reason, "output": ref, **(extra or {})}
        if status == "quota" and cause:
            record["cause"] = cause
        if infra:
            # A network, provider or harness-crash failure (#1051; only with infra_wait on).
            record["infra"], record["cause"] = True, cause
        self._member(label, self.worker_plan, outcome, status=status, reason=reason,
                     outputs=[ref] if ref else [])
        await self._record_settled(record)
        return record

    async def _worker_reply(self, turn, task, digest, label, outcome, wrote) -> dict:
        from garuda.flows import infra_wait
        from garuda.flows.engine import LIMIT_CAUSE_CODES

        status, reason, ref, cause, infra = "failed", None, None, None, False
        if not outcome.success:
            cause = await self._cause(outcome)
            if outcome.quota_wait or (cause or {}).get("code") in LIMIT_CAUSE_CODES:
                status, reason = "quota", "stopped by a usage limit"
            elif outcome.liveness in ("deadline", "silence") and self.limits is not None:
                reason = ("ran past its deadline" if outcome.liveness == "deadline"
                          else "was silent past its silence limit")
            elif outcome.refusal is not None:
                reason = f"its harness refused to start ({outcome.refusal['code']})"
            elif outcome.error_code == CAPACITY_CODE:
                reason = "no harness capacity became free"
            else:
                reason = "its session failed"
                infra = (self.runner._infra_wait_on()
                         and infra_wait.transient_cause(cause))
        elif wrote:
            reason = "it wrote to its scratch directory, so its notes are withheld"
        else:
            ref, reason = await self._notes(outcome, label)
            status = "done" if ref is not None else "failed"
        return await self._worker_record(turn, task, digest, label, outcome, status, reason,
                                         ref=ref, cause=cause, infra=infra)

    async def _notes(self, outcome, label: str) -> tuple[dict | None, str | None]:
        """The stored notes ref of a worker's reply, or why there is none."""
        from garuda.flows.engine import _settled_sync

        try:
            notes = art.extract(outcome.output).get("notes")
        except art.ArtifactError:
            return None, "its notes block was malformed"
        if notes is None:
            return None, "it gave no notes block"
        if not _encodable(notes):
            return None, "its notes have text that is not valid Unicode (a lone surrogate)"
        if len(notes) > art.MAX_ARTIFACT_CHARS:
            return None, (f"its notes were {len(notes)} characters (at most "
                          f"{prompting.DELEGATE_NOTES_MAX})")
        size = len(redact_text(notes)[0])
        if size > prompting.DELEGATE_NOTES_MAX:
            return None, (f"its notes were {size} characters (at most "
                          f"{prompting.DELEGATE_NOTES_MAX})")
        try:
            ref = await _settled_sync(
                art.store, self.runner.dir, type="notes", content=notes,
                step=f"{self.step['id']}-{label}", session_id=outcome.session_id,
                attempt=self.attempt, workspace_version=self.version)
        except art.ArtifactError as exc:
            return None, f"its notes could not be stored ({exc.code})"
        return ref.to_dict(), None

    async def run_round(self, turn: int, lead: dict) -> Any:
        """Run round ``turn``'s workers (those without a reusable record); a stop or None."""
        tasks, digests = lead["tasks"], lead.get("task_digests") or {}
        reusable = {}
        if lead.get("reused_from") is not None:
            recorded = {t["id"]: self.reuse_workers.get((turn, t["id"])) for t in tasks}
            recorded = {k: v for k, v in recorded.items()
                        if v is not None and v.get("digest") == digests.get(k)
                        and (v.get("status") == "failed" or isinstance(v.get("output"), dict))}
            complete = len(recorded) == len(tasks)
            if not (complete and all(v["status"] == "failed" for v in recorded.values())):
                reusable = recorded  # a round that wholly failed runs again in full
        slots = asyncio.Semaphore(self.slots)
        wait = self.capacity_wait()  # one budget for the round, from its first refusal

        async def one(task):
            row = reusable.get(task["id"])
            if row is not None:
                row = self._copy(row)
                await self._record_settled(row)
                self._member(row["label"], self.worker_plan, None, status=row["status"],
                             reason=row.get("reason"), reused=row.get("attempt"),
                             session_id=row.get("session_id"),
                             outputs=[row["output"]] if row.get("output") else [])
                return row
            return await self.worker(turn, task, digests.get(task["id"]) or task_digest(task),
                                     wait=wait, slots=slots)

        before = len(self.members)
        results = await asyncio.gather(*(one(task) for task in tasks), return_exceptions=True)
        # Members in task order, whichever worker finished first.
        order = {f"r{turn}-{task['id']}": position for position, task in enumerate(tasks)}
        self.members[before:] = sorted(self.members[before:],
                                       key=lambda member: order.get(member["role"], len(order)))
        for item in results:
            if isinstance(item, asyncio.CancelledError):
                raise item
        for item in results:
            if isinstance(item, BaseException):
                raise item
        self.issued.append((turn, tasks))
        self.workers += results
        self.rounds.append({
            "round": turn,
            "lead": {"turn": turn, "session_ids": lead.get("session_ids") or [],
                     "decision": "tasks", "repaired": bool(lead.get("repaired")),
                     **({"reused_from": lead["reused_from"]}
                        if lead.get("reused_from") is not None else {})},
            "tasks": [{"id": t["id"], "digest": digests.get(t["id"]) or task_digest(t)}
                      for t in tasks],
            "workers": [{"task": r["task"], "label": r["label"], "session_id": r.get("session_id"),
                         "status": r["status"], "reason": r.get("reason"),
                         **({"reused_from": r["reused_from"]}
                            if r.get("reused_from") is not None else {})}
                        for r in results]})
        step_id = self.step["id"]
        limited = [r for r in results if r["status"] == "quota"]
        if limited:
            cause = next((r.get("cause") for r in limited if r.get("cause")), None)
            pause = self.runner._limit_pause(self.worker_plan, cause)
            labels = ", ".join(r["label"] for r in limited)
            return _stopped("flow.quota_wait" if pause else "flow.step_failed",
                            f"round {turn} of step {step_id}: {labels} stopped on a usage limit; "
                            f"{self.runner._resume_hint()} runs the unfinished workers again",
                            step_id, cause)
        if all(r["status"] == "failed" for r in results):
            detail = "; ".join(f"{r['label']}: {r['reason']}" for r in results)
            if all(r.get("infra") for r in results):
                # One shared cause (#1051): one infrastructure wait, not N worker failures.
                from garuda.flows.engine import _settled_sync

                stop = await _settled_sync(
                    self.runner._infra_stop, step_id,
                    f"every worker of round {turn} of step {step_id} failed ({detail})",
                    next((r.get("cause") for r in results if r.get("cause")), None))
                if stop is not None:
                    return stop
            return _stopped("flow.step_failed", f"every worker of round {turn} of step "
                            f"{step_id} failed ({detail})", step_id,
                            {"code": "delegate.workers_failed", "detail": detail[:500]})
        return None

    # -- the citation pass -------------------------------------------------------------

    def citer_prompt(self, summary_ref: dict, note: str | None) -> str:
        notes = [(w["label"], self._load(w["output"])) for w in self.workers
                 if w["status"] == "done"]
        return prompting.assemble_citer(
            task=self.runner.task, flow=self.runner.name, step=self.step,
            role=self.citer_plan.role, summary=self._load(summary_ref), notes=notes, note=note)

    @staticmethod
    def parse_citer(reply: str) -> tuple[str | None, tuple[str, str] | None]:
        """The citer's summary, or ``(code, problem)`` in Garuda's words."""
        try:
            found = art.extract(reply)
        except art.ArtifactError as exc:
            return None, (exc.code, "its artifact blocks are malformed (a stray or unclosed "
                          "<garuda-artifact> tag)")
        summary = found.get("summary")
        if summary is None:
            return None, (OUTPUT_STOP, "it has no summary block")
        if not _encodable(summary):
            return None, (OUTPUT_STOP, "its summary block has text that is not valid Unicode "
                          "(a lone surrogate)")
        size = len(summary) if len(summary) > 4 * art.MAX_ARTIFACT_CHARS \
            else len(redact_text(summary)[0])
        if size > art.MAX_ARTIFACT_CHARS:
            return None, ("flow.artifact_too_large", f"its summary block is {size} "
                          f"characters (at most {art.MAX_ARTIFACT_CHARS})")
        return summary, None

    def _citation(self, uncited: dict, status: str, sessions: list, *, repaired: bool = False,
                  reason: str | None = None, summary: dict | None = None,
                  reused: int | None = None) -> dict:
        self.citation = {"role": self.citer_plan.role, "session_ids": list(sessions),
                         "status": status, "repaired": repaired, "reason": reason,
                         "uncited": uncited, "summary": summary,
                         **({"reused_from": reused} if reused is not None else {})}
        return self.citation

    async def cite(self):
        """Run (or reuse) the citation pass of the accepted summary: a stop or None. On
        success the cited summary replaces the lead's as the step's summary output."""
        step_id = self.step["id"]
        uncited = self.summary_ref
        reused = self.reuse_citer
        # A cited summary is reused only for the same citer and the same summary and
        # notes; a record that does not name them (or names others) never is.
        if reused is not None and (reused.get("citer_context") != self.citer_context()
                                   or reused.get("inputs") != self.citer_inputs(uncited)):
            reused = None
        if reused is not None:
            reused = self._copy(reused)
            await self._record_settled(reused)
            sessions = reused.get("session_ids") or []
            self._member("citer", self.citer_plan, None, status="settled",
                         reused=reused.get("attempt"), session_id=(sessions or [None])[-1],
                         outputs=[reused["summary"]])
            self._citation(uncited, "settled", sessions, repaired=bool(reused.get("repaired")),
                           summary=reused["summary"], reused=reused.get("attempt"))
            self.summary_ref = reused["summary"]
            return None
        self.reusing = False
        sessions: list = []
        try:
            return await self._cite_sessions(uncited, sessions)
        except (_Quarantine, _LaunchError):
            raise
        except Exception as exc:  # noqa: BLE001 - every stop of the pass is a recorded failure
            _reraise_cancellation()
            await self._citer_settled("failed", sessions, uncited, reason="flow.step_failed")
            return _stopped("flow.step_failed", "Garuda could not complete the citation pass "
                            f"of step {step_id} ({type(exc).__name__})", step_id)

    async def _cite_sessions(self, uncited: dict, sessions: list):
        """The citer session and its one repair: a stop or None."""
        step_id = self.step["id"]
        note = None
        for tries in (0, 1):
            label = "citer" + ("-repair" if tries else "")
            try:
                prompt = self.citer_prompt(uncited, note)
            except Exception as exc:  # noqa: BLE001 - recorded text never unsettles the step
                _reraise_cancellation()
                code = exc.code if isinstance(exc, art.ArtifactError) else "flow.step_failed"
                await self._citer_settled("failed", sessions, uncited, reason=code,
                                          repaired=bool(tries))
                return _stopped(code, f"the prompt for the citation pass of step {step_id} "
                                f"could not be built ({type(exc).__name__})", step_id)
            outcome, wrote = await self.session(label, self.citer_plan, prompt, approve=())
            sessions.append(outcome.session_id)
            try:
                handled = await self._citer_reply(tries, label, outcome, wrote, sessions,
                                                  uncited)
            except Exception as exc:  # noqa: BLE001 - a citer's reply never unsettles the step
                _reraise_cancellation()
                await self._citer_settled("failed", sessions, uncited,
                                          reason="flow.step_failed", repaired=bool(tries))
                return _stopped("flow.step_failed", "Garuda could not handle the reply of the "
                                f"citation pass of step {step_id} ({type(exc).__name__})",
                                step_id)
            if handled[0] == "done":
                return handled[1]
            note = handled[1]
        raise AssertionError("the repair session always settles the citation pass")

    async def _citer_settled(self, status: str, sessions: list, uncited: dict, *,
                             reason: str | None = None, repaired: bool = False,
                             summary: dict | None = None) -> None:
        self._citation(uncited, status, sessions, repaired=repaired, reason=reason,
                       summary=summary)
        await self._record_settled({"event": "citer", "attempt": self.attempt,
                                    "status": status, "session_ids": list(sessions),
                                    "repaired": repaired, "reason": reason, "summary": summary,
                                    "citer_context": self.citer_context(),
                                    "inputs": self.citer_inputs(uncited)})

    async def _citer_reply(self, tries: int, label: str, outcome, wrote: bool, sessions: list,
                           uncited: dict):
        """One citer session's reply: ``("done", stop_or_None)`` or ``("repair", note)``."""
        from garuda.flows.engine import _failed, _liveness_stop, _settled_sync

        step_id = self.step["id"]
        repaired = bool(tries)
        what = f"the citation pass of step {step_id}"
        stop = None
        if not outcome.success:
            cause = await self._cause(outcome)
            if outcome.refusal is not None:
                stop = _stopped(outcome.refusal["code"], outcome.refusal["message"], step_id)
                stop.settled_refusal = True
            elif outcome.quota_wait or self.runner._limit_pause(self.citer_plan, cause):
                stop = _stopped("flow.quota_wait", _failed(what, outcome, cause), step_id,
                                cause)
            else:
                stop = _liveness_stop(what, outcome, self.limits, step_id, cause,
                                      self.runner._resume_hint()) \
                    or await _settled_sync(self.runner._infra_stop, step_id,
                                           _failed(what, outcome, cause), cause) \
                    or _stopped("flow.step_failed", _failed(what, outcome, cause), step_id,
                                cause)
        elif wrote:
            stop = _stopped("flow.step_failed", f"{what} wrote to its scratch directory; "
                            "its reply is withheld", step_id)
        if stop is not None:
            self._member(label, self.citer_plan, outcome, status="failed", reason=stop.code)
            await self._citer_settled("failed", sessions, uncited, reason=stop.code,
                                      repaired=repaired)
            return "done", stop
        try:
            summary, problem = self.parse_citer(outcome.output)
        except Exception:  # noqa: BLE001 - the citer's reply never escapes the step
            _reraise_cancellation()
            summary, problem = None, (OUTPUT_STOP, "it could not be read")
        if problem is not None:
            self._member(label, self.citer_plan, outcome, status="invalid", reason=problem[0])
            if tries:
                await self._citer_settled("invalid", sessions, uncited, reason=problem[0],
                                          repaired=True)
                return "done", _stopped(problem[0], f"the citation pass of step {step_id} could "
                                        f"not be used after one repair: {problem[1]}", step_id)
            return "repair", (f"[garuda] Your last reply could not be used: {problem[1]}. "
                              "Reply again in full, ending with the summary block.")
        member = self._member(label, self.citer_plan, outcome, status="settled")
        try:
            ref = (await _settled_sync(
                art.store, self.runner.dir, type="summary", content=summary,
                step=f"{step_id}-citer", session_id=outcome.session_id, attempt=self.attempt,
                workspace_version=self.version)).to_dict()
        except art.ArtifactError as exc:
            await self._citer_settled("failed", sessions, uncited, reason=exc.code,
                                      repaired=repaired)
            return "done", _stopped(exc.code, str(exc), step_id)
        except Exception as exc:  # noqa: BLE001 - settled as a failed step, never unsettled
            _reraise_cancellation()
            await self._citer_settled("failed", sessions, uncited, reason="flow.step_failed",
                                      repaired=repaired)
            return "done", _stopped("flow.step_failed", "the cited summary could not be stored "
                                    f"({type(exc).__name__})", step_id)
        member["outputs"] = [ref]
        await self._citer_settled("settled", sessions, uncited, repaired=repaired, summary=ref)
        self.summary_ref = ref
        return "done", None

    # -- the attempt -------------------------------------------------------------------

    async def run(self):
        """Lead turns and worker rounds until a summary or a stop; the stop or None."""
        for turn in range(1, self.max_turns + 1):
            lead, stop = await self.lead_turn(turn)
            if stop is not None:
                return stop
            if lead.get("plan"):
                self.plan_ref = lead["plan"]
            if lead["decision"] == "summary":
                self.summary_ref = lead["summary"]
                self.final = {"turn": turn, "decision": "summary",
                              "session_ids": lead.get("session_ids") or [],
                              "repaired": bool(lead.get("repaired")),
                              **({"reused_from": lead["reused_from"]}
                                 if lead.get("reused_from") is not None else {})}
                if self.citer_plan is not None:
                    return await self.cite()
                return None
            stop = await self.run_round(turn, lead)
            if stop is not None:
                return stop
        raise AssertionError("the last lead turn always summarizes or stops")


async def run_delegate(runner, step: dict, done: list[dict], lease, *, attempt: int) -> dict:
    """Run one attempt of ``step`` (a delegate step) and return its receipt; raise its stop."""
    from garuda.flows.engine import (
        JOURNAL,
        _append,
        _now,
        _settled_sync,
        _stamp,
        _stop_record,
        _timing,
    )
    from garuda.workspace.no_edits import NoEditsGuard

    if runner.require_owned and not getattr(runner, "owned_delegate", False):
        from garuda.flows.engine import DELEGATE_OWNED_REASON, DELEGATE_OWNED_STOP

        raise _stopped(DELEGATE_OWNED_STOP, DELEGATE_OWNED_REASON, step["id"])
    runner._validate_operation_workspace()
    plans = session_plans(runner, step)
    run = _Delegate(runner, step, done, attempt=attempt, plans=plans)
    run.lease = lease
    run.inputs = await runner._inputs(step, done)
    run.attached = await runner._attachments(run.inputs, done)
    run.version = version_before = await runner._version_for_flow()
    guard = await _settled_sync(NoEditsGuard, runner.workspace)
    if guard.before is None:
        # Nothing could show afterwards that the sessions left the workspace alone.
        raise _stopped(UNCHECKABLE_STOP, "the workspace cannot be compared before and after "
                       f"the delegate step ({guard.error}); no session was started", step["id"])
    await _settled_sync(run.load_earlier)
    await _settled_sync(_append, runner.dir / JOURNAL,
                        {"event": "intent", "index": step["index"], "step": step["id"],
                         "attempt": attempt, "at": _now()})
    started = (_stamp(), time.monotonic())
    await run._record({"event": "start", "attempt": attempt, "context": run.context_digest()})
    try:
        try:
            stop = await run.run()
        except (_Quarantine, _LaunchError):
            raise
        except Exception as exc:  # noqa: BLE001 - nothing a session wrote unsettles the step
            _reraise_cancellation()
            if run.unproved_stop is not None:
                raise _LaunchError(run.unproved_stop) from exc  # an unproved session decides
            stop = _stopped("flow.step_failed", "Garuda could not complete the delegate step "
                            f"({type(exc).__name__}); its records so far are kept", step["id"])
    except asyncio.CancelledError:
        # SIGTERM or Ctrl-C of a checked flow (#1172): every session the attempt
        # launched closed with a proved closure, so it settles as a resumable stop;
        # otherwise the cancellation stands and the intent stays unsettled.
        if not run.owned or run.unproved or not _settles_interruption(runner):
            raise
        from garuda.flows.engine import INTERRUPTED_STOP

        task = asyncio.current_task()
        if task is not None:
            task.uncancel()  # settled here; nothing else is cancelled
        checks = " under the original checks" if runner.verification_request is not None else ""
        stop = _stopped(INTERRUPTED_STOP, f"step {step['id']} was interrupted (SIGTERM or "
                        "Ctrl-C) after every session it launched and every descendant were "
                        f"proved closed; {runner._resume_hint()} runs it again{checks}, "
                        "reusing its settled lead turns and workers", step["id"])
    except _LaunchError as exc:
        # The launcher itself failed: as for any step, the attempt keeps its intent
        # without a receipt and a resume quarantines it. A session whose closure was
        # not proved decides it, whichever worker of its round failed first.
        if run.unproved_stop is not None and exc.exc is not run.unproved_stop:
            raise run.unproved_stop from exc.exc
        raise exc.exc from exc.exc.__cause__
    except _Quarantine as exc:
        from garuda.flows.engine import StepCleanupUnproved

        if run.owned:
            await lease.stop_heartbeat()  # nothing proves that harness gone
        if isinstance(exc.exc, StepCleanupUnproved):
            stopped = await runner._quarantine_failed_turn(step, attempt, exc.role, exc.exc,
                                                           started)
        else:
            stopped = await runner._quarantine_start_refusal(step, attempt, exc.role, exc.exc,
                                                             started)
        raise stopped from exc.exc
    check = await _settled_sync(guard.check)
    if not check.unchanged:
        stop = _stopped("flow.no_edits_changed",
                        stray_changes.stop_message(check, runner.workspace, runner._stray_next_step()),
                        step["id"])
        # Nothing this attempt produced is reused by a later one.
        await run._record({"event": "withdrawn", "attempt": attempt,
                           "reason": "flow.no_edits_changed"})
    boundary = await _owned_boundary(runner, lease, step["id"], attempt) if run.owned else None
    outputs = []
    if stop is None:
        if "notes" in step.get("outputs", []):
            outputs += [w["output"] for w in run.workers if w["status"] == "done"]
        outputs.append(run.summary_ref)
    if not check.unchanged:
        for member in run.members:
            member["outputs"] = []
    lead_record = run.lead_plan.record()
    receipt: dict[str, Any] = {
        "index": step["index"], "step": step["id"], "kind": "delegate",
        "delegate": dict(run.settings), "role": run.lead_plan.role, "attempt": attempt,
        "success": stop is None, "inputs": [ref.to_dict() for ref, _ in run.inputs],
        "workspace_version_before": version_before, "recorded_at": _now(),
        "role_plan": lead_record, "worker_role_plan": run.worker_plan.record(),
        **({"citer_role_plan": run.citer_plan.record(), "citation": run.citation}
           if run.citer_plan is not None else {}),
        "rounds": run.rounds, "final": run.final, "members": run.members,
        "outputs": outputs, "no_edits": check.record(), "source_check": check.record(),
        "progress": f"progress/{run.progress.name}",
        **({"limits": run.limits.record()} if run.limits is not None else {}),
        # An owned attempt (#1172): each launched session's proved closure, and the
        # attempt's one evidence boundary.
        **({"closures": run.closures} if run.owned else {}),
        **({"evidence_boundary": boundary} if boundary is not None else {}),
    }
    receipt["workspace_version_after"] = await runner._version_for_flow()
    receipt["status"] = "done" if stop is None else "stopped"
    if stop is not None:
        receipt["stop"] = _stop_record(stop, **({"refused": True}
                                                if stop.settled_refusal else {}))
    receipt.update(_timing(started))
    prompt, sizes = run.first_prompt or ("", [])
    # The first lead prompt's parts; every session this attempt ran is measured.
    receipt["measure"] = await _settled_sync(
        measure.attempt, runner.store, prompt=prompt, parts=sizes,
        session_ids=[o.session_id for o in run.outcomes if o.session_id],
        duration_ms=receipt.get("duration_ms"), outcomes=run.outcomes)
    await runner._record_step_receipt(receipt)
    if stop is not None:
        raise stop
    return receipt


def round_lines(receipt: dict) -> list[str]:
    """``garuda flow show``'s lines for a delegate attempt: one per round, then the
    lead's final decision (and, with ``mode: edit``, what Garuda combined)."""
    lines = []
    for row in receipt.get("rounds") or []:
        if not isinstance(row, dict):
            continue
        workers = [w for w in row.get("workers") or [] if isinstance(w, dict)]
        done = sum(1 for w in workers if w.get("status") == "done")
        failed = [w for w in workers if w.get("status") == "failed"]
        other = len(workers) - done - len(failed)
        text = (f"round {row.get('round')}: {len(workers)} worker"
                f"{'' if len(workers) == 1 else 's'}, {done} done, {len(failed)} failed")
        if other:
            text += f", {other} stopped on a usage limit"
        if failed:
            text += " (" + "; ".join(f"{w.get('label')}: {w.get('reason')}" for w in failed) + ")"
        lines.append(text)
    final = receipt.get("final")
    if isinstance(final, dict):
        lines.append(f"lead: summary on turn {final.get('turn')}"
                     + (" (after a repair)" if final.get("repaired") else ""))
    elif receipt.get("status") == "stopped":
        lines.append(f"lead: no summary ({(receipt.get('stop') or {}).get('code')})")
    citation = receipt.get("citation")
    if isinstance(citation, dict):
        if citation.get("status") == "settled":
            lines.append("citations: done" + (" (after a repair)" if citation.get("repaired")
                                              else ""))
        else:
            lines.append(f"citations: failed ({citation.get('reason')})")
    if isinstance(receipt.get("combine"), dict):
        from garuda.flows.delegate_edit import combine_line

        lines.append(combine_line(receipt["combine"]))
    return lines
