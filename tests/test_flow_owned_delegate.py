"""Delegate steps in checked flows (#1172, part 1: ``mode: research`` from the CLI).

With ``approvals.owned_delegate: true`` in the user ``garuda.yaml``, a checked
``garuda flow run --check`` runs a research delegate step with every lead, worker
and citer session as an owned worker: each borrows the flow's lease through its
own capability, runs in its scratch directory, and returns only with its bound
closure proved. The attempt keeps one intent and one receipt, gets one evidence
boundary, and the flow's checks decide its verification. With the setting off, or
for anything part 1 does not cover, the refusal is exactly today's.

The engine tests drive the real checked flow service (owned evidence, the real
check under the Linux supervisor) with a fake owned launcher that publishes the
closures a real worker would; the last tests run a real owned worker.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import crash, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult

linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")

OLD_MESSAGE = (f"{engine.DELEGATE_OWNED_STOP}: {engine.DELEGATE_OWNED_REASON}; run "
               "`garuda flow run research` from a terminal without --check")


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


def _config(*, flag=True, citer=False, edit=False):
    smart = {"harness": "claude", "permissions": "smart"}
    roles = {"lead": dict(smart), "researcher": dict(smart)}
    delegate = {"lead": "lead", "worker": "researcher", "max_workers": 2, "max_rounds": 1}
    if citer:
        roles["citer"] = dict(smart)
        delegate["citer"] = "citer"
    if edit:
        delegate = {"mode": "edit", "lead": "lead", "worker": "researcher", "max_workers": 2}
    config = {"version": 1, "roles": roles,
              "flows": {"research": {"steps": [{"id": "research", "delegate": delegate}]}}}
    approvals = {}
    if flag is not None:
        approvals["owned_delegate"] = flag
    if edit:
        approvals["parallel_edits"] = True
    if approvals:
        config["approvals"] = approvals
    return config


def _write(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _task(task_id):
    return {"id": task_id, "objective": f"find {task_id}", "output_format": "bullets",
            "sources": "primary sources", "boundaries": "nothing else"}


TASKS = _block("tasks", json.dumps([_task("eu"), _task("us")]))
SUMMARY = _block("summary", "EU and US moved.")


def _notes(label):
    return _block("notes", f"notes of {label}\nSources:\nhttps://example.org/{label}")


def _closure(launch, session, *, outcome="exited"):
    """The bound closure a real owned worker publishes for this session's launch."""
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    info = Path(launch.workspace).stat()
    lent = Path(launch.capability.workspace).stat()
    return {"version": 1, "request_digest": "a" * 64, "session_id": session,
            "parent_id": launch.flow_session, "step_id": launch.step_id,
            "attempt": launch.attempt, "workspace_identity": [lent.st_dev, lent.st_ino],
            "session_workspace_identity": [info.st_dev, info.st_ino],
            "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
            "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                        "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}


class Owned:
    """A fake owned launcher: ``table[label]`` is a reply, or a callable
    ``(launch, session) -> StepResult``; it records every launch."""

    def __init__(self, table):
        self.table = table
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned and launch.delegate_session
        session = str(uuid.uuid4())
        label = launch.step_id.partition(":")[2]
        answer = self.table.get(label)
        if answer is None and label.startswith("r"):
            answer = _notes(label)
        if callable(answer):
            return await answer(launch, session)
        return StepResult(session, True, answer, _closure(launch, session))

    def labels(self):
        return [launch.step_id.partition(":")[2] for launch in self.launches]


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


async def _run(repo, check="true"):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().run("research", "What changed?", str(repo),
                                            checks=(check,))


def _journal(flow_id):
    return [(e["event"], e["step"], e["attempt"])
            for e in engine.journal(SessionStore(), flow_id)]


# --- the setting ----------------------------------------------------------------------------


def test_the_setting_is_a_user_only_boolean_off_by_default(tmp_path):
    assert not gy.owned_delegate_enabled(gy.resolve(gy.parse(_config(flag=None)), None).config)
    assert gy.owned_delegate_enabled(gy.resolve(gy.parse(_config()), None).config)
    with pytest.raises(gy.GarudaConfigError) as bad:
        gy.parse({"version": 1, "approvals": {"owned_delegate": "yes"}})
    assert "approvals.owned_delegate" in str(bad.value)
    project = gy.parse({"version": 1, "approvals": {"owned_delegate": True}})
    with pytest.raises(gy.GarudaConfigError) as widened:
        gy.resolve(gy.parse(_config(flag=None)), project)
    assert widened.value.code == "config.project_widening"
    # A project may turn it off.
    off = gy.parse({"version": 1, "approvals": {"owned_delegate": False}})
    assert not gy.owned_delegate_enabled(gy.resolve(gy.parse(_config()), off).config)


# --- refusals that stay exactly as they were ------------------------------------------------


@linux
@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_a_checked_delegate_flow_refuses_exactly_as_before(
        repo, monkeypatch, flag):
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(flag=flag))
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == engine.DELEGATE_OWNED_STOP
    assert str(stopped.value) == OLD_MESSAGE
    assert stopped.value.step == "research"
    assert launcher.launches == [] and SessionStore().list_sessions() == []


@pytest.mark.parametrize("owned", ["operation-bound-unadmitted", "checked-unadmitted"])
async def test_owned_flows_part_one_does_not_cover_refuse_exactly_as_before(repo, owned):
    """An owned run that is neither a checked CLI flow nor a dashboard flow start
    refuses with today's code and message even with the setting on. (Dashboard flow
    starts, part 3, are covered in ``tests/test_web_flow_delegate.py``.)"""
    resolved = gy.resolve(gy.parse(_config()), None)
    launcher = Owned({})
    runner = FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                        resolved, task="go", launcher=launcher)
    runner.require_owned = True
    if owned == "operation-bound-unadmitted":
        runner.operation_binding = {"workspace_identity": [0, 0]}
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert str(stopped.value) == OLD_MESSAGE
    assert launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


@linux
async def test_an_editing_delegate_step_still_refuses_checked_with_the_setting_on(
        repo, monkeypatch):
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(edit=True))
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == engine.DELEGATE_OWNED_STOP
    assert "mode: research" in str(stopped.value) and "approvals.owned_delegate" in str(stopped.value)
    assert launcher.launches == [] and SessionStore().list_sessions() == []


# --- a checked research flow ----------------------------------------------------------------


@linux
@pytest.mark.parametrize("check,verdict", [("true", "passed"), ("false", "failed")])
async def test_a_checked_research_flow_runs_owned_sessions_and_the_check_decides(
        repo, monkeypatch, check, verdict):
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "citer": SUMMARY})
    _install(monkeypatch, launcher)
    _write(_config(citer=True))
    outcome = await _run(repo, check)
    assert outcome.flow.completed, outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["state"]["verification"]["status"] == verdict
    assert len(meta["acceptance_receipts"]) == 1
    # Every session was its own owned worker in its scratch directory under the flow,
    # borrowing the flow's lease through its own capability.
    assert launcher.labels()[0] == "lead-1" and set(launcher.labels()[1:3]) == {"r1-eu", "r1-us"}
    assert launcher.labels()[3:] == ["lead-2", "citer"]
    flow_dir = engine.flow_dir(store, flow_id).resolve()
    for launch in launcher.launches:
        assert Path(launch.workspace).resolve().is_relative_to(flow_dir / "delegate")
        assert launch.capability.session_id == f"{flow_id}:{launch.step_id}:1"
        assert launch.capability.revoked  # revoked once its session returned
        assert launch.approval_handler is None
        assert launch.harness_mode == "default"
    assert len({id(launch.capability) for launch in launcher.launches}) == 5
    assert {launch.approve_kinds for launch in launcher.launches
            if launch.step_id.startswith("research:r")} == {("fetch",)}
    assert {launch.approve_kinds for launch in launcher.launches
            if not launch.step_id.startswith("research:r")} == {()}
    # One intent and one receipt for the attempt; a closure per session; one boundary.
    assert _journal(flow_id) == [("intent", "research", 1), ("receipt", "research", 1)]
    (receipt,) = engine.receipts(store, flow_id)
    assert receipt["status"] == "done" and receipt["evidence_boundary"]["boundary_digest"]
    assert [c["label"] for c in receipt["closures"]][0] == "lead-1"
    assert sorted(c["label"] for c in receipt["closures"]) == sorted(launcher.labels())
    for entry in receipt["closures"]:
        assert entry["closure"]["step_id"] == f"research:{entry['label']}"
        assert entry["closure"]["process"]["cleanup"] == {"backend": "linux-subreaper",
                                                          "echild": True}
    sessions = {m["session_id"] for m in receipt["members"]}
    assert sessions == {c["session_id"] for c in receipt["closures"]}
    manifest = json.loads((flow_dir / "evidence" / "manifest.json").read_text())
    assert [(row["step"], row["attempt"]) for row in manifest["segments"]] == [("research", 1)]
    assert manifest["changed"] == []


@linux
@pytest.mark.parametrize("bound", ["another-workspace", "scratch-as-workspace"])
async def test_a_cli_closure_bound_to_another_workspace_quarantines_the_flow(
        repo, monkeypatch, bound):
    """A checked CLI flow has no operation: a delegate session's closure must still name
    the flow's own workspace (its current identity), never another one or its scratch."""
    async def misbound(launch, session):
        closure = _closure(launch, session)
        closure["workspace_identity"] = ([1, 2] if bound == "another-workspace"
                                         else closure["session_workspace_identity"])
        return StepResult(session, True, _notes("r1-us"), closure)

    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": misbound})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
    flow_id = outcome.flow.flow_session
    assert SessionStore().load_meta(flow_id)["flow_state"] == "quarantined"
    assert "lead-2" not in launcher.labels()
    assert _journal(flow_id) == [("intent", "research", 1)]


@linux
async def test_an_unproved_session_closure_quarantines_the_flow(repo, monkeypatch):
    async def no_closure(launch, session):
        return StepResult(session, True, _notes("r1-us"), None)  # cleanup unproved

    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": no_closure})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
    flow_id = outcome.flow.flow_session
    meta = SessionStore().load_meta(flow_id)
    assert meta["flow_state"] == "quarantined" and "acceptance_receipts" not in meta
    assert "lead-2" not in launcher.labels()
    # The attempt never settles: its intent stays without a receipt.
    assert _journal(flow_id) == [("intent", "research", 1)]
    assert engine.unsettled_attempts(SessionStore(), flow_id) == [("research", 1)]
    from garuda.workspace.lease import LeaseStore

    (held,) = LeaseStore().live_holders_for_session(flow_id)  # quarantine keeps the lease
    assert held.quarantined


@linux
@pytest.mark.parametrize("sibling", ["lease", "launcher"])
async def test_an_unproved_closure_decides_even_when_a_sibling_worker_then_fails(
        repo, monkeypatch, sibling):
    """r1-us ends without a closure, which quarantines the lease; r1-eu (first in task
    order) then fails, on the quarantined lease or with a launcher error. The unproved
    closure still decides."""
    proved = asyncio.Event()

    async def no_closure(launch, session):
        proved.set()
        return StepResult(session, True, _notes("r1-us"), None)  # cleanup unproved

    async def after_quarantine(launch, session):
        await proved.wait()
        for _ in range(50):  # until r1-us's quarantine is recorded
            await asyncio.sleep(0.01)
        if sibling == "launcher":
            raise RuntimeError("the launcher failed")
        return StepResult(session, True, _notes("r1-eu"), _closure(launch, session))

    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": no_closure,
                      "r1-eu": after_quarantine})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
    # The unproved closure itself decides, not the sibling's lease error.
    assert "without bound descendant closure" in str(outcome.flow.stopped)
    flow_id = outcome.flow.flow_session
    assert SessionStore().load_meta(flow_id)["flow_state"] == "quarantined"
    assert _journal(flow_id) == [("intent", "research", 1)]
    assert engine.unsettled_attempts(SessionStore(), flow_id) == [("research", 1)]


@linux
async def test_a_lead_refusal_settles_and_resume_continues(repo, monkeypatch):
    async def refused(launch, session):
        return StepResult(session, False, "", _closure(launch, session),
                          refusal={"code": "role.harness_unavailable",
                                   "message": "the harness is logged out"})

    launcher = Owned({"lead-1": refused})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "role.harness_unavailable"
    flow_id = outcome.flow.flow_session
    assert SessionStore().load_meta(flow_id)["flow_resume_checkpoint"]
    launcher.table.update({"lead-1": TASKS, "lead-2": SUMMARY})
    from garuda.flows.service import FlowExecutionService

    resumed = await FlowExecutionService().resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert resumed.state["verification"]["status"] == "passed"


# --- interrupts and crashes ------------------------------------------------------------------


def _interrupting(started: asyncio.Event, *, proved: bool = True):
    """A worker session that runs until cancelled, then reports its tree closed
    (``proved``) or ends with a bare cancellation (its closure unknown)."""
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


def _settled(launcher, label):
    """Whether worker ``label`` has its settled record in the attempt's progress file."""
    if not launcher.launches:
        return False
    path = (engine.flow_dir(SessionStore(), launcher.launches[0].flow_session) / "progress"
            / "research-1.delegate.jsonl")
    try:
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return False
    return any(row.get("event") == "worker" and row.get("label") == label for row in rows)


async def _interrupt(repo, launcher, started):
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(3000):  # until the other worker of the round has settled (30 s)
        if _settled(launcher, "r1-eu"):
            break
        await asyncio.sleep(.01)
    await asyncio.sleep(.1)
    task.cancel()
    return task


@linux
async def test_an_interrupt_mid_worker_settles_and_resume_runs_only_what_is_missing(
        repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": _interrupting(started)})
    _install(monkeypatch, launcher)
    _write(_config())
    task = await _interrupt(repo, launcher, started)
    outcome = await task  # settled, not cancelled
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "stopped" and meta["flow_resume_checkpoint"]
    (first,) = engine.receipts(store, flow_id)
    assert first["status"] == "stopped" and first["evidence_boundary"]["boundary_digest"]
    interrupted = [c for c in first["closures"] if c.get("interrupted")]
    assert [c["label"] for c in interrupted] == ["r1-us"]
    assert interrupted[0]["closure"]["process"]["outcome"] == "cancelled"

    launcher.table["r1-us"] = _notes("r1-us")
    ran = len(launcher.launches)
    from garuda.flows.service import FlowExecutionService

    resumed = await FlowExecutionService().resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert resumed.state["verification"]["status"] == "passed"
    # Only the interrupted worker and the next lead turn ran again.
    assert launcher.labels()[ran:] == ["r1-us", "lead-2"]
    assert _journal(flow_id) == [("intent", "research", 1), ("receipt", "research", 1),
                                 ("intent", "research", 2), ("receipt", "research", 2)]
    second = engine.receipts(store, flow_id)[1]
    reused = {m["role"] for m in second["members"] if m.get("reused_from") == 1}
    assert reused == {"lead-1", "r1-eu"}
    assert sorted(c["label"] for c in second["closures"]) == ["lead-2", "r1-us"]


@linux
async def test_an_interrupt_with_an_unproved_session_is_never_resumed(repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY,
                      "r1-us": _interrupting(started, proved=False)})
    _install(monkeypatch, launcher)
    _write(_config())
    task = await _interrupt(repo, launcher, started)
    with pytest.raises(asyncio.CancelledError):
        await task
    store = SessionStore()
    (flow_id,) = [m["session_id"] for m in store.list_sessions(limit=None) if m.get("kind") == "flow"]
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [("research", 1)]
    from garuda.flows.service import FlowExecutionService

    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        await FlowExecutionService().resume(flow_id)
    assert stopped.value.code == "flow.interrupted_unsettled"
    assert len(launcher.launches) == ran


def test_a_crashed_delegate_attempt_is_never_continued(tmp_path):
    store = SessionStore()
    flow_id = str(uuid.uuid4())
    flow_dir = engine.flow_dir(store, flow_id)
    (flow_dir / "progress").mkdir(parents=True)
    (flow_dir / engine.JOURNAL).write_text(json.dumps(
        {"event": "intent", "index": 0, "step": "research", "attempt": 1}) + "\n")
    (flow_dir / "progress" / "research-1.delegate.jsonl").write_text(
        json.dumps({"event": "start", "attempt": 1}) + "\n")
    meta = {"publication_policy": {"kind": "flow-verification"}, "flow": {"name": "research"},
            "flow_state": "interrupted", "flow_stop": {"code": crash.OWNER_LOST}}
    with pytest.raises(FlowStopped) as stopped:
        crash.prove(store, flow_id, meta)
    assert stopped.value.code == crash.UNSETTLED
    assert "delegate step's attempt" in str(stopped.value)
    assert "stays quarantined and is never replayed" in str(stopped.value)


# --- a real owned worker ---------------------------------------------------------------------


@linux
async def test_a_real_owned_delegate_session_runs_in_its_scratch_and_proves_closure(tmp_path):
    import yaml

    from garuda.acp.fake_agent import MODE_AUTHORITY
    from garuda.flows.engine import StepLaunch
    from garuda.flows.launch import launch_step
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard
    from garuda.runtime.roles import RolePlan

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    fixture = tmp_path / "fixture_acp.py"
    fixture.write_text(f"import sys\nsys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
                       "from garuda.acp import fake_agent\n"
                       "raise SystemExit(fake_agent.main(['--profile', 'success']))\n")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 2}}))
    store = SessionStore()
    parent = WorkspaceLeaseGuard(str(workspace), str(uuid.uuid4()))
    parent.acquire()
    parent.start_heartbeat()
    try:
        scratch = engine.flow_dir(store, parent.session_id) / "delegate" / "research-1" / "lead-1"
        scratch.mkdir(parents=True)
        role = RolePlan("lead", "owned-acp", "acp", permissions="auto")

        def launch(where, label="lead-1"):
            step = f"research:{label}"
            return StepLaunch(parent.session_id, step, "lead", role, "say done", str(where),
                              parent.delegate(f"{parent.session_id}:{step}:1"), 1, False, store,
                              require_owned=True, approve_kinds=("fetch",),
                              delegate_session=True)

        result = await launch_step(launch(scratch))
        assert result.success, result.error
        assert result.closure["step_id"] == "research:lead-1" and result.closure["attempt"] == 1
        assert result.closure["process"]["cleanup"] == {"backend": "linux-subreaper",
                                                        "echild": True}
        info, lent = scratch.stat(), workspace.stat()
        # Bound to the workspace its capability lends, its scratch directory beside it.
        assert result.closure["workspace_identity"] == [lent.st_dev, lent.st_ino]
        assert result.closure["session_workspace_identity"] == [info.st_dev, info.st_ino]
        meta = store.load_meta(result.session_id)
        assert Path(meta["workspace"]).resolve() == scratch.resolve()
        assert not parent._quarantined
        # A delegate session never runs outside its own flow's private directory,
        # not even in the workspace its capability lends.
        for where in (workspace, tmp_path):
            with pytest.raises(ValueError, match="private directory"):
                await launch_step(launch(where, "lead-2"))
        assert not parent._quarantined
    finally:
        await parent.release()


# --- review fixes (#1179): session records, closure binding, scratch layout -----------------


def _recording(started: asyncio.Event, seen: dict, *, proved: bool = True):
    """A worker that opens its step-session record ``running``, as a real owned worker
    does, runs until cancelled, then reports its tree closed (or not)."""
    from garuda.runtime.owned_role import StepInterrupted

    async def worker(launch, session):
        store = SessionStore()
        store.begin(session, "w", "m", "a", launch.workspace)
        store.update_meta(session, {"status": "running"})
        seen[launch.step_id] = session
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


@linux
async def test_an_interrupted_sessions_record_is_settled_cancelled(repo, monkeypatch):
    started, seen = asyncio.Event(), {}
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": _recording(started, seen)})
    _install(monkeypatch, launcher)
    _write(_config())
    task = await _interrupt(repo, launcher, started)
    outcome = await task
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    meta = SessionStore().load_meta(seen["research:r1-us"])
    assert meta["status"] == "cancelled" and meta["error_code"] == engine.INTERRUPTED_STOP


@linux
async def test_a_proved_session_record_is_settled_even_when_the_cancellation_stands(
        repo, monkeypatch):
    """r1-us closes provably, r1-eu does not: the cancellation stands, the intent stays
    unsettled, and only the proved session's record reads cancelled."""
    started, seen = asyncio.Event(), {}
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY,
                      "r1-us": _recording(started, seen),
                      "r1-eu": _recording(asyncio.Event(), seen, proved=False)})
    _install(monkeypatch, launcher)
    _write(_config())
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(200):
        if "research:r1-eu" in seen:
            break
        await asyncio.sleep(.01)
    await asyncio.sleep(.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    store = SessionStore()
    assert store.load_meta(seen["research:r1-us"])["status"] == "cancelled"
    assert store.load_meta(seen["research:r1-eu"])["status"] == "running"
    flow_id = launcher.launches[0].flow_session
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [("research", 1)]


@linux
async def test_an_interrupt_whose_closure_cannot_be_proved_is_never_settled(repo, monkeypatch):
    """r1-us is interrupted but its closure is unprovable (outcome ``killed``): the
    cancellation stands, the intent stays unsettled and the lease quarantined."""
    from garuda.runtime.owned_role import StepInterrupted

    started = asyncio.Event()

    async def worker(launch, session):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise StepInterrupted(StepResult(session, False, "", _closure(
                launch, session, outcome="killed"), error="interrupted")) from None

    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": worker})
    _install(monkeypatch, launcher)
    _write(_config())
    task = await _interrupt(repo, launcher, started)
    with pytest.raises(asyncio.CancelledError):
        await task
    store = SessionStore()
    flow_id = launcher.launches[0].flow_session
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [("research", 1)]
    from garuda.workspace.lease import LeaseStore

    (held,) = LeaseStore().live_holders_for_session(flow_id)
    assert held.quarantined


@linux
async def test_the_evidence_boundary_is_taken_after_the_workspace_check(repo, monkeypatch):
    from garuda.flows import delegate
    from garuda.workspace.no_edits import NoEditsGuard

    order = []
    real_check, real_boundary = NoEditsGuard.check, delegate._owned_boundary

    def check(self, *args, **kwargs):
        order.append("check")
        return real_check(self, *args, **kwargs)

    async def boundary(*args, **kwargs):
        order.append("boundary")
        return await real_boundary(*args, **kwargs)

    monkeypatch.setattr(NoEditsGuard, "check", check)
    monkeypatch.setattr(delegate, "_owned_boundary", boundary)
    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert order == ["check", "boundary"]


@linux
async def test_an_unproved_start_refusal_stops_the_heartbeat_and_quarantines(repo, monkeypatch):
    from garuda.runtime.roles import RoleRefused

    async def refuses(launch, session):
        exc = RoleRefused("role.start_failed", "its harness may still run")
        exc.harness_closed = None  # nothing proves its harness gone
        raise exc

    launcher = Owned({"lead-1": refuses})
    _install(monkeypatch, launcher)
    _write(_config())
    heartbeats = []
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard

    real_stop = WorkspaceLeaseGuard.stop_heartbeat

    async def stop_heartbeat(self):
        heartbeats.append(self.session_id)
        return await real_stop(self)

    monkeypatch.setattr(WorkspaceLeaseGuard, "stop_heartbeat", stop_heartbeat)
    try:
        outcome = await _run(repo)
        stop = outcome.flow.stopped
    except FlowStopped as exc:
        stop = exc
    flow_id = launcher.launches[0].flow_session
    assert stop is not None and SessionStore().load_meta(flow_id)["flow_state"] == "quarantined"
    assert flow_id in heartbeats
    assert launcher.launches[0].capability.revoked


@linux
async def test_unusable_tasks_settle_and_the_checked_flow_resumes(repo, monkeypatch):
    launcher = Owned({"lead-1": "no tasks here", "lead-1-repair": "still none"})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.tasks_invalid"
    flow_id = outcome.flow.flow_session
    launcher.table.update({"lead-1": TASKS, "lead-2": SUMMARY})
    from garuda.flows.service import FlowExecutionService

    resumed = await FlowExecutionService().resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert _journal(flow_id) == [("intent", "research", 1), ("receipt", "research", 1),
                                 ("intent", "research", 2), ("receipt", "research", 2)]


def _gate_runner(repo, **fields):
    resolved = gy.resolve(gy.parse(_config()), None)
    runner = FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                        resolved, task="go", launcher=Owned({}))
    runner.require_owned = True
    runner.verification_cli_checks = ("true",)
    for key, value in fields.items():
        setattr(runner, key, value)
    return runner


@pytest.mark.parametrize("field", [None, "background_admission", "quota_recovery",
                                   "operation_binding", "launch_kind", "unchecked"])
def test_the_gate_admits_only_a_checked_cli_flow(repo, field):
    fields = {"background_admission": {"queued": True}, "quota_recovery": object(),
              "operation_binding": {"workspace_identity": [0, 0]}, "launch_kind": "run",
              "unchecked": None}
    if field is None:
        runner = _gate_runner(repo)
        runner._owned_delegate_gate()
        assert runner.owned_delegate is True
        return
    if field == "unchecked":
        runner = _gate_runner(repo, verification_cli_checks=None)
    else:
        runner = _gate_runner(repo, **{field: fields[field]})
    with pytest.raises(FlowStopped) as stopped:
        runner._owned_delegate_gate()
    assert str(stopped.value) == OLD_MESSAGE and runner.owned_delegate is False


async def test_a_crashed_delegate_attempt_is_never_settled_by_the_engine(repo):
    runner = _gate_runner(repo)
    with pytest.raises(FlowStopped) as stopped:
        await runner._settle_crashed({"step": "research", "attempt": 1}, {}, None)
    assert stopped.value.code == "flow.verification_reconciliation_required"


# The closure binding of a delegate receipt (#1172 review).

OWNER = {"pid": 1, "identity": "x", "pgid": 1, "epoch": 1}
ROLES = {"lead": "lead", "r": "researcher"}


def _bound_runner(repo, config=None):
    resolved = gy.resolve(gy.parse(config or _config()), None)
    runner = FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                        resolved, task="go", launcher=None)
    runner._owned_snapshot = {"lease": dict(OWNER)}
    return runner


def _bound_closure(runner, label, sid, *, attempt=1, outcome="exited"):
    return {"version": 1, "request_digest": "a" * 64, "session_id": sid,
            "parent_id": runner.flow_session, "step_id": f"research:{label}",
            "attempt": attempt, "parent_owner": dict(OWNER),
            # Part 3 binding: the flow workspace it lent, and the session scratch directory.
            "workspace_identity": [os.stat(runner.workspace).st_dev, os.stat(runner.workspace).st_ino],
            "session_workspace_identity": [1, 2],
            "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                        "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}


def _member(label, sid, **extra):
    role = "lead" if label.startswith("lead") else "researcher"
    return {"role": label, "role_name": role, "session_id": sid, "status": "settled",
            "outputs": [], **extra}


def _bound_receipt(runner, attempt=1):
    sessions = {label: str(uuid.uuid4()) for label in ("lead-1", "r1-eu", "r1-us", "lead-2")}
    return sessions, {
        "kind": "delegate", "step": "research", "attempt": attempt,
        "members": [_member(label, sid) for label, sid in sessions.items()],
        "closures": [{"label": label, "session_id": sid,
                      "closure": _bound_closure(runner, label, sid, attempt=attempt)}
                     for label, sid in sessions.items()]}


def _covers(runner, receipt, attempt=1, *, interrupted=False, history=None):
    runner._delegate_closures(receipt, runner.steps[0], attempt, interrupted=interrupted,
                              history=history)


def test_a_bound_delegate_receipt_is_accepted(repo):
    runner = _bound_runner(repo)
    _, receipt = _bound_receipt(runner)
    _covers(runner, receipt)


def _tamper(runner, receipt, sessions, how):
    if how == "duplicate":
        receipt["closures"].append(dict(receipt["closures"][0]))
    elif how == "missing":
        receipt["closures"].pop(1)
    elif how == "other-label":
        eu = sessions["r1-eu"]
        receipt["closures"][1] = {"label": "lead-2", "session_id": eu,
                                  "closure": _bound_closure(runner, "lead-2", eu)}
    elif how == "other-role":
        receipt["members"][1]["role_name"] = "lead"
    elif how == "interrupted-mark":
        entry = receipt["closures"][1]
        entry["interrupted"] = True
        entry["closure"] = _bound_closure(runner, "r1-eu", sessions["r1-eu"],
                                          outcome="cancelled")
    elif how == "no-session":
        receipt["members"][1]["session_id"] = ""
    elif how == "no-session-key":
        del receipt["members"][1]["session_id"]
    elif how == "reused-same-attempt":
        receipt["members"][1]["reused_from"] = 1
        receipt["closures"].pop(1)
    elif how == "reused-bogus":
        receipt["members"][1]["reused_from"] = "bogus"
        receipt["closures"].pop(1)


@pytest.mark.parametrize("how", ["duplicate", "missing", "other-label", "other-role",
                                 "interrupted-mark", "no-session", "no-session-key",
                                 "reused-same-attempt", "reused-bogus"])
def test_a_delegate_receipt_whose_closures_do_not_bind_its_members_is_refused(repo, how):
    runner = _bound_runner(repo)
    sessions, receipt = _bound_receipt(runner)
    _tamper(runner, receipt, sessions, how)
    with pytest.raises(FlowStopped) as stopped:
        _covers(runner, receipt)
    assert stopped.value.code == "flow.evidence_incomplete"


def test_a_member_refused_before_its_session_started_needs_no_closure(repo):
    runner = _bound_runner(repo)
    sessions, receipt = _bound_receipt(runner)
    receipt["members"][1].update(session_id=None, status="failed")
    receipt["closures"].pop(1)
    _covers(runner, receipt)
    receipt["members"][1]["outputs"] = [{"type": "notes"}]  # but it produced nothing
    with pytest.raises(FlowStopped):
        _covers(runner, receipt)


def test_a_reused_member_needs_its_closure_in_the_earlier_attempt(repo):
    runner = _bound_runner(repo)
    sessions, first = _bound_receipt(runner)
    _, second = _bound_receipt(runner, attempt=2)
    # Attempt 2 reuses attempt 1's lead turn (answered by its repair) and r1-eu.
    repair = str(uuid.uuid4())
    first["closures"].append({"label": "lead-1-repair", "session_id": repair,
                              "closure": _bound_closure(runner, "lead-1-repair", repair)})
    second["members"][0] = _member("lead-1", repair, reused_from=1)
    second["members"][1] = _member("r1-eu", sessions["r1-eu"], reused_from=1)
    second["closures"] = [c for c in second["closures"] if c["label"] not in ("lead-1", "r1-eu")]
    history = {("research", 1): first, ("research", 2): second}
    _covers(runner, second, 2, history=history)
    # Not without the history, nor when the earlier attempt lacks the closure or
    # holds it under another label.
    with pytest.raises(FlowStopped):
        _covers(runner, second, 2)
    first["closures"] = [c for c in first["closures"] if c["label"] != "r1-eu"]
    with pytest.raises(FlowStopped):
        _covers(runner, second, 2, history=history)
    first["closures"].append({"label": "r1-us", "session_id": sessions["r1-eu"],
                              "closure": _bound_closure(runner, "r1-us", sessions["r1-eu"])})
    with pytest.raises(FlowStopped):
        _covers(runner, second, 2, history=history)


def test_a_part_one_receipt_of_an_editing_step_is_refused(repo):
    runner = _bound_runner(repo, _config(edit=True))
    _, receipt = _bound_receipt(runner)
    with pytest.raises(FlowStopped):
        _covers(runner, receipt)


# The owned worker's directory and approved kinds (#1172 review).


def _scratch_payload(store, flow, *, step="research:lead-1", attempt=1, **extra):
    return {"kind": "acp", "no_edits": False, "sessions_root": str(store.root),
            "flow": {"flow_session": flow, "step": step, "attempt": attempt},
            "session_workspace_identity": [1, 2], **extra}


def _scratch_dir(store, flow, label="lead-1", attempt=1):
    path = engine.flow_dir(store, flow) / "delegate" / f"research-{attempt}" / label
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize("case", ["root", "receipts", "evidence", "sibling-prefix", "dotdot",
                                  "symlink-out", "other-flow", "other-label", "other-attempt",
                                  "attempt-dir", "missing"])
def test_a_delegate_session_runs_only_in_its_own_scratch(tmp_path, case):
    from types import SimpleNamespace

    from garuda.runtime.owned_role import _delegate_scratch

    store, flow = SessionStore(), str(uuid.uuid4())
    root = engine.flow_dir(store, flow)
    own = _scratch_dir(store, flow)
    payload = _scratch_payload(store, flow)
    assert _delegate_scratch(payload, SimpleNamespace(workspace=str(own))) == str(own.resolve())
    where = {"root": root, "receipts": root / "receipts", "evidence": root / "evidence",
             "sibling-prefix": root.parent / "flow2",
             "dotdot": own / ".." / "..",
             "symlink-out": root / "delegate" / "link",
             "other-flow": _scratch_dir(store, str(uuid.uuid4())),
             "other-label": _scratch_dir(store, flow, "lead-2"),
             "other-attempt": _scratch_dir(store, flow, attempt=2),
             "attempt-dir": own.parent, "missing": own.parent / "lead-3"}[case]
    if case in ("receipts", "evidence", "sibling-prefix"):
        where.mkdir(parents=True, exist_ok=True)
    if case == "symlink-out":
        where.symlink_to(tmp_path)
    with pytest.raises(ValueError):
        _delegate_scratch(payload, SimpleNamespace(workspace=str(where)))


@pytest.mark.parametrize("bad", [{"kind": "native"}, {"no_edits": True}, {"no_edits": None},
                                 {"workspace_plan": {}}])
def test_a_delegate_session_is_an_editable_acp_session(bad):
    from types import SimpleNamespace

    from garuda.runtime.owned_role import _delegate_scratch

    store, flow = SessionStore(), str(uuid.uuid4())
    own = _scratch_dir(store, flow)
    with pytest.raises(ValueError):
        _delegate_scratch({**_scratch_payload(store, flow), **bad},
                          SimpleNamespace(workspace=str(own)))


async def test_an_owned_researcher_keeps_its_approved_fetch_kind(tmp_path, monkeypatch):
    """The owned request carries the worker's approved kinds and the worker passes them
    to its session (and nothing for a non-delegate session)."""
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime import role_worker
    from garuda.runtime.role_request import freeze_acp, freeze_role
    from garuda.runtime.roles import RolePlan

    seen = {}

    async def answer(*_a, **kwargs):
        seen.update(kwargs)
        return {"session_id": "owned-1", "status": "completed", "reply": "ok"}

    monkeypatch.setattr("garuda.interfaces.runtime_cli.run_acp_task", answer)
    role = RolePlan(role="researcher", runtime_id="claude", kind="acp", permissions="smart")

    class Control:
        approve = None
        answerer = None

    def payload(**extra):
        return {"request": {
            "kind": "acp", "role": json.loads(json.dumps(freeze_role(role))),
            "sessions_root": str(tmp_path / "sessions"), "session_id": "owned-1",
            "prompt": "p", "workspace": str(tmp_path), "flow": "f", "no_edits": False,
            "manifest": freeze_acp(prepare_runtime_catalog(tmp_path), "claude"), **extra}}

    await role_worker.execute(payload(delegate_session=True, approve_kinds=["fetch"]), Control())
    assert tuple(seen["approvals_allow_kinds"]) == ("fetch",)
    seen.clear()
    await role_worker.execute(payload(approve_kinds=["fetch"]), Control())
    assert "approvals_allow_kinds" not in seen


@linux
async def test_the_owned_request_carries_a_workers_approved_kinds(tmp_path):
    import yaml

    from garuda.acp.fake_agent import MODE_AUTHORITY
    from garuda.flows.engine import StepLaunch
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard
    from garuda.runtime.owned_role import prepare_owned_step
    from garuda.runtime.roles import RolePlan

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, "-c", "pass"], "version": "1"}]}))
    store = SessionStore()
    parent = WorkspaceLeaseGuard(str(workspace), str(uuid.uuid4()))
    parent.acquire()
    try:
        role = RolePlan("researcher", "owned-acp", "acp", permissions="auto")
        scratch = _scratch_dir(store, parent.session_id, "r1-eu")

        def request(kinds, delegate=True):
            launch = StepLaunch(parent.session_id, "research:r1-eu", "researcher", role, "go",
                                str(scratch), parent.delegate("x"), 1, False, store,
                                require_owned=True, approve_kinds=kinds,
                                delegate_session=delegate)
            return json.loads(prepare_owned_step(launch).payload)

        worker = request(("fetch",))
        assert worker["delegate_session"] is True and worker["approve_kinds"] == ["fetch"]
        lead = request(())
        assert lead["delegate_session"] is True and "approve_kinds" not in lead
        plain = request(("fetch",), delegate=False)
        assert "delegate_session" not in plain and "approve_kinds" not in plain
    finally:
        await parent.release()
