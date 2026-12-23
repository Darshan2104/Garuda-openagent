"""Orchestrate steps in checked flows (#1242): ``garuda flow run --check``.

Every lead and agent session is an owned worker in its own copy, borrowing the flow's
lease through its own capability; its closure is proved before its reply or its copy is
read. The accepted work is applied once, the attempt's one evidence boundary comes after
it, and the receipt's closures and stored patches are part of the evidence.

Most tests run the real checked flow service (owned evidence, the real check) with a
fake owned launcher that publishes the closure a real worker would. The tests at the end
run real owned workers on the fake ACP agent and kill the flow's own process.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
import yaml

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, crash, delegate, engine, launches, orchestrate, orchestrate_owned
from garuda.flows.engine import FlowStopped, StepResult
from tests import test_orchestrate_loop as loop
from tests.test_flow_delegate_edit import _files
from tests.test_flow_owned_delegate_edit import _closure, _edit, _held, _interrupting
from tests.test_flow_sigterm_recover import _cli, _holdings_free, _wait_gone
from tests.test_orchestrate_loop import API, DOCS, STEP, _block, _config, _summary, _task, _tasks
from tests.test_roles import REPO

repo = loop.repo  # the fixtures
switched_on = loop.switched_on
linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")

WEB = _task("web", "coder", ["src/web"])
A2, B2, GUIDE = ("src/api/a.py", "a = 2\n"), ("src/web/b.py", "b = 2\n"), ("docs/guide.md", "new\n")
CHECK = "grep -q 'a = 2' src/api/a.py"


class Owned:
    """A fake owned launcher keyed by session label: a reply or ``(launch, session)`` callable."""

    def __init__(self, **table):
        self.table = {label.replace("_", "-"): answer for label, answer in table.items()}
        self.launches, self.running, self.most = [], 0, 0

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned and launch.delegate_session
        assert launch.approval_handler is None
        answer, session = self.table[launch.step_id.partition(":")[2]], str(uuid.uuid4())
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            if callable(answer):
                return await answer(launch, session)
            return StepResult(session, True, answer, _closure(launch, session))
        finally:
            self.running -= 1

    def labels(self, start=0):
        return [launch.step_id.partition(":")[2] for launch in self.launches[start:]]


def _script(**extra):
    return Owned(**{"lead_1": _tasks(API, DOCS), "r1_api": _edit(A2), "r1_docs": _edit(GUIDE),
                    "lead_2": _summary("both"), **extra})


def _install(monkeypatch, launcher, config=None):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config or _config())))


async def _run(repo, check=CHECK):
    from garuda.flows.service import FlowExecutionService

    return (await FlowExecutionService().run("solve", "Add the export feature", str(repo),
                                             checks=(check,))).flow


async def _resume(flow_id):
    from garuda.flows.service import FlowExecutionService

    return (await FlowExecutionService().resume(flow_id)).flow


def _receipts(flow_id):
    return engine.receipts(SessionStore(), flow_id)


def _rows(flow_id, attempt=1):
    return delegate.read_progress(delegate.progress_path(
        engine.flow_dir(SessionStore(), flow_id), STEP, attempt))


def _combines(flow_id, attempt=1):
    return [row["status"] for row in _rows(flow_id, attempt) if row["event"] == "combine"]


def _journal(flow_id):
    return [(e["event"], e["attempt"]) for e in engine.journal(SessionStore(), flow_id)]


async def _until(what, limit=30):
    end = time.monotonic() + limit
    while not what():
        assert time.monotonic() < end, "it never happened"
        await asyncio.sleep(.02)


async def _interrupted(repo, monkeypatch, launcher, started, ready=lambda rows: True):
    _install(monkeypatch, launcher)
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    await _until(lambda: ready(_rows(launcher.launches[0].flow_session)))
    task.cancel()
    return await task


def _task_done(label):
    return lambda rows: any(r["event"] == "task" and r["id"] == label for r in rows)


# --- a checked run ----------------------------------------------------------------------------


@linux
@pytest.mark.parametrize("check,verdict", [(CHECK, "passed"), ("false", "failed")])
async def test_a_checked_run_owns_every_session_and_the_check_decides(
        repo, monkeypatch, check, verdict):
    launcher = _script()
    _install(monkeypatch, launcher)
    flow = await _run(repo, check)
    assert flow.completed, flow.stopped
    store = SessionStore()
    assert store.load_meta(flow.flow_session)["state"]["verification"]["status"] == verdict
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 2\n" and files["docs/guide.md"] == "new\n"
    flow_dir = engine.flow_dir(store, flow.flow_session)
    for launch in launcher.launches:
        assert Path(launch.workspace).parent.parent == flow_dir / "copies"
        assert launch.capability.revoked
        assert launch.approve_kinds == (("fetch",) if launch.step_id.endswith("docs") else ())
    assert len({launch.workspace for launch in launcher.launches}) == 4
    assert len({id(launch.capability) for launch in launcher.launches}) == 4
    (receipt,) = _receipts(flow.flow_session)
    assert sorted(c["label"] for c in receipt["closures"]) == ["lead-1", "lead-2", "r1-api",
                                                               "r1-docs"]
    assert receipt["evidence_boundary"]["changed_count"] == 2  # taken after the apply
    assert {t["id"]: t["patch"]["file"] for t in receipt["rounds"][0]["tasks"]} == {
        label: f"orchestrate/{STEP}-1/round-1/{label}.patch" for label in ("r1-api", "r1-docs")}
    assert _journal(flow.flow_session) == [("intent", 1), ("receipt", 1)]
    assert not (flow_dir / "copies").exists()


@linux
async def test_a_reply_and_a_copy_are_read_only_after_the_closure_is_proved(repo, monkeypatch):
    order = []
    prove = orchestrate_owned.OwnedSessions._prove_closure
    parse, capture = orchestrate._Orchestration.parse_lead, orchestrate._Orchestration._capture

    async def proved(self, launch, outcome, **kw):
        await prove(self, launch, outcome, **kw)
        order.append(("closed", launch.step_id.partition(":")[2]))

    def parsed(self, reply, turn, **kw):
        order.append(("read", f"lead-{turn}"))
        return parse(self, reply, turn, **kw)

    def captured(self, label, base, task):
        order.append(("read", label))
        return capture(self, label, base, task)

    monkeypatch.setattr(orchestrate_owned.OwnedSessions, "_prove_closure", proved)
    monkeypatch.setattr(orchestrate._Orchestration, "parse_lead", parsed)
    monkeypatch.setattr(orchestrate._Orchestration, "_capture", captured)
    _install(monkeypatch, _script())
    assert (await _run(repo)).completed
    reads = [label for kind, label in order if kind == "read"]
    assert sorted(reads) == ["lead-1", "lead-2", "r1-api", "r1-docs"]
    for label in reads:
        assert order.index(("closed", label)) < order.index(("read", label))


@linux
@pytest.mark.parametrize("label", ["lead-1", "r1-docs"])
async def test_an_unproved_closure_quarantines_and_is_never_replayed(repo, monkeypatch, label):
    async def unproved(launch, session):
        return StepResult(session, True, _tasks(API, DOCS), None)

    launcher = _script(**{label: unproved})
    _install(monkeypatch, launcher)
    before = _files(repo)
    flow = await _run(repo)
    assert flow.stopped.code == "flow.cleanup_unproved"
    assert SessionStore().load_meta(flow.flow_session)["flow_state"] == "quarantined"
    assert "lead-2" not in launcher.labels() and _files(repo) == before
    assert _journal(flow.flow_session) == [("intent", 1)] and _combines(flow.flow_session) == []
    (held,) = _held(flow.flow_session)
    assert held.quarantined
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        await _resume(flow.flow_session)
    assert stopped.value.code == "flow.interrupted_unsettled" and len(launcher.launches) == ran


@linux
async def test_a_closure_naming_another_sessions_copy_is_not_proved(repo, monkeypatch):
    async def other(launch, session):
        info = Path(repo).stat()
        return StepResult(session, True, _block("notes", "n"), {
            **_closure(launch, session),
            "session_workspace_identity": [info.st_dev, info.st_ino]})

    _install(monkeypatch, _script(r1_api=other))
    flow = await _run(repo)
    assert flow.stopped.code == "flow.cleanup_unproved" and _receipts(flow.flow_session) == []


# --- stops and resumes --------------------------------------------------------------------------


@linux
async def test_an_interrupt_mid_round_settles_and_the_resume_reuses_the_done_task(
        repo, monkeypatch):
    started = asyncio.Event()
    launcher = _script(r1_docs=_interrupting(started))
    before = _files(repo)
    flow = await _interrupted(repo, monkeypatch, launcher, started, _task_done("r1-api"))
    assert flow.stopped.code == engine.INTERRUPTED_STOP and _files(repo) == before
    (first,) = _receipts(flow.flow_session)
    assert first["combine"] == {"status": "not_applied", "reason": engine.INTERRUPTED_STOP}
    assert [c["label"] for c in first["closures"] if c.get("interrupted")] == ["r1-docs"]
    assert {t["id"]: t["status"] for t in first["rounds"][0]["tasks"]} == {
        "r1-api": "done", "r1-docs": "unfinished"}
    launcher.table["r1-docs"] = _edit(GUIDE)
    ran = len(launcher.launches)
    flow = await _resume(flow.flow_session)
    assert flow.completed, flow.stopped
    assert launcher.labels(ran) == ["r1-docs", "lead-2"]
    second = _receipts(flow.flow_session)[1]
    assert {m["role"] for m in second["members"] if m.get("reused_from") == 1} == {"lead-1",
                                                                                   "r1-api"}
    assert sorted(c["label"] for c in second["closures"]) == ["lead-2", "r1-docs"]
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and _files(repo)["docs/guide.md"] == "new\n"


@linux
async def test_a_stalled_checked_run_resumes_its_last_round(repo, monkeypatch):
    async def fails(launch, session):
        return StepResult(session, False, "", _closure(launch, session), error="boom")

    launcher = _script(lead_1=_tasks(API), r1_api=fails, lead_2=_tasks(API), r2_api=fails,
                       lead_3=_summary())
    _install(monkeypatch, launcher)
    flow = await _run(repo)
    assert flow.stopped.code == orchestrate.STALLED_STOP
    launcher.table["r2-api"] = _edit(A2)
    ran = len(launcher.launches)
    flow = await _resume(flow.flow_session)
    assert flow.completed, flow.stopped
    assert launcher.labels(ran) == ["r2-api", "lead-3"]


@linux
async def test_an_interrupt_mid_lead_turn_settles_and_resumes(repo, monkeypatch):
    started = asyncio.Event()
    launcher = _script(lead_2=_interrupting(started))
    flow = await _interrupted(repo, monkeypatch, launcher, started)
    assert flow.stopped.code == engine.INTERRUPTED_STOP
    launcher.table["lead-2"] = _summary()
    ran = len(launcher.launches)
    flow = await _resume(flow.flow_session)
    assert flow.completed, flow.stopped
    assert launcher.labels(ran) == ["lead-2"]


@linux
async def test_an_interrupted_session_that_is_not_proved_closed_leaves_the_intent_open(
        repo, monkeypatch):
    started = asyncio.Event()

    async def hangs(launch, session):
        started.set()
        await asyncio.Event().wait()  # cancelled without a closure

    launcher = _script(r1_docs=hangs)
    _install(monkeypatch, launcher)
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    task.cancel()
    with pytest.raises((asyncio.CancelledError, FlowStopped)):
        flow = await task
        raise flow.stopped
    flow_id = launcher.launches[0].flow_session
    assert _receipts(flow_id) == [] and _journal(flow_id) == [("intent", 1)]
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped):
        await _resume(flow_id)
    assert len(launcher.launches) == ran


@linux
async def test_an_interrupt_while_the_work_is_proved_settles_with_nothing_applied(
        repo, monkeypatch):
    real, reached = orchestrate._Orchestration._final_combination, asyncio.Event()
    running = asyncio.get_running_loop()

    def slow(self):
        running.call_soon_threadsafe(reached.set)
        time.sleep(.3)
        return real(self)

    monkeypatch.setattr(orchestrate._Orchestration, "_final_combination", slow)
    before, launcher = _files(repo), _script()
    flow = await _interrupted(repo, monkeypatch, launcher, reached)
    assert flow.stopped.code == engine.INTERRUPTED_STOP and _files(repo) == before
    assert _combines(flow.flow_session) == []
    ran = len(launcher.launches)
    flow = await _resume(flow.flow_session)  # every turn and task is reused
    assert flow.completed, flow.stopped
    assert launcher.labels(ran) == [] and _files(repo)["src/api/a.py"] == "a = 2\n"


@linux
async def test_an_interrupt_during_the_apply_is_never_replayed(repo, monkeypatch):
    real, reached = combine.apply_combination, asyncio.Event()
    running = asyncio.get_running_loop()

    def slow(destination, *args, **kw):
        if Path(destination).resolve() == Path(repo).resolve():
            running.call_soon_threadsafe(reached.set)
            time.sleep(.3)
        return real(destination, *args, **kw)

    monkeypatch.setattr(combine, "apply_combination", slow)
    launcher = _script()
    _install(monkeypatch, launcher)
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(reached.wait(), 30)
    task.cancel()
    with pytest.raises((asyncio.CancelledError, FlowStopped)):
        flow = await task
        raise flow.stopped
    flow_id = launcher.launches[0].flow_session
    assert _files(repo)["src/api/a.py"] == "a = 2\n"  # applied once
    assert _receipts(flow_id) == [] and _combines(flow_id) == ["applying"]
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped):
        await _resume(flow_id)
    assert len(launcher.launches) == ran and _combines(flow_id) == ["applying"]


@linux
async def test_a_session_without_a_proved_closure_in_the_receipt_is_not_reused(
        repo, monkeypatch):
    started = asyncio.Event()
    launcher = _script(r1_docs=_interrupting(started))
    flow = await _interrupted(repo, monkeypatch, launcher, started, _task_done("r1-api"))
    (receipt,) = _receipts(flow.flow_session)
    proved = orchestrate_owned.proved_sessions([receipt], STEP, 2)
    assert sorted(proved.values()) == ["lead-1", "r1-api"]  # the interrupted one is not

    class Work(orchestrate_owned.OwnedSessions):
        step_id, attempt, reuse_from = STEP, 2, 1

    work = Work()
    work.runner = type("R", (), {"store": SessionStore(), "flow_session": flow.flow_session})
    work.history = orchestrate._turns(_rows(flow.flow_session))
    work.gate_history()
    assert list(work.history) == [1] and list(work.history[1]["tasks"]) == ["r1-api"]
    path = engine.flow_dir(SessionStore(), flow.flow_session) / "receipts" / f"{STEP}-1.json"
    receipt["closures"] = [c for c in receipt["closures"] if c["label"] != "lead-1"]
    path.chmod(0o600)
    path.write_text(json.dumps(receipt))
    work.history = orchestrate._turns(_rows(flow.flow_session))
    work.gate_history()
    assert work.history == {} and work.reuse_from is None


# --- the evidence ---------------------------------------------------------------------------------


@linux
@pytest.mark.parametrize("what", ["patch", "missing-patch", "receipt"])
async def test_tampered_evidence_fails_the_verification(repo, monkeypatch, what):
    """Changed after the attempt settled, before the flow's check: no verdict is given."""
    real = engine.FlowRunner._record_step_receipt

    async def tampered(self, receipt):
        await real(self, receipt)
        patch = self.dir / receipt["rounds"][0]["tasks"][0]["patch"]["file"]
        if what == "patch":
            patch.write_bytes(patch.read_bytes().replace(b"a = 2", b"a = 3"))
        elif what == "missing-patch":
            patch.unlink()
        else:
            path = self.dir / "receipts" / f"{STEP}-1.json"
            stored = json.loads(path.read_text())
            stored["rounds"][0]["tasks"][0]["agent"] = "tester"
            path.chmod(0o600)  # receipts are written read-only
            path.write_text(json.dumps(stored))

    monkeypatch.setattr(engine.FlowRunner, "_record_step_receipt", tampered)
    launcher = _script()
    _install(monkeypatch, launcher)
    try:
        stop = (await _run(repo)).stopped
    except FlowStopped as exc:
        stop = exc
    assert stop is not None and stop.code == "flow.evidence_incomplete", stop
    meta = SessionStore().load_meta(launcher.launches[0].flow_session)
    assert meta["flow_state"] != "completed" and "acceptance_receipts" not in meta


@linux
async def test_a_patch_tampered_with_between_attempts_refuses_the_resume(repo, monkeypatch):
    started = asyncio.Event()
    launcher = _script(r1_docs=_interrupting(started))
    flow = await _interrupted(repo, monkeypatch, launcher, started, _task_done("r1-api"))
    patch = next((engine.flow_dir(SessionStore(), flow.flow_session) / "orchestrate").glob(
        "*/round-1/r1-api.patch"))
    patch.write_bytes(patch.read_bytes().replace(b"a = 2", b"a = 3"))
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        resumed = await _resume(flow.flow_session)
        raise resumed.stopped
    assert stopped.value.code in {"flow.evidence_incomplete",
                                  "flow.verification_reconciliation_required"}
    assert len(launcher.launches) == ran


@linux
async def test_every_part_of_the_receipt_is_bound(repo, monkeypatch):
    checked = {}
    real = orchestrate_owned.check_receipt

    def check(runner, receipt, step, attempt, **kw):
        real(runner, receipt, step, attempt, **kw)
        if checked:
            return

        def refused(change):
            bad = json.loads(json.dumps(receipt))
            change(bad)
            try:
                real(runner, bad, step, attempt, **kw)
            except FlowStopped as stop:
                return stop.code
            return None

        tasks = lambda r: r["rounds"][0]["tasks"]  # noqa: E731
        checked.update({
            "closure dropped": refused(lambda r: r["closures"].pop()),
            "closure of another label": refused(
                lambda r: r["closures"][0].update(label="r1-api")),
            "unproved process": refused(
                lambda r: r["closures"][0]["closure"]["process"].update(cleanup={})),
            "settings": refused(lambda r: r["orchestrate"].update(max_rounds=9)),
            "kind": refused(lambda r: r.update(kind="delegate")),
            "member role": refused(lambda r: r["members"][0].update(role_name="coder")),
            "member twice": refused(lambda r: r["members"].append(r["members"][0])),
            "member dropped": refused(lambda r: r["members"].pop(1)),
            "task agent": refused(lambda r: tasks(r)[0].update(agent="nobody")),
            "task session": refused(lambda r: tasks(r)[0].update(session_id="other")),
            "reused from nowhere": refused(lambda r: r["members"][0].update(reused_from=1)),
            "not applied": refused(lambda r: r["combine"].update(status="refused")),
        })

    monkeypatch.setattr(orchestrate_owned, "check_receipt", check)
    _install(monkeypatch, _script())
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    # The closure check's own code for a closure that proves nothing (as a delegate step's).
    assert checked.pop("closure of another label") == "flow.cleanup_unproved"
    assert checked.pop("unproved process") == "flow.cleanup_unproved"
    assert set(checked.values()) == {"flow.evidence_incomplete"}, checked


# --- the switch, the refusals and capacity ----------------------------------------------------------


@linux
async def test_the_switch_is_read_again_before_the_step_and_at_resume(repo, monkeypatch):
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    config = _config()
    config["flows"]["solve"]["steps"].insert(0, {"id": "plan", "role": "boss",
                                                 "outputs": ["plan"]})
    launcher = _script()

    async def launch(item):
        if item.step_id != "plan":
            return await launcher(item)
        settings.write_text("flows:\n  orchestrate: false\n")
        session = str(uuid.uuid4())
        closure = _closure(item, session)
        del closure["session_workspace_identity"]
        return StepResult(session, True, _block("plan", "p"), closure)

    _install(monkeypatch, launch, config)
    flow = await _run(repo)
    assert flow.stopped.code == orchestrate.DISABLED_STOP and launcher.launches == []
    assert [r["step"] for r in _receipts(flow.flow_session)] == ["plan"]
    with pytest.raises((FlowStopped, gy.GarudaConfigError)):
        await _resume(flow.flow_session)
    assert launcher.launches == []


@linux
async def test_confined_copies_refuse_a_checked_run_before_anything(repo, monkeypatch):
    launcher = _script()
    _install(monkeypatch, launcher, {**_config(), "approvals": {"confined_copies": True}})
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP
    assert "approvals.confined_copies" in str(stopped.value)
    assert launcher.launches == [] and SessionStore().list_sessions() == []


@linux
async def test_more_agents_than_harness_capacity_take_turns_and_finish(repo, monkeypatch):
    """One slot for the lead's and every agent's runtime: no session holds it while it waits."""
    from garuda.runtime.capacity import CapacityUnavailable

    monkeypatch.setattr(delegate, "CAPACITY_POLL_SEC", .01)
    busy = {"now": False, "refused": 0}

    def one_slot(answer):
        async def session(launch, session_id):
            if busy["now"]:
                busy["refused"] += 1
                raise CapacityUnavailable("claude is at capacity (test)")
            busy["now"] = True
            try:
                await asyncio.sleep(.05)
                # The round's first session keeps the slot until another one was refused,
                # however late a loaded machine starts it.
                end = time.monotonic() + 30
                while (":r1-" in launch.step_id and not busy["refused"]
                       and time.monotonic() < end):
                    await asyncio.sleep(.01)
                if callable(answer):
                    return await answer(launch, session_id)
                return StepResult(session_id, True, answer, _closure(launch, session_id))
            finally:
                busy["now"] = False
        return session

    launcher = Owned(lead_1=one_slot(_tasks(API, DOCS, WEB)), r1_api=one_slot(_edit(A2)),
                     r1_docs=one_slot(_edit(GUIDE)), r1_web=one_slot(_edit(B2)),
                     lead_2=one_slot(_summary()))
    _install(monkeypatch, launcher)
    flow = await asyncio.wait_for(_run(repo), 60)
    assert flow.completed, flow.stopped
    assert busy["refused"] and _files(repo)["src/web/b.py"] == "b = 2\n"
    (receipt,) = _receipts(flow.flow_session)
    assert [t["status"] for t in receipt["rounds"][0]["tasks"]] == ["done"] * 3
    last = {}
    for row in _rows(flow.flow_session):
        if row["event"] in ("launch", "unlaunched"):
            last[row["label"]] = row["event"]
    assert set(last.values()) == {"launch"} and len(last) == 5


@linux
async def test_a_session_refused_before_it_started_needs_no_closure(repo, monkeypatch):
    from garuda.runtime.roles import RoleRefused

    async def refused(launch, session):
        exc = RoleRefused("role.runtime_unavailable", "not installed (test)")
        exc.harness_closed = True
        raise exc

    _install(monkeypatch, _script(r1_docs=refused))
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    (receipt,) = _receipts(flow.flow_session)
    failed = receipt["rounds"][0]["tasks"][1]
    assert failed["status"] == "failed" and failed["session_id"] is None
    assert "r1-docs" not in {c["label"] for c in receipt["closures"]}


# --- what a killed flow proves (records only) ----------------------------------------------------


def _attempt_dir(tmp_path, *rows):
    (tmp_path / "progress").mkdir()
    start = {"event": "start", "attempt": 1, "orchestrate": {"lead": "boss"}}
    (tmp_path / "progress" / f"{STEP}-1.delegate.jsonl").write_text(
        "".join(json.dumps({"attempt": 1, **row}) + "\n" for row in (start, *rows)))
    return tmp_path


@pytest.mark.parametrize("rows,why", [
    ([], "no launched session"),
    ([{"event": "launch", "label": "lead-1"}, {"event": "unlaunched", "label": "lead-1"}],
     "no launched session"),
    ([{"event": "launch", "label": "lead-1"}, {"event": "launch", "label": "r1-api"}],
     "session r1-api"),
    ([{"event": "launch", "label": "lead-1"}, {"event": "combine", "status": "applying"}],
     "started writing"),
    ([{"event": "launch", "label": "lead-1"}, {"event": "combine", "status": "applied"}],
     "started writing"),
    ([{"event": "launch", "label": "lead-1"}, {"event": "withdrawn"}], "workspace changed"),
])
def test_a_killed_attempt_that_proves_too_little_is_never_continued(tmp_path, rows, why):
    flow = _attempt_dir(tmp_path, *rows)
    assert launches.write(flow, f"{STEP}:lead-1", 1, {"session_id": "s1"})
    records, reason = orchestrate_owned.crash_sessions(flow, STEP, 1)
    assert records is None and why in reason


def test_a_killed_attempt_names_every_launched_session_and_no_other_step_kind(tmp_path):
    flow = _attempt_dir(tmp_path, {"event": "launch", "label": "lead-1"},
                        {"event": "launch", "label": "r1-api"},
                        {"event": "unlaunched", "label": "r1-api"})
    launches.write(flow, f"{STEP}:lead-1", 1, {"session_id": "s1"})
    records, reason = orchestrate_owned.crash_sessions(flow, STEP, 1)
    assert reason is None and [r["label"] for r in records] == ["lead-1"]
    (flow / "progress" / "research-1.delegate.jsonl").write_text(
        json.dumps({"event": "start", "attempt": 1}) + "\n")
    assert orchestrate_owned.crash_sessions(flow, "research", 1) == (None, None)


# --- real owned workers, and the flow's own process killed ---------------------------------------


#: A fake ACP agent that plays the lead and the agents of :func:`_real_config`'s flow. While
#: ``hold-<part>`` exists its session for that part says so (``held-<part>``) and never answers.
AGENT = '''
import os, sys, time
from pathlib import Path
sys.path.insert(0, {repo!r})
from garuda.acp import fake_agent as fake
root = Path({root!r})
REPLIES = {replies!r}

def handle(profile, call_id, params, **_kw):
    text = fake._prompt_text(params.get("prompt"))
    if "lead of orchestrate step" in text:
        part = "lead-1" if "this is lead turn 1 " in text else "lead-2"
    else:
        part = "api" if "do api" in text else "docs"
    with open(root / "sessions.log", "a") as log:
        log.write(part + "\\n")
    if (root / ("hold-" + part)).exists():
        (root / ("held-" + part)).touch()
        time.sleep(120)
    if part == "api":
        Path("src/api/a.py").write_text("a = 2\\n")
    elif part == "docs":
        Path("docs/guide.md").write_text("new\\n")
    session = params.get("sessionId", "")
    fake._update(session, {{"sessionUpdate": "agent_message_chunk",
                           "content": fake._text(REPLIES[part])}})
    fake._result(call_id, {{"stopReason": "end_turn"}})

fake._handle_prompt = handle
raise SystemExit(fake.main(["--profile", "success"]))
'''

#: ``garuda flow run``, whose final apply says so and waits while ``hold-apply`` exists.
OWNER = '''
import sys, time
from pathlib import Path
root, workspace = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
from garuda.flows import combine
real = combine.apply_combination
def apply(destination, *args, **kw):
    if Path(destination).resolve() == workspace and (root / "hold-apply").exists():
        (root / "held-apply").touch()
        time.sleep(120)
    return real(destination, *args, **kw)
combine.apply_combination = apply
sys.argv = ["garuda", *sys.argv[3:]]
from garuda.interfaces.main import main
main()
'''


def install_real_agent(root: Path, *, name="solve", step=STEP, permissions="auto"):
    """The fake runtime, its script and the flow's configuration, under ``root``."""
    root.mkdir()
    script = root / "agent.py"
    script.write_text(AGENT.format(repo=str(REPO), root=str(root), replies={
        "lead-1": _tasks(API, DOCS), "lead-2": _summary("both"),
        "api": _block("notes", "api"), "docs": _block("notes", "docs")}))
    from garuda.acp.fake_agent import MODE_AUTHORITY

    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({
        "runtimes": [{"runtime_id": "fakeorch", "kind": "acp", "modes": MODE_AUTHORITY,
                      "command": [sys.executable, str(script)], "version": "1"}],
        "capacity": {"fakeorch": 2}, "flows": {"orchestrate": True}}))
    roles = {role: {"harness": "fakeorch", "permissions": permissions}
             for role in ("boss", "coder", "tester")}
    config = _config(roles=roles, agents={"coder": "Writes code.", "tester": "Writes docs."})
    (step_config,) = config["flows"].pop("solve")["steps"]
    config["flows"][name] = {"steps": [{**step_config, "id": step}]}
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))
    return root


def wait_file(path: Path, proc, limit=90):
    end = time.monotonic() + limit
    while not path.exists():
        assert proc.poll() is None, "the flow's process ended first"
        assert time.monotonic() < end, f"{path.name} never appeared"
        time.sleep(.05)


def wait_sessions_gone(flow_dir):
    """Every recorded worker and supervisor of a killed flow has closed."""
    for path in (flow_dir / "launches").glob("*.json"):
        record = json.loads(path.read_text())
        for who in (record.get("command"), record.get("supervisor")):
            if who:
                _wait_gone(who["pid"])


@pytest.fixture
def owner(tmp_path, repo):
    """``start()`` runs the checked flow in its own process, on real owned workers."""
    root = install_real_agent(tmp_path / "agent")
    procs = []

    def start():
        proc = subprocess.Popen(
            [sys.executable, "-c", OWNER, str(root), str(repo), "flow", "run", "solve", "-t",
             "Add the export feature", "--workspace", str(repo), "--check", CHECK],
            cwd=str(repo), env=dict(os.environ, PYTHONPATH=str(REPO)), start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(proc)
        return proc

    yield start, root
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=30)


def _flow_id():
    return next(m["session_id"] for m in SessionStore().list_sessions(limit=None)
                if m.get("kind") == "flow")


def _ran(root):
    return sorted((root / "sessions.log").read_text().split())


@linux
def test_an_owner_killed_mid_round_continues_reusing_only_proved_work(repo, owner):
    start, root = owner
    (root / "hold-docs").touch()
    proc = start()
    wait_file(root / "held-docs", proc)
    flow_id = _flow_id()
    end = time.monotonic() + 60
    while not _task_done("r1-api")(_rows(flow_id)):
        assert time.monotonic() < end
        time.sleep(.05)
    proc.kill()
    proc.wait(timeout=30)
    flow_dir = engine.flow_dir(SessionStore(), flow_id)
    wait_sessions_gone(flow_dir)
    assert _journal(flow_id) == [("intent", 1)]
    (root / "hold-docs").unlink()
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc == 0, out
    first, second = _receipts(flow_id)
    assert first["stop"]["code"] == engine.INTERRUPTED_STOP and first["kind"] == "orchestrate"
    assert first["crash"]["orchestrate"] is True
    assert sorted(s["label"] for s in first["crash"]["sessions"]) == ["lead-1", "r1-api",
                                                                      "r1-docs"]
    assert sorted(c["label"] for c in first["closures"]) == ["lead-1", "r1-api"]
    assert first["evidence_boundary"]["changed_count"] == 0
    assert second["status"] == "done" and second["reused"]["tasks"] == 1
    # The lead's first turn and the finished task never ran again.
    assert _ran(root) == ["api", "docs", "docs", "lead-1", "lead-2"]
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 2\n" and files["docs/guide.md"] == "new\n"
    assert SessionStore().load_meta(flow_id)["state"]["verification"]["status"] == "passed"
    assert _journal(flow_id) == [("intent", 1), ("receipt", 1), ("intent", 2), ("receipt", 2)]
    assert not (flow_dir / "copies").exists() or not any((flow_dir / "copies").iterdir())
    _holdings_free(repo, "fakeorch")


@linux
def test_an_owner_killed_mid_apply_is_never_replayed(repo, owner):
    start, root = owner
    # One real capacity slot for the lead and both agents: they take turns and finish.
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text().replace("fakeorch: 2", "fakeorch: 1"))
    assert "fakeorch: 1" in settings.read_text()
    (root / "hold-apply").touch()
    proc = start()
    wait_file(root / "held-apply", proc)
    flow_id, before = _flow_id(), _files(repo)
    proc.kill()
    proc.wait(timeout=30)
    wait_sessions_gone(engine.flow_dir(SessionStore(), flow_id))
    (root / "hold-apply").unlink()
    for _ in range(2):
        rc, out = _cli(repo, "flow", "resume", flow_id)
        assert rc != 0 and crash.UNSETTLED in out and "started writing" in out, out
    assert _receipts(flow_id) == [] and _combines(flow_id) == ["applying"]
    assert _files(repo) == before and _ran(root) == ["api", "docs", "lead-1", "lead-2"]


@linux
def test_an_owner_killed_mid_round_with_a_changed_workspace_is_never_replayed(repo, owner):
    start, root = owner
    (root / "hold-docs").touch()
    proc = start()
    wait_file(root / "held-docs", proc)
    flow_id = _flow_id()
    proc.kill()
    proc.wait(timeout=30)
    wait_sessions_gone(engine.flow_dir(SessionStore(), flow_id))
    (repo / "README.md").write_text("someone changed this\n")
    (root / "hold-docs").unlink()
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc != 0 and "flow.no_edits_changed" in out, out
    assert _receipts(flow_id) == [] and _ran(root).count("lead-1") == 1
