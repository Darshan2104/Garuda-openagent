"""A ``delegate`` flow step with ``mode: edit``: parallel editing workers (#1136).

A lead splits the task into sub-tasks, each with ``paths`` (the files or
directories its worker may change; no two tasks overlap). One worker per task
edits its own detached copy of the workspace, all at once, and Garuda combines
their work into the flow workspace with no model involved
(:mod:`garuda.flows.combine`). The research mode's loop is reused
(:class:`garuda.flows.delegate._Delegate`: lead turns, the repair turn, the
progress file, resume and capacity handling) with one worker round, so an
attempt runs at most two lead turns, each with one repair session, and
``max_workers`` workers: at most ``max_workers + 4`` sessions.

One attempt, in order:

1. Before the intent: the roles are checked (:func:`session_plans`: harness
   roles only, none read-only), the flow workspace is captured once
   (:func:`garuda.flows.combine.capture_base`; ``flow.delegate_workspace_unsupported``
   for what a snapshot refuses: not Git, submodules, sparse checkouts, filter
   drivers, over 50,000 files or 512 MB), its no-edits manifest is taken, and the
   step's own session record gets the workspace baseline (the reviewer's diff,
   below).
2. Lead turn 1 in its own detached repository must end with a ``tasks`` block
   (:data:`garuda.flows.combine.EDIT_TASKS`). Each worker then runs in its own
   detached repository (:func:`garuda.flows.combine.worker_repository`) with its
   role's own plan, permissions and harness mode (the research mode's forced
   ask mode and Claude-only rule do not apply), its own lease on that directory
   (``capability=None``: the session takes it, under
   ``harnesses.<name>.max_parallel``) and the one repair turn for its ``notes``
   block. When it settles with notes, its repository is captured and its scope
   checked (:func:`garuda.flows.combine.capture_worker`,
   :func:`~garuda.flows.combine.check_scope`); the binary patch is stored under
   the attempt's ``patches/`` and the repository deleted. A worker without
   notes, out of scope or uncapturable is a failed worker.
3. Any failed worker: nothing is applied and the step stops ``flow.step_failed``
   (cause ``delegate.workers_failed``, with the first ``CombineRefused`` code and
   message). A usage limit stops it as the research mode does.
4. Lead turn 2 (its own repository) must end with a ``summary`` block.
5. The flow workspace must be unchanged since step 1 (``flow.no_edits_changed``,
   the attempt withdrawn, nothing applied). Then
   :func:`garuda.flows.combine.prove_combination` in the lead's task order, a
   ``combine: applying`` progress record, one
   :func:`garuda.flows.combine.apply_combination` (``combine.stale_base`` if the
   workspace moved since step 1) and a ``combine: applied`` record. A crash,
   Ctrl-C or any error other than a typed refusal between the two leaves the
   intent without a receipt, which recovery quarantines and never replays.
6. The receipt: ``session_id`` is the step's own session record, whose baseline
   was taken in step 1, so a later step's ``patch`` input (and a review packet)
   carries Garuda's diff of everything the workers changed. The ``patch``
   output is Garuda's own list of each task's changed files plus the lead's
   summary; ``notes`` (optional) are the workers' notes. Every repository is
   deleted at the receipt; a quarantined attempt keeps its repositories.

**Resume.** A new attempt reuses the latest earlier attempt's settled lead turns
and done workers only when its context (settings, prompt, roles, task, inputs
and the base tree) is the same and each stored patch proves again against the
new base (:func:`garuda.flows.combine.restore_worker`); failed and
quota-stopped workers run again. An attempt that was withdrawn or reached
``combine: applying`` is never reused.

**Separation, not confinement.** A worker's session can still write anywhere
on the host; only writes to the flow workspace are detected (step 5).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from garuda.flows import artifacts as art
from garuda.flows import combine, measure, prompting
from garuda.flows.delegate import (
    ROLE_STOP,
    UNCHECKABLE_STOP,
    _Delegate,
    _LaunchError,
    _Quarantine,
    _reraise_cancellation,
    _stopped,
    progress_path,
    read_progress,
)

DISABLED_STOP = "flow.parallel_edits_disabled"
WORKSPACE_STOP = "flow.delegate_workspace_unsupported"
#: The cause of a step stopped because a worker failed: nothing was applied.
WORKERS_FAILED = "delegate.workers_failed"
#: How many changed paths per task the ``patch`` output lists by name.
LISTED_PATHS = 50
DISABLED_MESSAGE = ("parallel edits are off; set approvals.parallel_edits: true in your user "
                    "garuda.yaml to run a delegate step with mode: edit")


def _unsupported(plan, spec: dict) -> str | None:
    """Why a role cannot lead or work in an editing delegate step, or None."""
    if plan is None or plan.kind != "acp":
        return ("runs on the native loop; a delegate step with mode: edit runs harness (ACP) "
                "roles only in this version (its workers need the repair turn for a missing "
                "notes block, which the native loop does not take)")
    if (plan.write_policy == "no-edits" or spec.get("write_policy") == "no-edits"
            or plan.permissions == "readonly"):
        return ("is read-only (permissions: readonly or write_policy: no-edits); the lead and "
                "the workers of a delegate step with mode: edit work in their own copies of the "
                "workspace, so give the role another permissions mode")
    return None


def session_plans(runner, step: dict):
    """The lead's and the worker's role plans as their sessions run: the role's own
    harness, permissions, harness mode and ``approvals.allow``. Refuses a native or
    read-only role (``flow.delegate_role_unsupported``)."""
    plans = []
    for key in ("lead", "worker"):
        role = step["delegate"][key]
        plan = runner._role_plan(role, step=step["id"])
        spec = runner.resolved.config.get("roles", {}).get(role, {})
        why = _unsupported(plan, spec)
        if why:
            raise _stopped(ROLE_STOP, f"the {key} role {role} {why}", step["id"])
        plans.append(plan)
    return plans[0], plans[1], None


def _remove(path: Path) -> None:
    """Delete a repository Garuda made (whatever a session left in it); never raises."""
    shutil.rmtree(path, ignore_errors=True)


def _write_new(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


class _EditDelegate(_Delegate):
    """One attempt of a delegate step with ``mode: edit``."""

    task_schema = combine.EDIT_TASKS
    worker_kinds = ()

    def __init__(self, runner, step: dict, done: list[dict], *, attempt: int, plans):
        super().__init__(runner, step, done, attempt=attempt, plans=plans)
        self.root = self.scratch_root
        self.base: combine.Base | None = None
        #: Each done worker's proved result, by task id.
        self.results: dict[str, combine.WorkerResult] = {}
        #: Earlier attempts' done workers whose stored patch proved again.
        self.restored: dict[tuple[int, str], combine.WorkerResult] = {}
        #: What the combine did, for the receipt.
        self.combine_record: dict | None = None

    # -- records -----------------------------------------------------------------------

    def context_digest(self) -> str:
        """The research context plus the mode and the base tree: a lead turn or a
        worker is reused only for the same workspace content."""
        return "sha256:" + hashlib.sha256(json.dumps({
            "mode": "edit", "context": super().context_digest(),
            "base": self.base.tree if self.base is not None else None},
            sort_keys=True).encode("utf-8")).hexdigest()

    def capture_base(self) -> combine.Base:
        # The attempt has no intent yet, so whatever an earlier interrupted start of
        # the same attempt number left here is Garuda's own and unused.
        if self.root.exists():
            _remove(self.root)
        (self.runner.dir / "delegate").mkdir(mode=0o700, exist_ok=True)
        self.root.mkdir(mode=0o700)
        return combine.capture_base(self.runner.workspace, self.root / "base")

    def load_earlier(self) -> None:
        """The research mode's reuse, then only done workers whose stored patch proves
        again; nothing from an attempt that reached ``combine: applying``."""
        super().load_earlier()
        for earlier in range(self.attempt - 1, 0, -1):
            rows = read_progress(progress_path(self.runner.dir, self.step["id"], earlier))
            if rows:
                if any(row.get("event") == "combine" and row.get("status") == "applying"
                       for row in rows):
                    self.reuse_leads.clear()
                    self.reuse_workers.clear()
                break
        for key, row in list(self.reuse_workers.items()):
            restored = self._restore(row) if row.get("status") == "done" else None
            if restored is None:
                del self.reuse_workers[key]  # failed or unprovable: it runs again
            else:
                self.restored[key] = restored

    def _restore(self, row: dict) -> combine.WorkerResult | None:
        patch = row.get("patch")
        if not isinstance(patch, dict) or not isinstance(patch.get("file"), str) \
                or not isinstance(patch.get("tree"), str) or not isinstance(patch.get("paths"), list):
            return None
        try:
            flow = self.runner.dir.resolve()
            path = (flow / patch["file"]).resolve()
            if not path.is_relative_to(flow):
                return None
            data = path.read_bytes()
            if "sha256:" + hashlib.sha256(data).hexdigest() != patch.get("digest"):
                return None
            return combine.restore_worker(self.base, data, tree=patch["tree"],
                                          paths=patch["paths"], task=row.get("task"))
        except (OSError, ValueError, combine.CombineRefused):
            return None

    # -- sessions ----------------------------------------------------------------------

    def _repository(self, label: str) -> Path:
        return combine.worker_repository(self.base, self.root / label)

    async def session(self, label: str, plan, prompt: str, *, approve: tuple, turns=None,
                      wait=None, slots=None):
        """Run one session in its own detached repository of the base: ``(outcome,
        False)``. The role's own plan, permissions and harness mode; no lease
        capability, so the session takes its own lease on its own directory."""
        from garuda.flows.engine import StepLaunch, _settled_sync

        repo = await _settled_sync(self._repository, label)
        launch = StepLaunch(
            flow_session=self.runner.flow_session, step_id=f"{self.step['id']}:{label}",
            role=plan.role, role_plan=plan, prompt=prompt, workspace=str(repo),
            capability=None, attempt=self.attempt, no_edits=False, store=self.runner.store,
            approval_handler=self.runner.approval_handler, limits=self.limits, turns=turns)
        outcome = await self._launch(launch, wait=wait or self.capacity_wait(), slots=slots)
        self.outcomes.append(outcome)
        return outcome, False

    def lead_prompt(self, turn: int, note: str | None, sizes: list) -> str:
        notes = [(w["label"], self._load(w["output"])) for w in self.workers
                 if w["status"] == "done"]
        return prompting.assemble_lead(
            task=self.runner.task, flow=self.runner.name, step=self.step,
            role=self.lead_plan.role, inputs=self.inputs, turn=turn, max_turns=self.max_turns,
            max_workers=self.settings["max_workers"],
            plan=self._load(self.plan_ref) if self.plan_ref else None, issued=self.issued,
            notes=notes, failed=[], note=note, attached=self.attached, sizes=sizes,
            mode="edit")

    def worker_prompt(self, label: str, task: dict) -> str:
        return prompting.assemble_worker(task=self.runner.task, flow=self.runner.name,
                                         step=self.step, role=self.worker_plan.role,
                                         label=label, brief=task, mode="edit")

    # -- the workers -------------------------------------------------------------------

    def _capture(self, label: str, task: dict) -> dict:
        """Capture and scope-check a worker's repository, store its patch, delete the
        repository: the progress record's ``patch``. Raises ``CombineRefused`` only."""
        repo = self.root / label
        result = combine.capture_worker(repo, self.base, task=task["id"])
        combine.check_scope(result, task.get("paths"), task=task["id"])
        try:
            patches = self.root / "patches"
            patches.mkdir(mode=0o700, exist_ok=True)
            path = patches / f"{label}.patch"
            _write_new(path, result.patch)
        except OSError as exc:
            raise combine.CombineRefused(combine.WORKER_UNREADABLE, "its patch could not be "
                                         f"stored ({type(exc).__name__})",
                                         task=task["id"]) from exc
        self.results[task["id"]] = result
        _remove(repo)  # proved: its objects are in the base repository, its patch stored
        return {"file": path.relative_to(self.runner.dir).as_posix(),
                "digest": result.patch_digest, "base_tree": result.base_tree,
                "tree": result.tree, "paths": list(result.paths)}

    async def _worker_record(self, turn, task, digest, label, outcome, status, reason, *,
                             ref=None, cause=None, infra=False, extra=None) -> dict:
        """A done worker's work is captured before its record: a refusal makes it a
        failed worker, with the refusal's code and message."""
        from garuda.flows.engine import _settled_sync

        extra = dict(extra or {})
        if status == "done":
            try:
                extra["patch"] = await _settled_sync(self._capture, label, task)
            except combine.CombineRefused as exc:
                status, reason, ref = "failed", f"{exc.code}: {exc.message}", None
                extra["refusal"] = {"code": exc.code, "message": exc.message}
            except Exception as exc:  # noqa: BLE001 - a worker's repository never unsettles
                _reraise_cancellation()
                status, ref = "failed", None
                reason = f"{combine.WORKER_UNREADABLE}: its work could not be captured"
                extra["refusal"] = {"code": combine.WORKER_UNREADABLE,
                                    "message": f"its work could not be captured "
                                               f"({type(exc).__name__})"}
        return await super()._worker_record(turn, task, digest, label, outcome, status, reason,
                                            ref=ref, cause=cause, infra=infra, extra=extra)

    async def run_round(self, turn: int, lead: dict) -> Any:
        """The research round, then all or nothing: any failed worker stops the step."""
        stop = await super().run_round(turn, lead)
        for row in self.workers:
            if row.get("reused_from") is not None and row.get("status") == "done":
                restored = self.restored.get((turn, row["task"]))
                if restored is not None:
                    self.results[row["task"]] = restored
        failed = [w for w in self.workers if w["status"] == "failed"]
        if stop is not None and not (stop.cause or {}).get("code") == WORKERS_FAILED:
            return stop  # a usage limit or an infrastructure wait
        if not failed:
            return stop
        step_id = self.step["id"]
        detail = "; ".join(f"{w['label']}: {w['reason']}" for w in failed)
        refused = next((w for w in failed if isinstance(w.get("refusal"), dict)), None)
        cause: dict[str, Any] = {"code": WORKERS_FAILED, "detail": detail[:500]}
        self.combine_record = {"status": "not_applied", "reason": WORKERS_FAILED,
                               "failed": [w["label"] for w in failed]}
        if refused is not None:
            cause["refusal"] = {**refused["refusal"], "task": refused["task"]}
            self.combine_record.update(code=refused["refusal"]["code"],
                                       message=refused["refusal"]["message"],
                                       task=refused["task"])
        return _stopped("flow.step_failed",
                        f"{len(failed)} of {len(self.workers)} workers of step {step_id} failed, "
                        f"so nothing was applied ({detail}); {self.runner._resume_hint()} runs "
                        "only the failed workers again", step_id, cause)

    # -- combining ---------------------------------------------------------------------

    def _done_workers(self) -> list[combine.DoneWorker]:
        tasks = self.issued[-1][1] if self.issued else []
        return [combine.DoneWorker(t["id"], t["paths"], self.results[t["id"]]) for t in tasks]

    def _prove(self) -> combine.Combination:
        """The proved combination; anything but a typed refusal is one too (the proof
        writes nothing outside the base repository, so it always settles)."""
        try:
            return combine.prove_combination(self.base, self._done_workers())
        except combine.CombineRefused:
            raise
        except KeyError as exc:
            raise combine.CombineRefused(combine.WORKER_UNREADABLE, "a done worker has no "
                                         "captured result", task=str(exc)) from exc
        except Exception as exc:
            raise combine.CombineRefused(combine.CONFLICT, "the workers' work could not be "
                                         f"proved ({type(exc).__name__})") from exc

    async def _refused(self, exc: combine.CombineRefused):
        self.combine_record = {"status": "refused", "code": exc.code, "message": exc.message,
                               **({"task": exc.task} if exc.task else {})}
        await self._record_settled({"event": "combine", "attempt": self.attempt,
                                    **self.combine_record})
        return _stopped("flow.step_failed", f"Garuda did not combine the work of step "
                        f"{self.step['id']}: {exc.message}", self.step["id"],
                        {"code": exc.code, "detail": exc.message[:500]})

    async def combine_all(self):
        """Prove, then apply once: ``(stop, combination)``. Only a typed refusal is
        settled; anything else between ``applying`` and ``applied`` propagates and
        leaves the intent without a receipt (quarantined, never replayed)."""
        from garuda.flows.engine import _settled_sync

        try:
            combination = await _settled_sync(self._prove)
        except combine.CombineRefused as exc:
            return await self._refused(exc), None
        summary = {"patch_digest": combination.patch_digest, "tree": combination.tree,
                   "paths": len(combination.paths)}
        await self._record({"event": "combine", "status": "applying", "attempt": self.attempt,
                            **summary})
        try:
            await _settled_sync(combine.apply_combination, self.runner.workspace, self.base,
                                combination)
        except combine.CombineRefused as exc:
            return await self._refused(exc), None
        await self._record({"event": "combine", "status": "applied", "attempt": self.attempt,
                            **summary})
        self.combine_record = {"status": "applied", **summary,
                               "workers": [{"task": task, "paths": len(paths)}
                                           for task, paths in combination.workers]}
        return None, combination

    def patch_text(self, combination: combine.Combination) -> str:
        """The ``patch`` output: Garuda's own list of each task's changed files, then
        the lead's summary (bounded)."""
        labels = {w["task"]: w["label"] for w in self.workers}
        lines = [f"Garuda combined the work of {len(combination.workers)} subagent(s) of step "
                 f"{self.step['id']} into the workspace ({len(combination.paths)} file(s) "
                 "changed). Changed files, by task:"]
        for task, paths in combination.workers:
            shown = ", ".join(json.dumps(p, ensure_ascii=False) for p in paths[:LISTED_PATHS])
            more = f" and {len(paths) - LISTED_PATHS} more" if len(paths) > LISTED_PATHS else ""
            lines.append(f"- task {task} ({labels.get(task, task)}): "
                         + (shown + more if paths else "no file changed"))
        summary = self._load(self.summary_ref) if self.summary_ref else ""
        room = art.MAX_ARTIFACT_CHARS // 2
        if len(summary) > room:
            summary = summary[:room] + "\n[garuda] (the summary was cut here)"
        if summary:
            lines += ["", "The lead's summary:", summary]
        return "\n".join(lines)

    def cleanup(self) -> None:
        """Delete every repository of the attempt (the stored patches stay); never raises."""
        try:
            for entry in self.root.iterdir():
                if entry.name != "patches":
                    if entry.is_dir() and not entry.is_symlink():
                        _remove(entry)
                    else:
                        entry.unlink(missing_ok=True)
        except OSError:
            pass


def _begin_session(runner, step: dict, attempt: int) -> str:
    """The step's own session record, holding the flow workspace's baseline before any
    worker runs; its id is the receipt's ``session_id``."""
    import uuid

    from garuda.workspace.evidence import record_session_baseline

    session_id = str(uuid.uuid4())
    runner.store.begin(session_id, task=f"combine the workers of step {step['id']}",
                       model="garuda", agent=f"flow:{runner.name}:{step['id']}",
                       workspace=runner.workspace)
    runner.store.update_meta(session_id, {
        "kind": "delegate-combine", "status": "running",
        "flow_step": {"flow_session": runner.flow_session, "step": step["id"],
                      "attempt": attempt}})
    record_session_baseline(runner.store, session_id, runner.workspace, "local")
    return session_id


def _finish_session(runner, session_id: str, success: bool) -> None:
    """Record the delta after the combine and the session's end; never raises."""
    from garuda.runtime.session_state import finished, interrupted
    from garuda.workspace.evidence import finish_session_evidence

    try:
        finish_session_evidence(runner.store, session_id, runner.workspace)
    except Exception:  # noqa: BLE001 - the reviewer's diff reads the baseline, not this
        pass
    try:
        runner.store.update_meta(session_id, {
            "status": "success" if success else "failed",
            "state": finished(success=True) if success else interrupted()})
    except Exception:  # noqa: BLE001
        pass


async def run_edit(runner, step: dict, done: list[dict], lease, *, attempt: int) -> dict:
    """Run one attempt of ``step`` (a delegate step with ``mode: edit``) and return its
    receipt; raise its stop."""
    from garuda.config.garuda_yaml import parallel_edits_enabled
    from garuda.flows.engine import (
        DELEGATE_OWNED_REASON,
        DELEGATE_OWNED_STOP,
        JOURNAL,
        _append,
        _now,
        _settled_sync,
        _stamp,
        _stop_record,
        _timing,
    )
    from garuda.workspace.no_edits import NoEditsGuard

    if runner.require_owned:
        raise _stopped(DELEGATE_OWNED_STOP, DELEGATE_OWNED_REASON, step["id"])
    if not parallel_edits_enabled(runner.resolved.config):
        raise _stopped(DISABLED_STOP, DISABLED_MESSAGE, step["id"])
    runner._validate_operation_workspace()
    plans = session_plans(runner, step)
    run = _EditDelegate(runner, step, done, attempt=attempt, plans=plans)
    run.inputs = await runner._inputs(step, done)
    run.attached = await runner._attachments(run.inputs, done)
    run.version = version_before = await runner._version_for_flow()
    guard = await _settled_sync(NoEditsGuard, runner.workspace)
    if guard.before is None:
        raise _stopped(UNCHECKABLE_STOP, "the workspace cannot be compared before and after "
                       f"the delegate step ({guard.error}); no session was started", step["id"])
    try:
        run.base = await _settled_sync(run.capture_base)
    except combine.CombineRefused as exc:
        await _settled_sync(_remove, run.root)
        raise _stopped(WORKSPACE_STOP, "the workspace cannot be copied for parallel editing: "
                       f"{exc.message}; no session was started", step["id"]) from exc
    try:
        session_id = await _settled_sync(_begin_session, runner, step, attempt)
    except Exception as exc:  # noqa: BLE001 - without a baseline no reviewer sees the work
        _reraise_cancellation()
        await _settled_sync(_remove, run.root)
        raise _stopped(UNCHECKABLE_STOP, "the workspace baseline for the step's session record "
                       f"could not be recorded ({type(exc).__name__}); no session was started",
                       step["id"]) from exc
    await _settled_sync(run.load_earlier)
    await _settled_sync(_append, runner.dir / JOURNAL,
                        {"event": "intent", "index": step["index"], "step": step["id"],
                         "attempt": attempt, "at": _now()})
    started = (_stamp(), time.monotonic())
    await run._record({"event": "start", "attempt": attempt, "context": run.context_digest()})
    await run._record({"event": "base", "attempt": attempt, "tree": run.base.tree,
                       "index": run.base.index_digest, "session_id": session_id})
    try:
        try:
            stop = await run.run()
        except (_Quarantine, _LaunchError):
            raise
        except Exception as exc:  # noqa: BLE001 - nothing a session wrote unsettles the step
            _reraise_cancellation()
            stop = _stopped("flow.step_failed", "Garuda could not complete the delegate step "
                            f"({type(exc).__name__}); its records so far are kept", step["id"])
    except _LaunchError as exc:
        raise exc.exc from exc.exc.__cause__
    except _Quarantine as exc:
        from garuda.flows.engine import StepCleanupUnproved

        if isinstance(exc.exc, StepCleanupUnproved):
            stopped = await runner._quarantine_failed_turn(step, attempt, exc.role, exc.exc,
                                                           started)
        else:
            stopped = await runner._quarantine_start_refusal(step, attempt, exc.role, exc.exc,
                                                             started)
        raise stopped from exc.exc
    # Every session has settled: none of them may have touched the flow workspace.
    check = await _settled_sync(guard.check)
    if not check.unchanged:
        stop = _stopped("flow.no_edits_changed", check.summary(), step["id"])
        run.combine_record = {"status": "not_applied", "reason": "flow.no_edits_changed"}
        await run._record({"event": "withdrawn", "attempt": attempt,
                           "reason": "flow.no_edits_changed"})
    combination = None
    if stop is None:
        stop, combination = await run.combine_all()
    version_after = await runner._version_for_flow()
    outputs: list = []
    if stop is None:
        if "notes" in step.get("outputs", []):
            outputs += [w["output"] for w in run.workers if w["status"] == "done"]
        try:
            ref = await _settled_sync(
                art.store, runner.dir, type="patch", content=run.patch_text(combination),
                step=step["id"], session_id=session_id, attempt=attempt,
                workspace_version=version_after)
            outputs.append(ref.to_dict())
        except Exception as exc:  # noqa: BLE001 - the combine is applied; the stop says so
            _reraise_cancellation()
            outputs = []
            stop = _stopped(getattr(exc, "code", "flow.step_failed"),
                            "the work was combined into the workspace, but the patch output "
                            f"could not be stored ({type(exc).__name__})", step["id"])
    if not check.unchanged:
        for member in run.members:
            member["outputs"] = []
    await _settled_sync(_finish_session, runner, session_id, stop is None)
    receipt: dict[str, Any] = {
        "index": step["index"], "step": step["id"], "kind": "delegate",
        "delegate": dict(run.settings), "role": run.lead_plan.role, "attempt": attempt,
        "session_id": session_id, "success": stop is None,
        "inputs": [ref.to_dict() for ref, _ in run.inputs],
        "workspace_version_before": version_before, "recorded_at": _now(),
        "role_plan": run.lead_plan.record(), "worker_role_plan": run.worker_plan.record(),
        "rounds": run.rounds, "final": run.final, "members": run.members,
        "outputs": outputs, "no_edits": check.record(), "source_check": check.record(),
        "base": {"tree": run.base.tree}, "combine": run.combine_record,
        "progress": f"progress/{run.progress.name}",
        **({"limits": run.limits.record()} if run.limits is not None else {}),
    }
    receipt["workspace_version_after"] = version_after
    receipt["status"] = "done" if stop is None else "stopped"
    if stop is not None:
        receipt["stop"] = _stop_record(stop, **({"refused": True}
                                                if stop.settled_refusal else {}))
    receipt.update(_timing(started))
    prompt, sizes = run.first_prompt or ("", [])
    receipt["measure"] = await _settled_sync(
        measure.attempt, runner.store, prompt=prompt, parts=sizes,
        session_ids=[o.session_id for o in run.outcomes if o.session_id],
        duration_ms=receipt.get("duration_ms"), outcomes=run.outcomes)
    await runner._record_step_receipt(receipt)
    await _settled_sync(run.cleanup)
    if stop is not None:
        raise stop
    return receipt


def combine_line(record: dict) -> str:
    """``garuda flow show``'s line for what Garuda combined (:func:`round_lines`)."""
    status = record.get("status")
    if status == "applied":
        workers = record.get("workers") or []
        return (f"combined: {record.get('paths')} file(s) from {len(workers)} worker(s) "
                "applied to the workspace")
    why = record.get("code") or record.get("reason")
    message = record.get("message")
    return "combined: nothing applied" + (f" ({why}" + (f": {message}" if message else "") + ")"
                                          if why else "")
