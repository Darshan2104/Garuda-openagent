"""Orchestrate steps in owned runs (#1242): ``--check`` flows and dashboard starts.

In a checked CLI flow or a dashboard flow every lead and agent session of an
``orchestrate`` step (:mod:`garuda.flows.orchestrate`) is an owned worker
(:mod:`garuda.runtime.owned_role`), exactly as an editing delegate step's sessions
are (#1172): it runs in its own copy under the Linux subreaper, borrows the flow's
lease through its own capability (revoked on every exit) and has no approval
handler. Its bound closure is proved before its reply or its copy is read; one that
cannot be proved stops the heartbeat and quarantines the flow. A read-only session on
an external harness (#1253) runs in Docker, outside that process tree: its closure must
also prove its probe's and its run's containers gone, exactly as a read-only step's does
(:meth:`~garuda.flows.engine.FlowRunner._closed_step`).

:class:`OwnedSessions` is what :class:`~garuda.flows.orchestrate._Orchestration` adds
for that. The launch, the closure proof and its error handling are
:class:`garuda.flows.delegate._Delegate`'s own functions, so both step kinds hold one
rule. Besides them the attempt's progress file gets, for each owned session, a
``launch`` record before its worker may start and a ``closure`` record once its
closure is proved.

The rest reads those records:

- :func:`check_receipt` and :func:`check_patches`: the receipt's part of a checked
  flow's evidence (each session's closure, each member's role, each stored patch);
- :func:`crash_sessions` and :func:`crash_fields`: what a resume after the flow's
  process was killed proves and records (:mod:`garuda.flows.crash`). A later attempt
  reuses only turns and tasks whose sessions an earlier receipt proves closed
  (:meth:`OwnedSessions.gate_history`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path

from garuda.flows.delegate import _Delegate, _reraise_cancellation

_LEAD_LABEL = re.compile(r"(lead-\d+)(-retry)?")
_INCOMPLETE = "flow.evidence_incomplete"


class OwnedSessions:
    """The owned launch of a step's sessions; without :attr:`owned` nothing changes."""

    _owned_launch = _Delegate._owned_launch

    def init_owned(self, runner) -> None:
        #: Every gate admitted this owned run (:func:`garuda.flows.orchestrate.run_refusal`).
        self.owned = bool(runner.require_owned)
        self.lease = None
        self.closures: list[dict] = []
        #: Whether a launched session ended without a proved closure, and the first such
        #: stop: it decides the attempt whichever session failed first.
        self.unproved = False
        self.unproved_stop = None
        self._launched: set[str] = set()
        #: Set just before ``combine: applying``: the attempt can no longer be settled as
        #: interrupted, whatever arrives.
        self.applying = False

    async def _call(self, launch):
        """One launch. An owned one is recorded first, so a killed flow's records tell a
        session that may have run from one still waiting for its slot."""
        from garuda.flows.engine import StepResult
        from garuda.runtime.capacity import CapacityUnavailable

        if not launch.require_owned:
            return await _Delegate._call(self, launch)
        label = launch.step_id.partition(":")[2]
        if label not in self._launched:
            try:
                await self._record({"event": "launch", "attempt": self.attempt, "label": label,
                                    **({"contained": True} if self._contained(launch) else {})})
            except Exception as exc:  # noqa: BLE001 - nothing was launched: a failed session
                _reraise_cancellation()
                return StepResult("", False, "", error="its launch could not be recorded "
                                  f"({type(exc).__name__})")
            self._launched.add(label)
        try:
            outcome = await _Delegate._call(self, launch)
        except CapacityUnavailable:
            await self._never_started(label)  # refused before its worker started
            raise
        except asyncio.CancelledError as exc:
            if getattr(exc, "nothing_started", False) is True:
                await self._never_started(label)  # stopped while its container was prepared
            raise
        if not outcome.session_id:
            await self._never_started(label)
        return outcome

    async def _never_started(self, label: str) -> None:
        self._launched.discard(label)
        await self._record_settled({"event": "unlaunched", "attempt": self.attempt,
                                    "label": label})

    def _session_directory(self, launch):
        """The copy Garuda made for this session, from its own memory, when it is the one
        the session ran in; else None: its closure is then never proved."""
        holder = self.copies.get(launch.step_id.partition(":")[2])
        if holder is None or os.path.realpath(holder / "work") != os.path.realpath(
                launch.workspace):
            return None
        return holder / "work"

    def _contained(self, launch) -> bool:
        from garuda.flows.orchestrate import needs_container

        return needs_container(launch.role_plan)

    async def _prove_closure(self, launch, outcome, *, interrupted: bool = False) -> None:
        await _Delegate._prove_closure(self, launch, outcome, interrupted=interrupted)
        entry = next((e for e in self.closures if e["session_id"] == outcome.session_id), None)
        if entry is not None:
            await self._record_settled({"event": "closure", "attempt": self.attempt, **entry})

    def settle_interruption(self):
        """The ``flow.interrupted`` stop of an attempt cancelled while nothing it launched
        can still run and nothing was applied; None: the cancellation stands (an unproved
        session, an apply that may have begun, a run its engine settles itself)."""
        from garuda.flows.engine import INTERRUPTED_STOP, FlowStopped

        runner = self.runner
        checked = runner.verification_cli_checks is not None and runner._evidence is not None
        if (not self.owned or self.unproved or self.applying
                or not (checked or (runner.owned_flow and runner.verification_request is None))):
            return None
        task = asyncio.current_task()
        if task is not None:
            task.uncancel()  # settled here; nothing else is cancelled
        checks = " under the original checks" if runner.verification_request is not None else ""
        return FlowStopped(
            INTERRUPTED_STOP, f"step {self.step_id} was interrupted (SIGTERM or Ctrl-C) after "
            "every session it launched and every descendant were proved closed, before anything "
            f"was applied; {runner._resume_hint()} runs it again{checks}, reusing its finished "
            "rounds and tasks", step=self.step_id)

    def add_unfinished_rounds(self) -> None:
        """An interrupted attempt's receipt also lists the round it was in, from its records."""
        from garuda.flows.orchestrate import recovered_fields

        known = {entry["round"] for entry in self.rounds}
        found = recovered_fields(self.runner.dir, self.step, self.attempt).get("rounds") or []
        self.rounds += [entry for entry in found if entry["round"] not in known]

    def gate_history(self) -> None:
        """Keep only the earlier turns and tasks whose sessions a receipt of this step
        proves closed. A lead turn without that proof ends the reuse there."""
        from garuda.flows.engine import receipts

        proved = proved_sessions(receipts(self.runner.store, self.runner.flow_session),
                                 self.step_id, self.attempt)
        kept: dict[int, dict] = {}
        for turn, seen in sorted(self.history.items()):
            sessions = seen["lead"].get("session_ids")
            if not isinstance(sessions, list) or not sessions or any(
                    proved.get(sid) != f"lead-{turn}" for sid in sessions):
                break
            kept[turn] = {**seen, "tasks": {
                label: row for label, row in seen["tasks"].items()
                if (not row.get("session_id") and row.get("status") == "failed")
                or proved.get(row.get("session_id")) == label}}
        self.history = kept
        if not kept:
            self.reuse_from = None


def _base_label(label) -> str | None:
    """A session's label without the retry of its lead turn."""
    if not isinstance(label, str):
        return None
    found = _LEAD_LABEL.fullmatch(label)
    return found.group(1) if found else label


def proved_sessions(rows, step_id: str, before: int) -> dict[str, str]:
    """``{session_id: label}`` of every session a receipt of ``step_id``'s attempts below
    ``before`` lists with its proved closure; a read-only external role's names its
    containers' absence too (#1253)."""
    out: dict[str, str] = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("step") != step_id
                or type(row.get("attempt")) is not int or row["attempt"] >= before
                or row.get("kind") != "orchestrate" or row.get("status") not in ("done", "stopped")
                or not isinstance(row.get("closures"), list)):
            continue
        members = row["members"] if isinstance(row.get("members"), list) else []
        contained = {member.get("session_id") for member in members if isinstance(member, dict)
                     and isinstance(member.get("session_id"), str)
                     and _contained_record(member.get("role_plan"))}
        for entry in row["closures"]:
            if isinstance(entry, dict) and isinstance(entry.get("session_id"), str) \
                    and entry.get("interrupted") is not True \
                    and (entry["session_id"] not in contained or _absent(entry)):
                out[entry["session_id"]] = _base_label(entry.get("label"))
    return out


def _contained_record(record) -> bool:
    """:func:`garuda.flows.orchestrate.needs_container` for a recorded role plan."""
    return (isinstance(record, dict) and record.get("kind") == "acp"
            and (record.get("permissions") == "readonly" or record.get("write_policy") == "no-edits"))


def _absent(entry: dict) -> bool:
    """Whether a listed closure proves its session's containers gone."""
    from garuda.flows.engine import containers_absent

    closure = entry.get("closure")
    return isinstance(closure, dict) and containers_absent(entry["session_id"],
                                                           closure.get("confinement"))


# --- the evidence of a checked flow -----------------------------------------------------------


def _refuse(why: str, step_id: str):
    from garuda.flows.engine import FlowStopped

    raise FlowStopped(_INCOMPLETE, why, step=step_id)


def _tasks_of(receipt: dict) -> list[dict]:
    rounds = receipt.get("rounds")
    if not isinstance(rounds, list) or any(
            not isinstance(entry, dict) or not isinstance(entry.get("tasks"), list)
            or any(not isinstance(task, dict) for task in entry["tasks"]) for entry in rounds):
        _refuse("an orchestrate attempt's rounds are malformed", receipt.get("step"))
    return [task for entry in rounds for task in entry["tasks"]]


def check_patches(flow_dir, receipt: dict) -> None:
    """Every done task's stored patch is still the one its receipt names, by digest."""
    step_id = receipt.get("step")
    root = Path(flow_dir).resolve()
    for task in _tasks_of(receipt):
        if task.get("status") != "done":
            continue
        patch = task.get("patch")
        data = None
        if isinstance(patch, dict) and patch.get("file") is None and not task.get("changed"):
            data = b""
        elif isinstance(patch, dict) and isinstance(patch.get("file"), str):
            path = root / patch["file"]
            try:
                if (not path.is_symlink() and path.is_file()
                        and path.resolve().is_relative_to(root / "orchestrate")):
                    data = path.read_bytes()
            except OSError:
                data = None
        if data is None or "sha256:" + hashlib.sha256(data).hexdigest() != patch.get("digest"):
            _refuse(f"the stored patch of task {task.get('id')} is missing or changed", step_id)


def _contained_labels(runner, receipt: dict, spec: dict):
    """``label -> bool``: whether that session's closure must prove its containers gone
    (#1253), by its role's recorded plan or the flow's own configuration. A label that
    names no role must, when any role of the step does."""
    plans = {spec["lead"]: receipt.get("role_plan")}
    recorded = receipt.get("agent_role_plans")
    for name, agent in spec["agents"].items():
        plans.setdefault(agent["role"], recorded.get(name) if isinstance(recorded, dict) else None)
    roles = runner.resolved.config.get("roles", {})

    def needs(role) -> bool:
        plan, configured = plans.get(role), roles.get(role) or {}
        if not isinstance(plan, dict):
            _refuse("an orchestrate attempt's receipt does not record its roles", receipt.get("step"))
        return _contained_record(plan) or (plan.get("kind") == "acp" and (
            configured.get("permissions") == "readonly"
            or configured.get("write_policy") == "no-edits"))

    contained = {role for role in plans if needs(role)}
    named = {task["id"]: task.get("role") for task in _tasks_of(receipt)
             if isinstance(task.get("id"), str) and isinstance(task.get("role"), str)}

    def label_needs(label: str) -> bool:
        role = spec["lead"] if _LEAD_LABEL.fullmatch(label) else named.get(label)
        return role in contained if role in plans else bool(contained)

    return label_needs


def check_receipt(runner, receipt: dict, step: dict, attempt: int, *, interrupted: bool,
                  history: dict) -> None:
    """An orchestrate attempt's receipt describes this step and binds every session (#1242).

    As a delegate attempt's (:meth:`FlowRunner._delegate_closures`): ``closures`` holds
    one proved closure per launched session, bound to its ``step:label`` launch id; each
    member names the role its label stands for and its own session's closure, or, reused,
    one an earlier attempt's receipt proves. Each task names its configured agent and its
    member's session, and a done attempt is one whose work was applied.
    """
    from garuda.flows.engine import StepResult

    step_id = step["id"]
    spec = json.loads(json.dumps(step["orchestrate"]))
    closures, members = receipt.get("closures"), receipt.get("members")
    combined = receipt.get("combine") if isinstance(receipt.get("combine"), dict) else {}
    if receipt.get("kind") != "orchestrate" or receipt.get("orchestrate") != spec:
        _refuse("an orchestrate attempt's receipt does not describe the flow's step", step_id)
    if (receipt.get("status") == "done") != (combined.get("status") == "applied"):
        _refuse("an orchestrate attempt's receipt disagrees with what was applied", step_id)
    if (not isinstance(closures, list) or not isinstance(members, list)
            or len(closures) > 512 or len(members) > 512):
        _refuse("an orchestrate attempt does not list its sessions' closures", step_id)
    _check_review_session(runner, receipt, step, attempt, history)
    contained = _contained_labels(runner, receipt, spec)
    closed: dict[str, str] = {}
    for entry in closures:
        if (not isinstance(entry, dict) or not isinstance(entry.get("label"), str)
                or not isinstance(entry.get("session_id"), str) or not entry["session_id"]
                or entry["session_id"] in closed
                or entry["session_id"] == receipt.get("session_id")  # Garuda's own record
                or (entry.get("interrupted") is True and not interrupted)):
            _refuse("an orchestrate session's closure is malformed", step_id)
        runner._closed_step(StepResult(entry["session_id"], True, "", entry.get("closure")),
                            step, attempt, interrupted=entry.get("interrupted") is True,
                            session_step=f"{step_id}:{entry['label']}",
                            contained=contained(entry["label"]))
        closed[entry["session_id"]] = entry["label"]

    roles: dict[str, str] = {}
    for task in _tasks_of(receipt):
        agent = spec["agents"].get(task.get("agent"))
        if (not isinstance(task.get("id"), str) or task["id"] in roles or agent is None
                or task.get("role") != agent["role"]):
            _refuse("an orchestrate task does not name one of the step's agents", step_id)
        roles[task["id"]] = agent["role"]

    earlier = proved_sessions(history.values(), step_id, attempt)
    ran: dict[str, str | None] = {}
    for member in members:
        label = member.get("role") if isinstance(member, dict) else None
        lead = isinstance(label, str) and _LEAD_LABEL.fullmatch(label)
        # An interrupted round's finished tasks are members before their round is listed.
        agent = spec["agents"].get(member.get("agent")) if isinstance(member, dict) \
            and isinstance(member.get("agent"), str) else None
        role = spec["lead"] if lead else agent["role"] if agent else None
        if (not isinstance(label, str) or label in ran or role is None
                or member.get("role_name") != role
                or (not lead and roles.get(label, role) != role)):
            _refuse("an orchestrate member's label does not name its role", step_id)
        session = ran[label] = member.get("session_id") or None
        if member.get("reused_from") is not None:
            source = member["reused_from"]
            unstarted = session is None and member.get("status") == "failed"
            if type(source) is not int or not 1 <= source < attempt or (
                    not unstarted and earlier.get(session) != _base_label(label)):
                _refuse("a reused orchestrate session has no proved closure in an earlier "
                        "attempt", step_id)
        elif session is None:
            if member.get("status") != "failed" or member.get("outputs"):
                _refuse("an orchestrate member names no session", step_id)
        elif closed.get(session) != label:
            _refuse("an orchestrate session has no proved closure", step_id)
    for task in _tasks_of(receipt):
        if task.get("status") == "unfinished" and interrupted:
            continue
        if task["id"] not in ran or ran[task["id"]] != (task.get("session_id") or None) \
                or (task.get("status") == "done" and ran[task["id"]] is None):
            _refuse("an orchestrate task does not name its own session", step_id)


def _check_review_session(runner, receipt: dict, step: dict, attempt: int, history: dict) -> None:
    """A reviewed attempt (#1240) names Garuda's own session record of exactly this attempt,
    whose baseline its review packet starts from, and its review round, one more than the
    finished attempts before it. An attempt without ``review`` names neither."""
    step_id, session = step["id"], receipt.get("session_id")
    if not step.get("review"):
        if session is not None or "review_round" in receipt:
            _refuse("an orchestrate attempt without a review names a review session", step_id)
        return
    finished = sum(1 for (name, number), row in history.items()
                   if name == step_id and type(number) is int and number < attempt
                   and isinstance(row, dict) and row.get("status") == "done")
    try:
        meta = runner.store.load_meta(session) if isinstance(session, str) and session else {}
    except (OSError, ValueError):
        meta = {}
    if (meta.get("kind") != "orchestrate-combine"
            or meta.get("flow_step") != {"flow_session": runner.flow_session, "step": step_id,
                                         "attempt": attempt}
            or type(receipt.get("review_round")) is not int
            or receipt["review_round"] != finished + 1):
        _refuse("a reviewed orchestrate attempt does not name its own session record and "
                "review round", step_id)


# --- a flow whose process was killed ----------------------------------------------------------


def _attempt_rows(flow_dir, step_id: str, attempt: int) -> tuple[dict | None, list[dict]]:
    """``(start row, rows)`` of an orchestrate attempt's progress; ``(None, ...)`` for another
    step kind's."""
    from garuda.flows.delegate import progress_path, read_progress

    rows = [row for row in read_progress(progress_path(Path(flow_dir), step_id, attempt))
            if row.get("attempt") == attempt]
    start = next((row for row in rows if row.get("event") == "start"), None)
    return (start if start is not None and isinstance(start.get("orchestrate"), dict)
            else None), rows


def crash_sessions(flow_dir, step_id: str, attempt: int) -> tuple[list[dict] | None, str | None]:
    """The launch records a killed attempt must prove gone: ``(records, None)``, each with
    its ``label``; ``(None, why)`` when the attempt can never be continued; ``(None, None)``
    when it is no orchestrate attempt. Read only."""
    from garuda.flows import launches

    start, rows = _attempt_rows(flow_dir, step_id, attempt)
    if start is None:
        return None, None
    if any(row.get("event") == "combine" and row.get("status") in ("applying", "applied")
           for row in rows):
        return None, ("it had started writing its agents' work into the workspace, so what is "
                      "there cannot be told")
    if any(row.get("event") == "withdrawn" for row in rows):
        return None, "the workspace changed while its sessions ran"
    last = {row.get("label"): row["event"] for row in rows
            if row.get("event") in ("launch", "unlaunched")}
    labels = [label for label, event in last.items() if event == "launch"]
    if not labels:
        return None, "it recorded no launched session that could prove its processes gone"
    records = []
    for label in labels:
        record = launches.read(flow_dir, f"{step_id}:{label}", attempt) \
            if isinstance(label, str) else None
        if record is None:
            return None, f"no launch record shows how its session {label} ran"
        records.append({**record, "label": label})
    return records, None


def crash_fields(runner, step: dict, attempt: int, crash: dict) -> dict:
    """The receipt fields of a killed attempt whose processes :mod:`garuda.flows.crash`
    proved gone: its rounds and members from its progress records and each session's
    recorded closure. Its copies are deleted. Raises the refusal when the attempt may
    have applied its work or the workspace is no longer the one it started from (the
    check a live attempt makes after its sessions, ``flow.no_edits_changed``)."""
    import shutil
    import tempfile

    from garuda.flows import combine, orchestrate
    from garuda.flows.engine import FlowStopped

    step_id = step["id"]
    start, rows = _attempt_rows(runner.dir, step_id, attempt)
    _records, why = crash_sessions(runner.dir, step_id, attempt)
    if start is None or why:
        raise FlowStopped("flow.interrupted_unsettled", f"step {step_id} (attempt {attempt}) is "
                          f"never replayed: {why or 'its records are unreadable'}", step=step_id)
    probe = Path(tempfile.mkdtemp(prefix="base-", dir=runner.dir))
    try:
        tree = combine.capture_base(runner.workspace, probe / "0").tree
    except Exception as exc:  # noqa: BLE001 - not comparable is not unchanged
        raise FlowStopped("flow.interrupted_unsettled", "the workspace cannot be compared with "
                          f"the one step {step_id} started from ({type(exc).__name__}), so it is "
                          "never replayed", step=step_id) from exc
    finally:
        shutil.rmtree(probe, ignore_errors=True)
    if tree != start.get("base"):
        raise FlowStopped(
            "flow.no_edits_changed", f"the workspace changed since step {step_id} (attempt "
            f"{attempt}) started, and its process died before it could check its sessions: the "
            "step is never replayed. Inspect the workspace (`git status`), then start a new flow",
            step=step_id)
    fields = orchestrate.recovered_fields(runner.dir, step, attempt)
    # A session in Docker also proved its containers gone, or its closure is left out (#1253).
    contained = {row.get("label") for row in rows
                 if row.get("event") == "launch" and row.get("contained") is True}
    fields["closures"] = [
        {key: row[key] for key in ("label", "session_id", "closure", "interrupted") if key in row}
        for row in rows if row.get("event") == "closure"
        and _bound(row, runner.flow_session, step_id, attempt, crash.get("parent_owner"))
        and (row["label"] not in contained or _absent(row))]
    _discard_copies(runner.dir, step_id, attempt, rows)
    if isinstance(start.get("session_id"), str):
        # A reviewed attempt's own record (#1240) ran in the dead process: settled with it.
        from garuda.flows.delegate_edit import _finish_session

        _finish_session(runner, start["session_id"], False)
    return fields


def _discard_copies(flow_dir, step_id: str, attempt: int, rows: list[dict]) -> None:
    """Delete a dead attempt's recorded copies and base repositories; its patches stay."""
    from garuda.flows.delegate_edit import _remove

    copies, root = Path(flow_dir) / "copies", Path(flow_dir) / "orchestrate"
    for row in rows:
        if row.get("event") == "copy" and isinstance(row.get("dir"), str) \
                and re.fullmatch(r"[0-9a-f]{32}", row["dir"]):
            _remove(copies / row["dir"])
    _remove(root / f"{step_id}-{attempt}" / "bases")


def _bound(row: dict, flow_session: str, step_id: str, attempt: int, owner) -> bool:
    """Whether a recorded closure is one the dead owner proved for this attempt."""
    closure = row.get("closure")
    process = closure.get("process") if isinstance(closure, dict) else None
    return (isinstance(process, dict) and isinstance(owner, dict)
            and isinstance(row.get("label"), str) and isinstance(row.get("session_id"), str)
            and closure.get("session_id") == row["session_id"]
            and closure.get("parent_id") == flow_session
            and closure.get("step_id") == f"{step_id}:{row['label']}"
            and closure.get("attempt") == attempt
            and closure.get("parent_owner") == {key: owner.get(key) for key in (
                "pid", "identity", "pgid", "epoch")}
            and process.get("cleanup") == {"backend": "linux-subreaper", "echild": True}
            and process.get("outcome") in ({"exited", "cancelled"} if row.get("interrupted")
                                           else {"exited"}))
