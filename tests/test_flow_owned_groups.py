"""Parallel groups as owned workers in checked flows (#1207 part 2: ``approvals.owned_shapes``).

With ``approvals.owned_shapes: true`` a checked ``garuda flow run --check`` runs a
parallel group: each member is its own owned worker (launch id ``<step>:<role>``,
its own capability, ``no_edits``, no approval handler) in the flow's workspace;
every member's closure is proved before its reply is read and before the attempt's
one evidence boundary; an unproved member quarantines the flow with the attempt's
intent unsettled; a stop settles ``flow.interrupted`` and a resume runs the whole
group again; a crashed group attempt is never continued. With the setting off the
refusal (``flow.parallel_verification_unavailable``) is exactly today's.

The tests drive the real checked flow service (owned evidence, the real check)
with a fake owned launcher that publishes the closures a real worker would.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import crash, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult

linux = pytest.mark.skipif(sys.platform != "linux", reason="checked flows require Linux")

FLOW = "grouped"
RESUME_REFUSAL = "flow.interrupted_unsettled"  # a quarantined attempt is never resumed
REVIEW = "verdict: approve\nfindings:\n- [minor] could be shorter"
MEMBERS = ["qa", "second"]


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    return path


ROLES = {"qa": {"harness": "native", "model_id": "q/1", "permissions": "readonly"},
         "second": {"harness": "native", "model_id": "s/1", "permissions": "readonly"},
         "coder": {"harness": "claude", "permissions": "smart"},
         "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}


def _steps(*, reviewed=False):
    if not reviewed:
        return [{"id": "group", "parallel": list(MEMBERS), "outputs": ["review"]},
                {"id": "build", "role": "coder", "inputs": ["review"]}]
    return [{"id": "group", "parallel": list(MEMBERS), "outputs": ["notes"]},
            {"id": "build", "role": "coder", "inputs": ["notes"], "outputs": ["patch"],
             "review": {"by": "reviewer", "max_rounds": 1}},
            {"id": "reviewer", "role": "reviewer", "write_policy": "no-edits",
             "inputs": ["patch"], "outputs": ["review"]}]


def _config(*, flag=True, steps=None):
    config = {"version": 1, "roles": dict(ROLES), "flows": {FLOW: {"steps": steps or _steps()}}}
    if flag is not None:
        config["approvals"] = {"owned_shapes": flag}
    return config


def _write(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


def _block(kind, text):
    return f'notes\n<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _identity(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino]


def _closure(launch, session, *, outcome="exited", **override):
    """The bound closure an owned worker publishes (the engine verifies every field)."""
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    closure = {"version": 1, "request_digest": "a" * 64, "session_id": session,
               "parent_id": launch.flow_session, "step_id": launch.step_id,
               "attempt": launch.attempt, "workspace_identity": _identity(launch.workspace),
               "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
               "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                           "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}
    closure.update(override)
    return closure


def _ok(kind=None, text="done"):
    def answer(launch, session):
        return StepResult(session, True, _block(kind, text) if kind else text,
                          _closure(launch, session))
    return answer


class Owned:
    """A fake owned launcher: ``table[(step_id, attempt)]`` (or ``table[step_id]``) is a
    callable ``(launch, session) -> StepResult`` (async or not); it records every
    launch and which launches returned."""

    def __init__(self, table):
        self.table = table
        self.launches = []
        self.returned = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        session = str(uuid.uuid4())
        answer = self.table.get((launch.step_id, launch.attempt)) or self.table[launch.step_id]
        result = answer(launch, session)
        if asyncio.iscoroutine(result):
            result = await result
        self.returned.append((launch.step_id, launch.attempt))
        return result

    def ran(self):
        return [(launch.step_id, launch.attempt) for launch in self.launches]


def _table(extra=None):
    return {"group:qa": _ok("review", REVIEW), "group:second": _ok("review", REVIEW),
            "build": _ok(), **(extra or {})}


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


async def _run(repo, check="true"):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().run(FLOW, "go", str(repo), checks=(check,))


async def _resume(flow_id):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().resume(flow_id)


def _journal(store, flow_id):
    return [(e["event"], e["step"], e["attempt"]) for e in engine.journal(store, flow_id)]


def _pairs(*attempts):
    return [entry for step, attempt in attempts
            for entry in (("intent", step, attempt), ("receipt", step, attempt))]


def _group_launches(launcher):
    return [launch for launch in launcher.launches if launch.step_id.startswith("group:")]


async def _outcome_or_stop(coro):
    try:
        outcome = await coro
    except FlowStopped as exc:
        return None, exc
    return outcome, outcome.flow.stopped


# --- with the setting off, today's refusal ----------------------------------------------------


OLD_MESSAGE = (f"flow.parallel_verification_unavailable: {engine.PARALLEL_OWNED_REASON}; "
               f"run `garuda flow run {FLOW}` from a terminal without --check, or set "
               "approvals.owned_shapes: true in your user garuda.yaml and start the flow again")


@linux
@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_a_checked_group_refuses_exactly_as_before(
        repo, monkeypatch, flag):
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write(_config(flag=flag))
    _outcome, stop = await _outcome_or_stop(_run(repo))
    assert stop.code == "flow.parallel_verification_unavailable"
    assert str(stop) == OLD_MESSAGE and stop.step == "group"
    assert launcher.launches == []


# --- with the setting on ----------------------------------------------------------------------


@linux
async def test_a_checked_group_runs_each_member_as_its_own_proved_worker(repo, monkeypatch):
    store = SessionStore()
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    flow_id = outcome.flow.flow_session
    members = _group_launches(launcher)
    assert sorted(launch.step_id for launch in members) == ["group:qa", "group:second"]
    for launch in members:
        role = launch.step_id.partition(":")[2]
        assert launch.require_owned and launch.no_edits and launch.role == role
        assert launch.approval_handler is None  # every ask is denied
        assert launch.capability.session_id == f"{flow_id}:group:{role}:1"
        assert launch.capability.revoked
        assert Path(launch.workspace).resolve() == repo.resolve()
        assert launch.attempt == 1
    assert _journal(store, flow_id) == _pairs(("group", 1), ("build", 1))
    group = next(r for r in engine.receipts(store, flow_id) if r["step"] == "group")
    assert group["status"] == "done" and group["owned"] is True and group["success"] is True
    assert "snapshot" not in group and "snapshot_check" not in group
    assert sorted(c["label"] for c in group["closures"]) == MEMBERS
    for entry in group["closures"]:
        assert entry["closure"]["step_id"] == f"group:{entry['label']}"
        assert entry["closure"]["attempt"] == 1
    assert {m["session_id"] for m in group["members"]} == {
        c["session_id"] for c in group["closures"]}
    assert all(m["role_plan"] for m in group["members"])
    assert group["evidence_boundary"]["boundary_digest"]
    assert group["source_check"]["result"] == "unchanged"
    assert len(group["outputs"]) == 2
    meta = store.load_meta(flow_id)
    assert meta["flow_owned_shapes"] is True and meta["flow_state"] == "completed"
    assert len(meta["acceptance_receipts"]) == 1  # the checks ran once


def _no_closure(launch, session):
    return StepResult(session, True, _block("review", REVIEW), None)


def _other_attempt(launch, session):
    return StepResult(session, True, _block("review", REVIEW),
                      _closure(launch, session, attempt=launch.attempt + 1))


def _other_step(launch, session):
    return StepResult(session, True, _block("review", REVIEW),
                      _closure(launch, session, step_id="group:qa"))


def _malformed(launch, session):
    closure = _closure(launch, session)
    del closure["process"]["exit_code"]  # verification raises, not FlowStopped
    return StepResult(session, True, _block("review", REVIEW), closure)


def _refused(launch, session):
    from garuda.runtime.roles import RoleRefused

    exc = RoleRefused("role.start_failed", "its harness may still run")
    exc.harness_closed = None  # nothing proves its harness gone
    raise exc


def _acp_plan(monkeypatch):
    """The second member as a read-only ACP role (its image check passes)."""
    real = FlowRunner._role_plan

    def role_plan(self, role, *args, **kwargs):
        plan = real(self, role, *args, **kwargs)
        if role != "second":
            return plan
        return SimpleNamespace(kind="acp", permissions="readonly", role=role,
                               runtime_id="fakeacp", harness={},
                               record=lambda: {"kind": "acp", "permissions": "readonly",
                                               "role": role, "runtime_id": "fakeacp"})

    monkeypatch.setattr(FlowRunner, "_role_plan", role_plan)
    monkeypatch.setattr(FlowRunner, "_check_confinement_image", lambda *a, **k: None)


@linux
@pytest.mark.parametrize("how", ["no-closure", "other-attempt", "other-step", "acp-no-docker",
                                 "unproved-refusal", "malformed-closure"])
async def test_an_unproved_member_quarantines_the_flow_and_is_never_resumed(
        repo, monkeypatch, how):
    answer = {"no-closure": _no_closure, "other-attempt": _other_attempt,
              "other-step": _other_step, "unproved-refusal": _refused,
              "malformed-closure": _malformed,
              "acp-no-docker": _ok("review", REVIEW)}[how]
    if how == "acp-no-docker":
        _acp_plan(monkeypatch)
    launcher = Owned(_table({"group:second": answer}))
    _install(monkeypatch, launcher)
    _write(_config())
    heartbeats = []
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard

    real_stop = WorkspaceLeaseGuard.stop_heartbeat

    async def stop_heartbeat(self):
        heartbeats.append(self.session_id)
        return await real_stop(self)

    monkeypatch.setattr(WorkspaceLeaseGuard, "stop_heartbeat", stop_heartbeat)
    _outcome, stop = await _outcome_or_stop(_run(repo))
    assert stop.code == "flow.cleanup_unproved"
    flow_id = launcher.launches[0].flow_session
    store = SessionStore()
    assert store.load_meta(flow_id)["flow_state"] == "quarantined"
    assert flow_id in heartbeats
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [("group", 1)]
    assert _journal(store, flow_id) == [("intent", "group", 1)]
    assert all(launch.capability.revoked for launch in launcher.launches)
    ran = launcher.ran()
    with pytest.raises(FlowStopped) as refused:
        await _resume(flow_id)
    assert refused.value.code == RESUME_REFUSAL
    assert launcher.ran() == ran


@linux
async def test_a_member_that_cannot_be_launched_fails_without_a_session(repo, monkeypatch):
    """A failure before the member's launch is called (its capability here) starts no
    worker: the member fails as one without a session, under its real cause."""
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard

    real = WorkspaceLeaseGuard.delegate

    def delegate(self, session_id):
        if ":group:second:" in session_id:
            raise RuntimeError("no capability")
        return real(self, session_id)

    monkeypatch.setattr(WorkspaceLeaseGuard, "delegate", delegate)
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write(_config())
    _outcome, stop = await _outcome_or_stop(_run(repo))
    assert stop.code == "flow.step_failed"
    assert "could not be launched (RuntimeError: no capability)" in str(stop)
    assert [launch.step_id for launch in _group_launches(launcher)] == ["group:qa"]
    flow_id = launcher.launches[0].flow_session
    (receipt,) = engine.receipts(SessionStore(), flow_id)
    second = next(m for m in receipt["members"] if m["role"] == "second")
    assert second["session_id"] is None and second["success"] is False


@linux
async def test_an_acp_member_with_its_docker_proof_completes(repo, monkeypatch):
    _acp_plan(monkeypatch)

    def confined(launch, session):
        prefix = f"garuda-role-{session}"
        return StepResult(session, True, _block("review", REVIEW), _closure(
            launch, session, confinement={"backend": "docker",
                                          "absent": [f"{prefix}-probe", f"{prefix}-run"]}))

    launcher = Owned(_table({"group:second": confined}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    group = next(r for r in engine.receipts(SessionStore(), outcome.flow.flow_session)
                 if r["step"] == "group")
    (entry,) = [c for c in group["closures"] if c["label"] == "second"]
    assert entry["closure"]["confinement"]["backend"] == "docker"


@linux
async def test_a_member_that_writes_to_the_workspace_stops_the_group(repo, monkeypatch):
    def writes(launch, session):
        (Path(launch.workspace) / "planted.txt").write_text("x\n")
        return _ok("review", REVIEW)(launch, session)

    launcher = Owned(_table({"group:qa": writes}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.parallel_changed"
    assert str(outcome.flow.stopped) == ("flow.parallel_changed: a parallel reviewer changed "
                                         "the source")
    (group,) = engine.receipts(SessionStore(), outcome.flow.flow_session)
    assert group["status"] == "stopped" and group["outputs"] == []
    assert sorted(c["label"] for c in group["closures"]) == MEMBERS
    assert group["source_check"]["result"] != "unchanged"
    assert "build" not in [step for step, _ in launcher.ran()]


# --- stop and resume ------------------------------------------------------------------------


def _held(started: asyncio.Event, *, proved=True):
    """A member that runs until cancelled, then reports its tree closed (or not)."""
    from garuda.runtime.owned_role import StepInterrupted

    async def worker(launch, session):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if not proved:
                raise
            raise StepInterrupted(StepResult(session, False, "", _closure(
                launch, session, outcome="cancelled"), error="interrupted")) from None
        raise AssertionError("never reached")

    return worker


async def _interrupt(repo, launcher):
    task = asyncio.create_task(_run(repo))
    for _ in range(3000):  # until member A returned and member B runs
        if ("group:qa", 1) in launcher.returned and launcher.table["started"].is_set():
            break
        await asyncio.sleep(.01)
    await asyncio.sleep(.1)
    task.cancel()
    return task


@linux
async def test_a_stop_mid_group_settles_and_resume_runs_the_whole_group_again(
        repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned(_table({("group:second", 1): _held(started), "started": started}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await (await _interrupt(repo, launcher))  # settled, not cancelled
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    assert "runs the whole group again under the original checks" in str(outcome.flow.stopped)
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_resume_checkpoint"] and meta["flow_owned_shapes"] is True
    (first,) = engine.receipts(store, flow_id)
    assert first["status"] == "stopped" and first["evidence_boundary"]["boundary_digest"]
    interrupted = [c for c in first["closures"] if c.get("interrupted")]
    assert [c["label"] for c in interrupted] == ["second"]
    assert interrupted[0]["closure"]["process"]["outcome"] == "cancelled"
    # (The fake launcher writes no step session record; a real one reads cancelled.)
    if store.session_dir(interrupted[0]["session_id"]).joinpath("meta.json").exists():
        assert store.load_meta(interrupted[0]["session_id"]).get("status") in (None, "cancelled")

    coverage = []
    real = FlowRunner._evidence_coverage

    def spy(self, entries, attempts):
        coverage.append(real(self, entries, attempts))
        return coverage[-1]

    monkeypatch.setattr(FlowRunner, "_evidence_coverage", spy)
    # The resume uses the value the flow recorded, never the live setting.
    monkeypatch.setattr(gy, "owned_shapes_enabled", lambda _config: False)
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert resumed.state["verification"]["status"] == "passed"
    assert sorted(launcher.ran()[2:4]) == [("group:qa", 2), ("group:second", 2)]
    assert launcher.ran()[4:] == [("build", 1)]
    assert _journal(store, flow_id) == _pairs(("group", 1), ("group", 2), ("build", 1))
    assert {(row["step"], row["attempt"]) for row in coverage[-1]} == {
        ("group", 1), ("group", 2), ("build", 1)}


@linux
async def test_an_interrupt_with_an_unproved_member_is_never_resumed(repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned(_table({"group:second": _held(started, proved=False),
                               "started": started}))
    _install(monkeypatch, launcher)
    _write(_config())
    task = await _interrupt(repo, launcher)
    with pytest.raises(asyncio.CancelledError):
        await task
    flow_id = launcher.launches[0].flow_session
    store = SessionStore()
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [("group", 1)]
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        await _resume(flow_id)
    assert stopped.value.code == "flow.interrupted_unsettled"
    assert len(launcher.launches) == ran


@linux
async def test_a_member_interrupted_on_its_own_settles_the_attempt_as_interrupted(
        repo, monkeypatch):
    """A member's launcher raises StepInterrupted with a proved closure while the attempt
    itself is not cancelled: the attempt settles as a resumable ``flow.interrupted`` stop
    once every member closed, and a resume runs the whole group again."""
    from garuda.runtime.owned_role import StepInterrupted

    def interrupted(launch, session):
        raise StepInterrupted(StepResult(session, False, "", _closure(
            launch, session, outcome="cancelled"), error="interrupted"))

    launcher = Owned(_table({("group:second", 1): interrupted}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    (first,) = engine.receipts(store, flow_id)
    assert first["status"] == "stopped"
    assert [c["label"] for c in first["closures"] if c.get("interrupted")] == ["second"]
    assert sorted(c["label"] for c in first["closures"]) == MEMBERS
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert _journal(store, flow_id) == _pairs(("group", 1), ("group", 2), ("build", 1))


# --- review approval binding and capacity ---------------------------------------------------


@linux
async def test_a_review_approval_binds_the_build_candidate_after_a_group(repo, monkeypatch):
    def build(launch, session):
        (Path(launch.workspace) / "b.txt").write_text("b\n")
        return StepResult(session, True, _block("patch", "added b.txt"),
                          _closure(launch, session))

    launcher = Owned({"group:qa": _ok("notes", "n"), "group:second": _ok("notes", "n"),
                      "build": build, "reviewer": _ok("review", REVIEW)})
    _install(monkeypatch, launcher)
    _write(_config(steps=_steps(reviewed=True)))
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    approval = store.load_meta(flow_id)["review_approvals"]["build"]
    receipts = engine.receipts(store, flow_id)
    (built,) = [r for r in receipts if r["step"] == "build"]
    (group,) = [r for r in receipts if r["step"] == "group"]
    assert approval["candidate"]["step"] == "build"
    assert approval["candidate"]["attempt"] == built["attempt"] == 1
    assert approval["candidate"]["session_id"] == built["session_id"]
    assert approval["packet_digest"] == approval["history"][-1]["packet_digest"]
    # No group member is ever a reviewer: the reviewer ran once, as its own step.
    members = {m["session_id"] for m in group["members"]}
    reviewers = [r for r in receipts if r["step"] == "reviewer"]
    assert len(reviewers) == 1 and reviewers[0]["session_id"] not in members
    assert [launch.step_id for launch in launcher.launches
            if launch.role == "reviewer"] == ["reviewer"]


@linux
async def test_a_member_refused_for_capacity_waits_and_completes(repo, monkeypatch):
    from garuda.flows import delegate
    from garuda.runtime.capacity import CapacityUnavailable

    monkeypatch.setattr(delegate, "CAPACITY_POLL_SEC", 0.01)
    tries = []

    def second(launch, session):
        tries.append(launch.capability)
        if len(tries) == 1:
            raise CapacityUnavailable("no slot")
        return _ok("review", REVIEW)(launch, session)

    launcher = Owned(_table({"group:second": second}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert len(tries) == 2 and tries[0] is tries[1]  # one capability for the member
    group = next(r for r in engine.receipts(SessionStore(), outcome.flow.flow_session)
                 if r["step"] == "group")
    assert sorted(c["label"] for c in group["closures"]) == MEMBERS


# --- coverage of a group receipt ----------------------------------------------------------------


OWNER = {"pid": 1, "identity": "x", "pgid": 1, "epoch": 1}


def _bound_runner(repo):
    resolved = gy.resolve(gy.parse(_config()), None)
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=None)
    runner._owned_snapshot = {"lease": dict(OWNER)}
    return runner


def _member_closure(runner, role, sid, *, attempt=1, outcome="exited", **extra):
    return {"version": 1, "request_digest": "a" * 64, "session_id": sid,
            "parent_id": runner.flow_session, "step_id": f"group:{role}", "attempt": attempt,
            "parent_owner": dict(OWNER), "workspace_identity": _identity(runner.workspace),
            "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                        "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0},
            **extra}


def _group_receipt(runner, attempt=1):
    sessions = {role: str(uuid.uuid4()) for role in MEMBERS}
    return sessions, {
        "index": 0, "step": "group", "attempt": attempt, "status": "done", "success": True,
        "evidence_boundary": {"boundary_digest": "b" * 64},
        "members": [{"role": role, "session_id": sid, "success": True,
                     "outputs": [{"type": "review"}], "role_plan": {"kind": "native"}}
                    for role, sid in sessions.items()],
        "closures": [{"label": role, "session_id": sid,
                      "closure": _member_closure(runner, role, sid, attempt=attempt)}
                     for role, sid in sessions.items()]}


def _covers(runner, receipt, *, interrupted=False):
    runner._group_closures(receipt, runner.steps[0], 1, interrupted=interrupted)


def test_a_bound_group_receipt_is_accepted(repo):
    runner = _bound_runner(repo)
    _, receipt = _group_receipt(runner)
    _covers(runner, receipt)


def _tamper(runner, receipt, sessions, how):
    if how == "missing":
        receipt["closures"].pop(1)
    elif how == "duplicate-session":
        sid = sessions["qa"]
        receipt["members"][1]["session_id"] = sid
        receipt["closures"][1] = {"label": "second", "session_id": sid,
                                  "closure": _member_closure(runner, "second", sid)}
    elif how == "other-label":
        receipt["closures"][0]["label"] = "second"
        receipt["closures"][1]["label"] = "qa"
    elif how == "extra":
        sid = str(uuid.uuid4())
        receipt["closures"].append({"label": "qa", "session_id": sid,
                                    "closure": _member_closure(runner, "qa", sid)})
    elif how == "extra-label":
        sid = str(uuid.uuid4())
        receipt["closures"].append({"label": "intruder", "session_id": sid,
                                    "closure": _member_closure(runner, "intruder", sid)})
    elif how == "sessionless-with-outputs":
        receipt["members"][1].update(session_id=None, success=False)
        receipt["closures"].pop(1)
    elif how == "sessionless-succeeded":
        receipt["members"][1].update(session_id=None, outputs=[])
        receipt["closures"].pop(1)
    elif how == "member-twice":
        receipt["members"].append(dict(receipt["members"][0]))
    elif how == "member-missing":
        receipt["members"].pop(1)
        receipt["closures"].pop(1)
    elif how == "interrupted-mark":
        entry = receipt["closures"][1]
        entry["interrupted"] = True
        entry["closure"] = _member_closure(runner, "second", sessions["second"],
                                           outcome="cancelled")
    elif how == "other-attempt":
        receipt["closures"][1]["closure"]["attempt"] = 2
    elif how == "acp-no-docker":
        receipt["members"][1]["role_plan"] = {"kind": "acp", "permissions": "readonly"}


@pytest.mark.parametrize("how", ["missing", "duplicate-session", "other-label", "extra",
                                 "extra-label", "sessionless-with-outputs",
                                 "sessionless-succeeded", "member-twice", "member-missing",
                                 "interrupted-mark", "other-attempt", "acp-no-docker"])
def test_a_group_receipt_whose_closures_do_not_bind_its_members_is_refused(repo, how):
    runner = _bound_runner(repo)
    sessions, receipt = _group_receipt(runner)
    _tamper(runner, receipt, sessions, how)
    with pytest.raises(FlowStopped) as stopped:
        _covers(runner, receipt)
    # A closure that fails its binding is refused by _closed_step itself, as a delegate's is.
    unproved = {"other-attempt", "acp-no-docker"}
    assert stopped.value.code == (
        "flow.cleanup_unproved" if how in unproved else "flow.evidence_incomplete")


def test_a_member_refused_before_its_worker_started_needs_no_closure(repo):
    runner = _bound_runner(repo)
    _, receipt = _group_receipt(runner)
    receipt["members"][1].update(session_id=None, success=False, outputs=[])
    receipt["closures"].pop(1)
    _covers(runner, receipt)


def test_an_acp_members_closure_needs_its_docker_proof(repo):
    runner = _bound_runner(repo)
    sessions, receipt = _group_receipt(runner)
    sid = sessions["second"]
    receipt["members"][1]["role_plan"] = {"kind": "acp", "permissions": "readonly"}
    receipt["closures"][1]["closure"]["confinement"] = {
        "backend": "docker", "absent": [f"garuda-role-{sid}-probe", f"garuda-role-{sid}-run"]}
    _covers(runner, receipt)
    closure = runner._closed_step(
        StepResult(sid, True, "", receipt["closures"][1]["closure"]), runner.steps[0], 1,
        {"kind": "acp", "permissions": "readonly"}, session_step="group:second", member=True)
    assert closure["confinement"]["backend"] == "docker"
    assert "session_workspace_identity" not in closure and "operation_id" not in closure
    del receipt["closures"][1]["closure"]["confinement"]
    with pytest.raises(FlowStopped) as stopped:
        _covers(runner, receipt)
    assert stopped.value.code == "flow.cleanup_unproved"


def test_coverage_chooses_the_group_check_by_the_steps_definition(repo):
    runner = _bound_runner(repo)
    _, receipt = _group_receipt(runner)
    entries = [{"event": "intent", "index": 0, "step": "group", "attempt": 1},
               {"event": "receipt", "step": "group", "attempt": 1}]
    assert runner._evidence_coverage(entries, [receipt]) == [
        {"step": "group", "attempt": 1, "boundary_digest": "b" * 64}]
    for disguise in ({}, {"kind": "delegate"}):
        tampered = {**json.loads(json.dumps(receipt)), **disguise}
        tampered["closures"].pop(1)
        with pytest.raises(FlowStopped) as stopped:
            runner._evidence_coverage(entries, [tampered])
        assert stopped.value.code == "flow.evidence_incomplete"


# --- crash ------------------------------------------------------------------------------------


@pytest.mark.parametrize("owned", [False, True])
def test_a_crashed_group_attempt_is_never_continued(tmp_path, owned):
    """A checked CLI flow's and a dashboard flow's (``owned``) crashed group attempt."""
    from garuda.flows import launches

    store = SessionStore()
    flow_id = str(uuid.uuid4())
    flow_dir = engine.flow_dir(store, flow_id)
    (flow_dir / "launches").mkdir(parents=True)
    (flow_dir / engine.JOURNAL).write_text(json.dumps(
        {"event": "intent", "index": 0, "step": "group", "attempt": 1}) + "\n")
    (flow_dir / "launches" / "group-1.json").write_text(json.dumps(
        {"version": 1, "step": "group", "attempt": 1, "kind": launches.GROUP_KIND,
         "members": MEMBERS}))
    (flow_dir / "launches" / "group:qa-1.json").write_text(json.dumps(
        {"version": 1, "step": "group:qa", "attempt": 1, "backend": "linux-subreaper"}))
    meta = {"publication_policy": {"kind": "owned-flow" if owned else "flow-verification"},
            "flow": {"name": FLOW}, "flow_state": "interrupted",
            "flow_stop": {"code": crash.OWNER_LOST},
            **({"flow_operation": {"operation_id": str(uuid.uuid4())}} if owned else {})}
    before = sorted((p.relative_to(flow_dir), p.read_bytes()) for p in flow_dir.rglob("*")
                    if p.is_file())
    with pytest.raises(FlowStopped) as stopped:
        crash.prove(store, flow_id, meta, owned=owned)
    assert stopped.value.code == crash.UNSETTLED
    assert "parallel group's attempt" in str(stopped.value)
    assert "stays quarantined and is never replayed" in str(stopped.value)
    after = sorted((p.relative_to(flow_dir), p.read_bytes()) for p in flow_dir.rglob("*")
                   if p.is_file())
    assert after == before


def test_only_a_group_attempt_is_refused_as_a_groups(tmp_path):
    """Member-like ``<step>:<label>`` launch records alone (a delegate session's, say)
    never get the group wording: only the attempt's own group record does."""
    store = SessionStore()
    flow_id = str(uuid.uuid4())
    flow_dir = engine.flow_dir(store, flow_id)
    (flow_dir / "launches").mkdir(parents=True)
    (flow_dir / engine.JOURNAL).write_text(json.dumps(
        {"event": "intent", "index": 0, "step": "research", "attempt": 1}) + "\n")
    (flow_dir / "launches" / "research:r1-us-1.json").write_text(json.dumps(
        {"version": 1, "step": "research:r1-us", "attempt": 1, "backend": "linux-subreaper"}))
    meta = {"publication_policy": {"kind": "flow-verification"}, "flow": {"name": FLOW},
            "flow_state": "interrupted", "flow_stop": {"code": crash.OWNER_LOST}}
    with pytest.raises(FlowStopped) as stopped:
        crash.prove(store, flow_id, meta)
    assert stopped.value.code == crash.UNSETTLED
    assert "parallel group" not in str(stopped.value)


@linux
async def test_a_group_attempt_writes_its_own_group_launch_record(repo, monkeypatch):
    from garuda.flows import launches

    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    record = launches.read(engine.flow_dir(SessionStore(), outcome.flow.flow_session),
                           "group", 1)
    assert record["kind"] == launches.GROUP_KIND and record["members"] == MEMBERS


@linux
async def test_a_write_then_an_interrupt_stops_the_group_finally(repo, monkeypatch):
    """A member writes to the workspace, then the attempt is interrupted: the stop is
    flow.parallel_changed (final), never a resumable flow.interrupted, and the receipt
    says the attempt was interrupted, as its interrupted member's closure does."""
    started = asyncio.Event()

    def writes(launch, session):
        (Path(launch.workspace) / "planted.txt").write_text("x\n")
        return _ok("review", REVIEW)(launch, session)

    launcher = Owned(_table({"group:qa": writes, ("group:second", 1): _held(started),
                             "started": started}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await (await _interrupt(repo, launcher))
    assert outcome.flow.stopped.code == "flow.parallel_changed"
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    (group,) = engine.receipts(store, flow_id)
    assert group["status"] == "stopped" and group["stop"]["code"] == "flow.parallel_changed"
    assert group["interrupted"] is True
    assert [c["label"] for c in group["closures"] if c.get("interrupted")] == ["second"]
    assert group["source_check"]["result"] != "unchanged"
    assert not store.load_meta(flow_id).get("flow_resume_checkpoint")


@linux
async def test_a_cancel_during_the_capacity_wait_settles_and_resume_runs_the_group(
        repo, monkeypatch):
    """The second member waits for capacity (no worker started) when the flow is
    stopped: the attempt settles flow.interrupted with that member sessionless, and a
    resume runs the whole group again."""
    from garuda.flows import delegate
    from garuda.runtime.capacity import CapacityUnavailable

    monkeypatch.setattr(delegate, "CAPACITY_POLL_SEC", 0.05)
    waiting = asyncio.Event()

    def full(launch, session):
        waiting.set()
        raise CapacityUnavailable("no slot")

    launcher = Owned(_table({("group:second", 1): full, "started": waiting}))
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await (await _interrupt(repo, launcher))
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    (first,) = engine.receipts(store, flow_id)
    second = next(m for m in first["members"] if m["role"] == "second")
    assert second["session_id"] is None and second["success"] is False
    assert [c["label"] for c in first["closures"]] == ["qa"]
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert _journal(store, flow_id) == _pairs(("group", 1), ("group", 2), ("build", 1))
