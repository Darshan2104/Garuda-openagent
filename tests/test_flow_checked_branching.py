"""``on_result`` branching in checked flows (#1207 part 3: ``approvals.owned_shapes``).

With ``approvals.owned_shapes: true`` in the user ``garuda.yaml`` (and ``flows:
{branching: true}`` in ``settings.yaml``, as from a terminal), a checked ``garuda
flow run --check`` runs a flow whose steps route on their results: every visit is
an owned attempt with its own closure proof, intent, receipt and evidence boundary;
a routed failure stays in the evidence coverage; the flow's checks run once, on the
final workspace; and a stop and resume continues the path with the same hop counts.
A flow with a check step stays refused whatever the setting, and with the setting
off the refusal is exactly today's.

The engine tests drive the real checked flow service (owned evidence, the real
check under the Linux supervisor) with a fake owned launcher that publishes the
closures a real worker would.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import branching, engine
from garuda.flows.engine import FlowStopped, StepResult

linux = pytest.mark.skipif(sys.platform != "linux", reason="checked flows require Linux")

FLOW = "loop"
APPROVE = "verdict: approve\nfindings:\n- [minor] could be shorter"
ROLES = {"coder": {"harness": "claude", "permissions": "smart"},
         "tester": {"harness": "native", "model_id": "t/1", "write_policy": "no-edits"},
         "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}
BUILD = {"id": "build", "role": "coder", "outputs": ["patch"]}
FIX = {"id": "fix", "role": "coder", "outputs": ["patch"], "on_result": {"done": "test"}}


def _test(max_hops=2):
    return {"id": "test", "role": "tester", "write_policy": "no-edits", "inputs": ["patch"],
            "outputs": ["notes"], "on_result": {"flow.step_failed": "fix"}, "max_hops": max_hops}


LOOP = [BUILD, _test(), FIX]
CHECK_STEP = [BUILD, {"id": "test", "check": {"run": "true"}}]
REVIEWED = [{"id": "build", "role": "coder", "outputs": ["patch"],
             "review": {"by": "reviewer", "max_rounds": 1}},
            {"id": "qa", "role": "tester", "write_policy": "no-edits", "inputs": ["patch"],
             "outputs": ["notes"], "on_result": {"flow.step_failed": "fixer"}, "max_hops": 1},
            {"id": "fixer", "role": "coder", "on_result": {"done": "build"}},
            {"id": "reviewer", "role": "reviewer", "write_policy": "no-edits",
             "inputs": ["patch"], "outputs": ["review"]}]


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


@pytest.fixture
def branching_on():
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  branching: true\n")


@pytest.fixture
def checks_on():
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "flows:\n  branching: true\n  check_steps: true\n")


def _config(*, flag=True, steps=None):
    config = {"version": 1, "roles": dict(ROLES), "flows": {FLOW: {"steps": steps or LOOP}}}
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


def _closure(launch, session, *, outcome="exited"):
    """The bound closure an owned worker publishes (the engine verifies every field)."""
    lease = launch.capability._parent.snapshot_ownership()["lease"]
    return {"version": 1, "request_digest": "a" * 64, "session_id": session,
            "parent_id": launch.flow_session, "step_id": launch.step_id,
            "attempt": launch.attempt, "workspace_identity": _identity(launch.workspace),
            **({"operation_id": launch.operation_id} if launch.operation_id else {}),
            "parent_owner": {key: lease[key] for key in ("pid", "identity", "pgid", "epoch")},
            "process": {"cleanup": {"backend": "linux-subreaper", "echild": True},
                        "outcome": outcome, "supervisor": {}, "command": {}, "exit_code": 0}}


def _failed(launch, session):
    return StepResult(session, False, "", _closure(launch, session),
                      error="the tests failed")


def _ok(kind=None, text="done"):
    def answer(launch, session):
        return StepResult(session, True, _block(kind, text) if kind else text,
                          _closure(launch, session))
    return answer


def _patch(launch, session):
    (Path(launch.workspace) / f"{launch.step_id}.txt").write_text(f"{launch.attempt}\n")
    return StepResult(session, True, _block("patch", f"{launch.step_id} {launch.attempt}"),
                      _closure(launch, session))


class Owned:
    """A fake owned launcher: ``table[(step, attempt)]`` (or ``table[step]``) is a
    callable ``(launch, session) -> StepResult`` (async or not); it records every
    launch."""

    def __init__(self, table):
        self.table = table
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        session = str(uuid.uuid4())
        answer = self.table.get((launch.step_id, launch.attempt)) or self.table[launch.step_id]
        result = answer(launch, session)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    def ran(self):
        return [(launch.step_id, launch.attempt) for launch in self.launches]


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


def _attempts(store, flow_id):
    return sorted((r["step"], r["attempt"], r["status"], (r.get("stop") or {}).get("code"))
                  for r in engine.receipts(store, flow_id))


def _path(store, flow_id):
    state = store.load_meta(flow_id)["flow_branch"]
    return state, [(row["step"], row["attempt"], row["result"], row["to"])
                   for row in state["path"]]


def _unchecked(store, flow_id):
    """Asserts, inside a visit, that the flow's checks have not run yet."""
    assert not store.load_meta(flow_id).get("acceptance_receipts")


def _covered(store, flow_id):
    for row in engine.receipts(store, flow_id):
        assert row["closure"]["attempt"] == row["attempt"]
        assert row["closure"]["step_id"] == row["step"]
        assert row["evidence_boundary"]["boundary_digest"]


async def _refused_resume(flow_id, launcher):
    ran = launcher.ran()
    try:
        resumed = await _resume(flow_id)
    except FlowStopped:
        pass
    else:
        assert not resumed.flow.completed
    assert launcher.ran() == ran


# --- with the setting off, or a check step, today's refusal ---------------------------------


@linux
@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_a_checked_flow_refuses_branching_exactly_as_before(
        repo, monkeypatch, branching_on, flag):
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(flag=flag))
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == branching.UNSUPPORTED_STOP
    assert str(stopped.value) == f"{branching.UNSUPPORTED_STOP}: {branching.UNSUPPORTED_MESSAGE}"
    assert launcher.launches == [] and SessionStore().list_sessions() == []
    from garuda.workspace.lease import LeaseStore

    assert LeaseStore().holders_of(repo) == [] and LeaseStore().possibly_live_holders() == []


@linux
async def test_with_the_setting_on_a_check_step_is_refused_exactly_as_before(
        repo, monkeypatch, checks_on):
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_config(steps=CHECK_STEP))
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == branching.UNSUPPORTED_STOP
    assert (str(stopped.value)
            == f"{branching.UNSUPPORTED_STOP}: {branching.CHECK_UNSUPPORTED_MESSAGE}")
    assert launcher.launches == [] and SessionStore().list_sessions() == []


def test_quota_recovery_still_refuses_branching_with_the_setting_on(repo, branching_on):
    from garuda.flows.engine import FlowRunner

    _write(_config())
    resolved = gy.resolve(gy.parse(_config()), None)
    launcher = Owned({})
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher)
    runner.quota_recovery = object()
    with pytest.raises(FlowStopped) as stopped:
        asyncio.run(runner.run())
    assert stopped.value.code == branching.UNSUPPORTED_STOP
    assert launcher.launches == []


# --- with the setting on, from the CLI ---------------------------------------------------------


@linux
async def test_a_checked_flow_routes_a_failure_to_fix_and_back(repo, monkeypatch, branching_on):
    store = SessionStore()

    def second(launch, session):
        # Every earlier visit settled with its evidence boundary; the checks never ran.
        _unchecked(store, launch.flow_session)
        assert _attempts(store, launch.flow_session) == [
            ("build", 1, "done", None), ("fix", 1, "done", None),
            ("test", 1, "stopped", "flow.step_failed")]
        return _ok("notes", "all green")(launch, session)

    launcher = Owned({"build": _patch, ("test", 1): _failed, ("test", 2): second,
                      "fix": _patch})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    flow_id = outcome.flow.flow_session
    assert launcher.ran() == [("build", 1), ("test", 1), ("fix", 1), ("test", 2)]
    assert _attempts(store, flow_id) == [("build", 1, "done", None), ("fix", 1, "done", None),
                                         ("test", 1, "stopped", "flow.step_failed"),
                                         ("test", 2, "done", None)]
    assert _journal(store, flow_id) == _pairs(("build", 1), ("test", 1), ("fix", 1), ("test", 2))
    # The routed failure is covered as every other attempt: closure and boundary.
    _covered(store, flow_id)
    state, path = _path(store, flow_id)
    assert state["hops"] == {"test": 1, "fix": 1}
    assert state["next"] == {"step": None, "attempt": 1}
    assert path == [("build", 1, "done", "test"), ("test", 1, "flow.step_failed", "fix"),
                    ("fix", 1, "done", "test"), ("test", 2, "done", None)]
    meta = store.load_meta(flow_id)
    assert meta["flow_owned_shapes"] is True and meta["flow_state"] == "completed"
    # The checks ran once, on the final workspace (after the last visit, see `second`).
    assert len(meta["acceptance_receipts"]) == 1


@linux
async def test_max_hops_used_up_stops_finally_without_checks(repo, monkeypatch, branching_on):
    launcher = Owned({"build": _patch, "test": _failed, "fix": _patch})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == branching.MAX_HOPS_STOP
    # The stop names the only next step a checked flow has (review fix: never a resume).
    assert "final in a checked or dashboard flow" in str(outcome.flow.stopped)
    assert "garuda flow resume" not in str(outcome.flow.stopped)
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    assert launcher.ran() == [("build", 1), ("test", 1), ("fix", 1), ("test", 2), ("fix", 2),
                              ("test", 3)]
    assert _journal(store, flow_id) == _pairs(*launcher.ran())
    meta = store.load_meta(flow_id)
    assert not meta.get("acceptance_receipts")
    assert not meta.get("flow_resume_checkpoint")
    assert meta["flow_branch"]["hops"] == {"test": 2, "fix": 2}
    await _refused_resume(flow_id, launcher)


@linux
async def test_an_unproved_routing_attempt_quarantines_and_is_never_routed(
        repo, monkeypatch, branching_on):
    def unproved(launch, session):
        return StepResult(session, False, "", None, error="no closure")

    launcher = Owned({"build": _patch, ("test", 1): unproved, "test": _ok("notes", "ok"),
                      "fix": _patch})
    _install(monkeypatch, launcher)
    _write(_config())
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    assert store.load_meta(flow_id)["flow_state"] == "quarantined"
    assert launcher.ran() == [("build", 1), ("test", 1)]
    assert [(r["step"], r["attempt"]) for r in engine.receipts(store, flow_id)] == [("build", 1)]
    assert engine.unsettled_attempts(store, flow_id) == [("test", 1)]
    await _refused_resume(flow_id, launcher)


def _interrupting(started: asyncio.Event):
    """An attempt that runs until cancelled, then reports its tree closed."""
    from garuda.runtime.owned_role import StepInterrupted

    async def worker(launch, session):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise StepInterrupted(StepResult(session, False, "", _closure(
                launch, session, outcome="cancelled"), error="interrupted")) from None
        raise AssertionError("never reached")

    return worker


@linux
async def test_an_interrupted_visit_resumes_the_path_with_the_same_hops(
        repo, monkeypatch, branching_on):
    started = asyncio.Event()
    launcher = Owned({"build": _patch, ("test", 1): _failed, ("fix", 1): _interrupting(started),
                      "fix": _patch, "test": _ok("notes", "green")})
    _install(monkeypatch, launcher)
    _write(_config())
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    await asyncio.sleep(.1)
    task.cancel()
    outcome = await task  # settled, not cancelled
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_resume_checkpoint"]
    assert meta["flow_owned_shapes"] is True
    assert not meta.get("acceptance_receipts")
    assert meta["flow_branch"]["hops"] == {"test": 1}
    assert meta["flow_branch"]["next"] == {"step": "fix", "attempt": 2}

    # The resume uses the value the flow recorded, never the live setting.
    monkeypatch.setattr(gy, "owned_shapes_enabled", lambda _config: False)
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert resumed.state["verification"]["status"] == "passed"
    assert launcher.ran() == [("build", 1), ("test", 1), ("fix", 1), ("fix", 2), ("test", 2)]
    assert _journal(store, flow_id) == _pairs(*launcher.ran())
    assert _attempts(store, flow_id) == [
        ("build", 1, "done", None), ("fix", 1, "stopped", engine.INTERRUPTED_STOP),
        ("fix", 2, "done", None), ("test", 1, "stopped", "flow.step_failed"),
        ("test", 2, "done", None)]
    _covered(store, flow_id)
    state, path = _path(store, flow_id)
    assert state["hops"] == {"test": 1, "fix": 1}
    assert path == [("build", 1, "done", "test"), ("test", 1, "flow.step_failed", "fix"),
                    ("fix", 1, engine.INTERRUPTED_STOP, None), ("fix", 2, "done", "test"),
                    ("test", 2, "done", None)]
    assert len(store.load_meta(flow_id)["acceptance_receipts"]) == 1


@linux
async def test_a_reviewed_step_run_twice_binds_its_approval_to_the_second_candidate(
        repo, monkeypatch, branching_on):
    launcher = Owned({"build": _patch, ("qa", 1): _failed, "qa": _ok("notes", "green"),
                      "fixer": _ok(), "reviewer": _ok("review", APPROVE)})
    _install(monkeypatch, launcher)
    _write(_config(steps=REVIEWED))
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert outcome.state["verification"]["status"] == "passed"
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    assert launcher.ran() == [("build", 1), ("reviewer", 1), ("qa", 1), ("fixer", 1),
                              ("build", 2), ("reviewer", 2), ("qa", 2)]
    assert _journal(store, flow_id) == _pairs(*launcher.ran())
    _covered(store, flow_id)
    meta = store.load_meta(flow_id)
    approval = meta["review_approvals"]["build"]
    builds = {r["attempt"]: r for r in engine.receipts(store, flow_id) if r["step"] == "build"}
    assert approval["candidate"]["step"] == "build"
    assert approval["candidate"]["attempt"] == 2
    assert approval["candidate"]["session_id"] == builds[2]["session_id"]
    assert approval["candidate"]["session_id"] != builds[1]["session_id"]
    assert approval["packet_digest"] == approval["history"][-1]["packet_digest"]
    assert approval["history"][-1]["candidate"]["attempt"] == 2
    # Verification passed once.
    assert len(meta["acceptance_receipts"]) == 1


# --- the preview's role-invocation estimate ---------------------------------------------------


def test_the_preview_estimate_counts_every_hop_of_a_branching_flow():
    from garuda.scenarios.compile import _limits

    def flow(steps):
        return gy.parse(_config(steps=steps))["flows"][FLOW]

    linear = flow([BUILD, {"id": "test", "role": "tester", "inputs": ["patch"]}])
    assert _limits(linear) == {
        "max_role_invocations": 2, "review_pairs": 0, "cost": "unknown",
        "note": "Configured flow steps/review retries; excludes runtime fallbacks and consults."}
    # Three visits per pass, and at most 1 + 2 passes (test's max_hops is 2).
    branched = _limits(flow(LOOP), owned_shapes=True)
    assert branched["max_role_invocations"] == 3 * (1 + 2)
    assert "max_hops" in branched["note"]
    # A reviewed step's loop counts in every pass (build and its review round, qa,
    # fixer, the reviewer step); 1 + 1 passes (qa's max_hops is 1).
    assert _limits(flow(REVIEWED), owned_shapes=True)["max_role_invocations"] == (
        (3 + 1 + 1 + 1) * (1 + 1))
    # With the setting off the estimate (and so the plan digest) is exactly main's.
    assert _limits(flow(LOOP)) == {
        "max_role_invocations": 3, "review_pairs": 0, "cost": "unknown",
        "note": "Configured flow steps/review retries; excludes runtime fallbacks and consults."}
