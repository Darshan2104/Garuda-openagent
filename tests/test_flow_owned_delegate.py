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
async def test_an_unproved_closure_decides_even_when_a_sibling_worker_then_fails(repo, monkeypatch):
    """r1-us ends without a closure, which quarantines the lease; r1-eu (first in task
    order) then fails on the quarantined lease. The unproved closure still decides."""
    proved = asyncio.Event()

    async def no_closure(launch, session):
        proved.set()
        return StepResult(session, True, _notes("r1-us"), None)  # cleanup unproved

    async def after_quarantine(launch, session):
        await proved.wait()
        for _ in range(50):  # until r1-us's quarantine is recorded
            await asyncio.sleep(0.01)
        return StepResult(session, True, _notes("r1-eu"), _closure(launch, session))

    launcher = Owned({"lead-1": TASKS, "lead-2": SUMMARY, "r1-us": no_closure,
                      "r1-eu": after_quarantine})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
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


async def _interrupt(repo, launcher, started):
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(200):  # until the other worker of the round has settled
        if "r1-eu" in launcher.labels():
            break
        await asyncio.sleep(.01)
    await asyncio.sleep(.2)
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
