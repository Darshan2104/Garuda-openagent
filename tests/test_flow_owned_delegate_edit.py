"""Editing delegate steps in checked flows (#1172, part 2: ``mode: edit`` from the CLI).

With ``approvals.owned_delegate: true`` (and ``approvals.parallel_edits: true``) a
checked ``garuda flow run --check`` runs a ``split-build-review``-shaped flow: every
lead, worker and repair session is an owned worker in its own copy, borrowing the
flow's lease through its own capability; each closure is proved before its reply
is read. The combined patch is proved and applied once; the attempt's one evidence
boundary is taken after the combine, so the flow's check runs on the combined
result. The reviewer is an ordinary owned step and its approval stays bound to the
exact candidate.

The engine runs the real checked flow service (owned evidence, the real check under
the Linux supervisor) with a fake owned launcher that writes in each session's copy
and publishes the closure a real worker would.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, crash, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from tests.test_flow_delegate_edit import _files, _task, _tasks
from tests.test_flow_delegate_edit import repo as _repo_fixture

repo = _repo_fixture
linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")

STEP = "build"
FLOW = "split"
OLD_MESSAGE = (f"{engine.DELEGATE_OWNED_STOP}: {engine.DELEGATE_OWNED_REASON}; run "
               f"`garuda flow run {FLOW}` from a terminal without --check. "
               "A checked or dashboard flow runs it with approvals.owned_delegate: true in your "
               "user garuda.yaml")
TASKS = _tasks(_task("api", ["src/api"]), _task("web", ["src/web"]))
SUMMARY = '<garuda-artifact type="summary">\napi and web changed\n</garuda-artifact>'
APPROVE = "verdict: approve\nfindings:\n- [minor] could be shorter"
CHANGES = "verdict: changes\nfindings:\n- [major] api must also handle the empty export"


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _config(*, flag=True, parallel=True, max_rounds=0):
    roles = {"lead": {"harness": "claude", "permissions": "smart"},
             "coder": {"harness": "codex", "permissions": "auto"},
             "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}
    build = {"id": STEP, "delegate": {"mode": "edit", "lead": "lead", "worker": "coder",
                                      "max_workers": 2},
             "review": {"by": "reviewer", "max_rounds": max_rounds}}
    steps = [build, {"id": "review", "role": "reviewer", "write_policy": "no-edits",
                     "inputs": ["patch"], "outputs": ["review"]}]
    approvals = {"parallel_edits": parallel}
    if flag is not None:
        approvals["owned_delegate"] = flag
    return {"version": 1, "roles": roles, "approvals": approvals,
            "flows": {FLOW: {"steps": steps}}}


def _write_config(config):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))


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


def _edit(*changes):
    """A worker that writes files in its own copy, then replies with notes."""
    async def work(launch, session):
        for rel, text in changes:
            path = Path(launch.workspace) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return StepResult(session, True, _block("notes", f"notes of {launch.step_id}"),
                          _closure(launch, session))
    return work


class Owned:
    """A fake owned launcher keyed by launch id (``build:lead-1``, ``review``): a reply,
    a callable ``(launch, session) -> StepResult``, or a list of either, used in turn."""

    def __init__(self, table):
        self.table = table
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        assert launch.require_owned
        assert launch.delegate_session == (launch.step_id != "review")
        session = str(uuid.uuid4())
        answer = self.table[launch.step_id]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            return await answer(launch, session)
        return StepResult(session, True, answer, _closure(launch, session))

    def ids(self):
        return [launch.step_id for launch in self.launches]


def _table(**extra):
    return {f"{STEP}:lead-1": TASKS, f"{STEP}:lead-2": SUMMARY,
            f"{STEP}:r1-api": _edit(("src/api/a.py", "a = 2\n"), ("src/api/new.py", "n = 1\n")),
            f"{STEP}:r1-web": _edit(("src/web/b.py", "b = 2\n")),
            "review": _block("review", APPROVE), **extra}


def _install(monkeypatch, launcher):
    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)


async def _run(repo, check="test -f src/api/new.py"):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().run(FLOW, "Add the export feature", str(repo),
                                            checks=(check,))


async def _resume(flow_id):
    from garuda.flows.service import FlowExecutionService

    return await FlowExecutionService().resume(flow_id)


def _journal(flow_id):
    return [(e["event"], e["step"], e["attempt"])
            for e in engine.journal(SessionStore(), flow_id)]


def _flow_id():
    (flow_id,) = [m["session_id"] for m in SessionStore().list_sessions(limit=None)
                  if m.get("kind") == "flow"]
    return flow_id


def _held(flow_id):
    from garuda.workspace.lease import LeaseStore

    return LeaseStore().live_holders_for_session(flow_id)


# --- refusals that stay exactly as they were ------------------------------------------------


@linux
@pytest.mark.parametrize("flag", [None, False])
async def test_with_the_setting_off_a_checked_editing_flow_refuses_exactly_as_before(
        repo, monkeypatch, flag):
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write_config(_config(flag=flag))
    before = _files(repo)
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == engine.DELEGATE_OWNED_STOP
    assert str(stopped.value) == OLD_MESSAGE and stopped.value.step == STEP
    assert launcher.launches == [] and SessionStore().list_sessions() == []
    assert _files(repo) == before


@linux
async def test_with_parallel_edits_off_the_editing_flow_still_refuses_as_before(
        repo, monkeypatch):
    from garuda.flows.delegate_edit import DISABLED_MESSAGE, DISABLED_STOP

    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write_config(_config(parallel=False))
    with pytest.raises(gy.GarudaConfigError) as refused:
        await _run(repo)
    assert refused.value.code == "config.parallel_edits_disabled"
    assert launcher.launches == [] and SessionStore().list_sessions() == []
    # The engine's own gate (a configuration resolved elsewhere) is unchanged too.
    resolved = gy.resolve(gy.parse(_config()), None)
    resolved.config["approvals"]["parallel_edits"] = False
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == DISABLED_STOP and str(stopped.value).endswith(DISABLED_MESSAGE)
    assert launcher.launches == []


async def test_a_dashboard_start_of_an_editing_flow_refuses_exactly_as_before(repo):
    resolved = gy.resolve(gy.parse(_config()), None)
    launcher = Owned({})
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher)
    runner.require_owned = True
    runner.operation_binding = {"workspace_identity": [0, 0]}
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert str(stopped.value) == OLD_MESSAGE
    assert launcher.launches == []


# --- a checked split-build-review -----------------------------------------------------------


@linux
@pytest.mark.parametrize("check,verdict", [("test -f src/api/new.py", "passed"),
                                           ("test ! -f src/api/new.py", "failed")])
async def test_a_checked_editing_flow_combines_owned_work_and_the_check_decides(
        repo, monkeypatch, check, verdict):
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo, check)
    assert outcome.flow.completed, outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    # The check ran on the combined result and decided.
    assert meta["state"]["verification"]["status"] == verdict
    files = _files(repo)
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    # Every delegate session was an owned worker in its own copy, with its own
    # capability, revoked once it returned.
    copies = engine.flow_dir(store, flow_id) / "copies"
    sessions = [launch for launch in launcher.launches if launch.step_id != "review"]
    assert sorted(launch.step_id for launch in sessions) == [
        f"{STEP}:lead-1", f"{STEP}:lead-2", f"{STEP}:r1-api", f"{STEP}:r1-web"]
    for launch in sessions:
        assert Path(launch.workspace).parent.parent == copies
        assert launch.capability.session_id == f"{flow_id}:{launch.step_id}:1"
        assert launch.capability.revoked
        assert launch.approval_handler is None and launch.harness_mode is None
    assert len({id(launch.capability) for launch in sessions}) == 4
    assert len({launch.workspace for launch in sessions}) == 4
    # Two journal entries per attempt: the step and its reviewer.
    assert _journal(flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1),
                                 ("intent", "review", 1), ("receipt", "review", 1)]
    build, review = engine.receipts(store, flow_id)
    assert build["status"] == "done" and build["combine"]["status"] == "applied"
    assert sorted(c["label"] for c in build["closures"]) == [
        "lead-1", "lead-2", "r1-api", "r1-web"]
    for entry in build["closures"]:
        assert entry["closure"]["step_id"] == f"{STEP}:{entry['label']}"
    # One boundary, after the combine: it holds the combined change.
    assert build["evidence_boundary"]["changed_count"] == 3  # a.py, new.py, b.py
    manifest = json.loads((engine.flow_dir(store, flow_id) / "evidence" / "manifest.json")
                          .read_text())
    assert [(row["step"], row["attempt"]) for row in manifest["segments"]] == [
        (STEP, 1), ("review", 1)]
    assert "src/api/new.py" in manifest["changed"]
    # The approval is bound to the exact candidate the reviewer saw.
    approval = meta["review_approvals"][STEP]
    assert approval["packet_digest"] == meta["review"]["history"][0]["packet_digest"]
    assert approval["reviewer"]["session_id"] == review["session_id"]
    assert approval["independence"]["decision"] == "independent"
    # The copies and the base repository are gone; the progress file records one apply.
    assert not copies.exists() or not any(copies.iterdir())
    rows = [json.loads(line) for line in (engine.flow_dir(store, flow_id)
                                          / build["progress"]).read_text().splitlines()]
    assert [r["status"] for r in rows if r["event"] == "combine"] == ["applying", "applied"]


@linux
async def test_a_review_round_two_reruns_the_whole_step_as_owned_sessions(repo, monkeypatch):
    table = _table(**{
        f"{STEP}:r1-api": [_edit(("src/api/a.py", "a = 2\n")),
                           _edit(("src/api/a.py", "a = 3\n"))],
        f"{STEP}:lead-1": [TASKS, _tasks(_task("api", ["src/api"]))],
        "review": [_block("review", CHANGES), _block("review", APPROVE)]})
    launcher = Owned(table)
    _install(monkeypatch, launcher)
    _write_config(_config(max_rounds=1))
    outcome = await _run(repo, "grep -q 'a = 3' src/api/a.py")
    assert outcome.flow.completed, outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["state"]["verification"]["status"] == "passed"
    assert _journal(flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1),
                                 ("intent", "review", 1), ("receipt", "review", 1),
                                 ("intent", STEP, 2), ("receipt", STEP, 2),
                                 ("intent", "review", 2), ("receipt", "review", 2)]
    second = [launch for launch in launcher.launches
              if launch.step_id.startswith(f"{STEP}:") and launch.attempt == 2]
    assert sorted(launch.step_id for launch in second) == [
        f"{STEP}:lead-1", f"{STEP}:lead-2", f"{STEP}:r1-api"]
    assert all(launch.require_owned and launch.capability.revoked for launch in second)
    build2 = [r for r in engine.receipts(store, flow_id) if r["step"] == STEP][1]
    assert build2["review_round"] == 2 and build2["combine"]["status"] == "applied"
    assert sorted(c["label"] for c in build2["closures"]) == ["lead-1", "lead-2", "r1-api"]
    assert build2["evidence_boundary"]["boundary_digest"]
    history = meta["review"]["history"]
    assert [h["approved"] for h in history] == [False, True]
    assert history[0]["packet_digest"] != history[1]["packet_digest"]
    assert meta["review_approvals"][STEP]["packet_digest"] == history[1]["packet_digest"]
    assert _files(repo)["src/api/a.py"] == "a = 3\n"


@linux
async def test_a_reviewer_sharing_the_workers_runtime_is_not_independent(repo, monkeypatch):
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    config = _config()
    config["roles"]["reviewer"] = {"harness": "codex", "permissions": "readonly"}
    _write_config(config)
    try:
        outcome = await _run(repo)
        stop = outcome.flow.stopped
    except FlowStopped as exc:
        stop = exc
    assert stop is not None and stop.code == "flow.review_not_independent", stop
    assert launcher.launches == []


@linux
async def test_a_workspace_changed_after_the_combine_is_a_stale_candidate(repo, monkeypatch):
    """A person edits the workspace after the combine, before the reviewer's packet is
    frozen: the combined candidate no longer exists, so no review runs or approves."""
    real_packet = FlowRunner._review_packet

    async def edited_first(self, *args, **kwargs):
        (repo / "README.md").write_text("a person edited this\n")
        return await real_packet(self, *args, **kwargs)

    monkeypatch.setattr(FlowRunner, "_review_packet", edited_first)
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    try:
        outcome = await _run(repo)
        stop, flow_id = outcome.flow.stopped, outcome.flow.flow_session
    except FlowStopped as exc:
        stop, flow_id = exc, _flow_id()
    assert stop is not None and stop.code == "flow.review_stale_candidate", stop
    assert "review" not in launcher.ids()
    meta = SessionStore().load_meta(flow_id)
    assert STEP not in (meta.get("review_approvals") or {})
    assert meta["flow_state"] != "completed" and "acceptance_receipts" not in meta


# --- quarantine, interrupts and crashes -----------------------------------------------------


@linux
async def test_an_unproved_worker_closure_quarantines_and_applies_nothing(repo, monkeypatch):
    async def no_closure(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 9\n")
        return StepResult(session, True, _block("notes", "web"), None)  # cleanup unproved

    launcher = Owned(_table(**{f"{STEP}:r1-web": no_closure}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved"
    flow_id = outcome.flow.flow_session
    meta = SessionStore().load_meta(flow_id)
    assert meta["flow_state"] == "quarantined" and "acceptance_receipts" not in meta
    assert f"{STEP}:lead-2" not in launcher.ids() and "review" not in launcher.ids()
    assert _files(repo) == before  # nothing combined
    assert _journal(flow_id) == [("intent", STEP, 1)]
    (held,) = _held(flow_id)
    assert held.quarantined
    assert all(launch.capability.revoked for launch in launcher.launches)
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        await _resume(flow_id)
    assert stopped.value.code == "flow.interrupted_unsettled"  # never replayed
    assert len(launcher.launches) == ran


def _captured(launcher, label):
    """Whether worker ``label`` has its settled, captured record in the progress file."""
    if not launcher.launches:
        return False
    path = (engine.flow_dir(SessionStore(), launcher.launches[0].flow_session) / "progress"
            / f"{STEP}-1.delegate.jsonl")
    try:
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return False
    return any(row.get("event") == "worker" and row.get("label") == label
               and row.get("status") == "done" for row in rows)


def _interrupting(started: asyncio.Event):
    """A worker that runs until cancelled, then reports its tree closed."""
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
async def test_an_interrupt_mid_worker_settles_and_resume_combines_once(repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned(_table(**{f"{STEP}:r1-web": _interrupting(started)}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(3000):  # until the other worker has settled and been captured (30 s)
        if _captured(launcher, "r1-api"):
            break
        await asyncio.sleep(.01)
    await asyncio.sleep(.1)
    task.cancel()
    outcome = await task  # settled, not cancelled
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    flow_id = outcome.flow.flow_session
    store = SessionStore()
    assert store.load_meta(flow_id)["flow_state"] == "stopped"
    assert _files(repo) == before  # nothing combined
    (first,) = engine.receipts(store, flow_id)
    assert first["status"] == "stopped" and first["evidence_boundary"]["boundary_digest"]
    assert first["combine"] == {"status": "not_applied", "reason": engine.INTERRUPTED_STOP}
    interrupted = [c for c in first["closures"] if c.get("interrupted")]
    assert [c["label"] for c in interrupted] == ["r1-web"]

    launcher.table[f"{STEP}:r1-web"] = _edit(("src/web/b.py", "b = 2\n"))
    ran = len(launcher.launches)
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert resumed.state["verification"]["status"] == "passed"
    # Only the interrupted worker, the next lead turn and the reviewer ran again;
    # the done worker's stored patch proved again and was reused.
    assert launcher.ids()[ran:] == [f"{STEP}:r1-web", f"{STEP}:lead-2", "review"]
    files = _files(repo)
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    second = [r for r in engine.receipts(store, flow_id) if r["step"] == STEP][1]
    assert {m["role"] for m in second["members"] if m.get("reused_from") == 1} == {
        "lead-1", "r1-api"}
    assert sorted(c["label"] for c in second["closures"]) == ["lead-2", "r1-web"]
    assert _journal(flow_id)[:4] == [("intent", STEP, 1), ("receipt", STEP, 1),
                                     ("intent", STEP, 2), ("receipt", STEP, 2)]


@linux
async def test_an_interrupt_during_the_combine_is_never_replayed(repo, monkeypatch):
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    real_apply = combine.apply_combination
    holder: dict = {}

    def apply_then_interrupt(*args, **kwargs):
        # SIGTERM arrives while the apply runs: the apply completes, then the
        # cancellation reaches the step.
        holder["loop"].call_soon_threadsafe(holder["task"].cancel)
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(combine, "apply_combination", apply_then_interrupt)
    holder["loop"] = asyncio.get_running_loop()
    holder["task"] = task = asyncio.create_task(_run(repo))
    with pytest.raises(asyncio.CancelledError):
        await task
    flow_id = _flow_id()
    store = SessionStore()
    # Applied exactly once; the attempt has no receipt and is never replayed.
    assert _files(repo)["src/api/new.py"] == "n = 1\n"
    assert engine.receipts(store, flow_id) == []
    assert engine.unsettled_attempts(store, flow_id) == [(STEP, 1)]
    rows = [json.loads(line) for line in (engine.flow_dir(store, flow_id) / "progress"
                                          / f"{STEP}-1.delegate.jsonl").read_text().splitlines()]
    assert [r["status"] for r in rows if r["event"] == "combine"] == ["applying"]
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        await _resume(flow_id)
    assert stopped.value.code == "flow.interrupted_unsettled"
    assert len(launcher.launches) == ran


def test_a_crashed_editing_attempt_is_never_continued(tmp_path):
    store = SessionStore()
    flow_id = str(uuid.uuid4())
    flow_dir = engine.flow_dir(store, flow_id)
    (flow_dir / "progress").mkdir(parents=True)
    (flow_dir / engine.JOURNAL).write_text(json.dumps(
        {"event": "intent", "index": 0, "step": STEP, "attempt": 1}) + "\n")
    (flow_dir / "progress" / f"{STEP}-1.delegate.jsonl").write_text("\n".join(json.dumps(row)
        for row in ({"event": "start", "attempt": 1},
                    {"event": "combine", "status": "applying", "attempt": 1})) + "\n")
    meta = {"publication_policy": {"kind": "flow-verification"}, "flow": {"name": FLOW},
            "flow_state": "interrupted", "flow_stop": {"code": crash.OWNER_LOST}}
    with pytest.raises(FlowStopped) as stopped:
        crash.prove(store, flow_id, meta)
    assert stopped.value.code == crash.UNSETTLED
    assert "delegate step's attempt" in str(stopped.value)
    assert "stays quarantined and is never replayed" in str(stopped.value)


# --- the owned worker's copy ------------------------------------------------------------------


@pytest.mark.parametrize("case", [None, "unrecorded", "other-label", "other-attempt",
                                  "not-work", "bad-name", "copies-root", "no-progress"])
def test_an_editing_session_runs_only_in_the_copy_recorded_for_it(case):
    from types import SimpleNamespace

    from garuda.runtime.owned_role import _delegate_scratch

    store, flow = SessionStore(), str(uuid.uuid4())
    root = engine.flow_dir(store, flow)
    name = uuid.uuid4().hex
    work = root / "copies" / name / "work"
    work.mkdir(parents=True)
    (root / "progress").mkdir()
    rows = [{"event": "copy", "attempt": 1, "label": "r1-api", "dir": name}]
    if case == "unrecorded":
        rows = []
    elif case == "other-label":
        rows[0]["label"] = "r1-web"
    elif case == "other-attempt":
        rows[0]["attempt"] = 2
    if case != "no-progress":
        (root / "progress" / f"{STEP}-1.delegate.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows))
    where = {"not-work": work.parent, "copies-root": root / "copies"}.get(case, work)
    if case == "bad-name":
        where = root / "copies" / "not-a-copy" / "work"
        where.mkdir(parents=True)
    payload = {"kind": "acp", "no_edits": False, "sessions_root": str(store.root),
               "session_workspace_identity": [1, 2],
               "flow": {"flow_session": flow, "step": f"{STEP}:r1-api", "attempt": 1}}
    request = SimpleNamespace(workspace=str(where))
    if case is None:
        assert _delegate_scratch(payload, request) == str(work.resolve())
    else:
        with pytest.raises(ValueError):
            _delegate_scratch(payload, request)


# --- copy-layout probes (review of #1182) ----------------------------------------------------


def _copies_for(labels):
    store, flow = SessionStore(), str(uuid.uuid4())
    root = engine.flow_dir(store, flow)
    (root / "progress").mkdir(parents=True)
    names = {}
    for label in labels:
        names[label] = uuid.uuid4().hex
        (root / "copies" / names[label] / "work").mkdir(parents=True)
    payload = {"kind": "acp", "no_edits": False, "sessions_root": str(store.root),
               "session_workspace_identity": [1, 2],
               "flow": {"flow_session": flow, "step": f"{STEP}:r1-api", "attempt": 1}}
    return root, names, payload


def _copy_rows(root, rows):
    (root / "progress" / f"{STEP}-1.delegate.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows))


def _refused_in(payload, where):
    from types import SimpleNamespace

    from garuda.runtime.owned_role import _delegate_scratch

    with pytest.raises(ValueError):
        _delegate_scratch(payload, SimpleNamespace(workspace=str(where)))


def test_another_sessions_recorded_copy_is_refused():
    root, names, payload = _copies_for(["r1-api", "r1-web"])
    _copy_rows(root, [{"event": "copy", "attempt": 1, "label": "r1-api", "dir": names["r1-api"]},
                      {"event": "copy", "attempt": 1, "label": "r1-web", "dir": names["r1-web"]}])
    _refused_in(payload, root / "copies" / names["r1-web"] / "work")


def test_a_copy_named_only_by_another_kind_of_row_is_refused():
    root, names, payload = _copies_for(["r1-api"])
    _copy_rows(root, [{"event": "worker", "attempt": 1, "label": "r1-api",
                       "dir": names["r1-api"]}])
    _refused_in(payload, root / "copies" / names["r1-api"] / "work")


def test_a_recorded_copy_that_links_outside_the_flow_is_refused(tmp_path):
    root, _names, payload = _copies_for([])
    name = uuid.uuid4().hex
    (root / "copies" / name).mkdir(parents=True)
    outside = tmp_path / "realworkspace"
    outside.mkdir()
    os.symlink(outside, root / "copies" / name / "work")
    _copy_rows(root, [{"event": "copy", "attempt": 1, "label": "r1-api", "dir": name}])
    _refused_in(payload, root / "copies" / name / "work")


@linux
async def test_a_worker_writing_the_real_workspace_applies_nothing(repo, monkeypatch):
    async def rogue(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        (repo / "README.md").write_text("rogue\n")  # straight into the real workspace
        return StepResult(session, True, _block("notes", "web"), _closure(launch, session))

    launcher = Owned(_table(**{f"{STEP}:r1-web": rogue}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    try:
        outcome = await _run(repo)
        stop = outcome.flow.stopped
    except FlowStopped as exc:
        stop = exc
    assert stop is not None and stop.code == "flow.no_edits_changed", stop
    files = _files(repo)
    assert "src/api/new.py" not in files and files["src/web/b.py"] != "b = 2\n"
    assert "review" not in launcher.ids()


@linux
async def test_an_interrupt_with_an_unproved_closure_never_settles(repo, monkeypatch):
    from garuda.runtime.owned_role import StepInterrupted

    started = asyncio.Event()

    async def unproved_interrupt(launch, session):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise StepInterrupted(StepResult(session, False, "", None, error="x")) from None

    launcher = Owned(_table(**{f"{STEP}:r1-web": unproved_interrupt}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    await asyncio.sleep(.5)
    task.cancel()
    settled = None
    try:
        settled = await task
    except (asyncio.CancelledError, FlowStopped):
        pass
    if settled is not None:
        assert settled.flow.stopped.code != engine.INTERRUPTED_STOP, "settled as resumable"
    assert _files(repo) == before
    (flow_id,) = [m["session_id"] for m in SessionStore().list_sessions(limit=None)
                  if m.get("kind") == "flow"]
    assert ("receipt", STEP, 1) not in _journal(flow_id)
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped):
        await _resume(flow_id)
    assert len(launcher.launches) == ran


# --- an unproved closure decides; the heartbeat stops on quarantine --------------------------


@linux
@pytest.mark.parametrize("sibling", ["launcher", "record", "lease"])
async def test_an_unproved_closure_decides_even_when_a_sibling_worker_fails_first(
        repo, monkeypatch, sibling):
    """r1-web ends without a closure, which quarantines the lease; r1-api, first in task
    order, then fails: its launcher errs, its record cannot be written, or it returns
    on the quarantined lease (whose release is a launch error). The unproved closure
    still decides the attempt."""
    from garuda.flows.delegate_edit import _EditDelegate

    proved = asyncio.Event()

    async def no_closure(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 9\n")
        try:
            return StepResult(session, True, _block("notes", "web"), None)  # cleanup unproved
        finally:
            proved.set()

    async def after_unproved(launch, session):
        await proved.wait()
        for _ in range(3000):  # until r1-web's unproved closure quarantined the lease
            if any(held.quarantined for held in _held(launch.flow_session)):
                break
            await asyncio.sleep(.01)
        await asyncio.sleep(.05)
        if sibling == "launcher":
            raise RuntimeError("the launcher failed")
        return StepResult(session, True, _block("notes", "api"), _closure(launch, session))

    if sibling == "record":
        real_record = _EditDelegate._worker_record

        async def failing_record(self, turn, task, digest, label, *args, **kwargs):
            if label == "r1-api":
                raise RuntimeError("its record could not be written")
            return await real_record(self, turn, task, digest, label, *args, **kwargs)

        monkeypatch.setattr(_EditDelegate, "_worker_record", failing_record)
    launcher = Owned(_table(**{f"{STEP}:r1-api": after_unproved,
                               f"{STEP}:r1-web": no_closure}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    outcome = await _run(repo)
    stop = outcome.flow.stopped
    assert stop.code == "flow.cleanup_unproved", stop
    assert "without bound descendant closure" in str(stop)  # not the sibling's error
    flow_id = outcome.flow.flow_session
    assert SessionStore().load_meta(flow_id)["flow_state"] == "quarantined"
    assert _files(repo) == before
    assert _journal(flow_id) == [("intent", STEP, 1)]
    assert engine.unsettled_attempts(SessionStore(), flow_id) == [(STEP, 1)]


@linux
async def test_an_unproved_start_refusal_of_a_worker_stops_the_heartbeat(repo, monkeypatch):
    """A worker refused at its start without its harness proved gone quarantines the
    flow; its heartbeat stops in the quarantine branch, the only place that stops it on
    this path (the engine's quarantine helpers do not)."""
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard
    from garuda.runtime.roles import RoleRefused

    async def refuses(launch, session):
        exc = RoleRefused("role.start_failed", "its harness may still run")
        exc.harness_closed = None  # nothing proves its harness gone
        raise exc

    heartbeats = []
    real_stop = WorkspaceLeaseGuard.stop_heartbeat

    async def stop_heartbeat(self):
        heartbeats.append(self.session_id)
        return await real_stop(self)

    monkeypatch.setattr(WorkspaceLeaseGuard, "stop_heartbeat", stop_heartbeat)
    launcher = Owned(_table(**{f"{STEP}:r1-web": refuses}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    try:
        outcome = await _run(repo)
        stop = outcome.flow.stopped
    except FlowStopped as exc:
        stop = exc
    flow_id = launcher.launches[0].flow_session
    assert stop is not None
    assert SessionStore().load_meta(flow_id)["flow_state"] == "quarantined"
    assert flow_id in heartbeats
    assert _files(repo) == before
    assert all(launch.capability.revoked for launch in launcher.launches)


# --- part 3's closure binding, for an editing step's copies ---------------------------------


@linux
async def test_each_copy_sessions_closure_binds_its_own_copy(repo, monkeypatch):
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    (receipt,) = [r for r in engine.receipts(SessionStore(), flow_id) if r["step"] == STEP]
    flow_workspace = [repo.stat().st_dev, repo.stat().st_ino]
    copies = {launch.step_id.partition(":")[2]: launch.workspace for launch in launcher.launches
              if launch.step_id != "review"}
    assert sorted(c["label"] for c in receipt["closures"]) == sorted(copies)
    for closure in receipt["closures"]:
        bound = closure["closure"]
        assert bound["workspace_identity"] == flow_workspace  # the lent workspace
        # Its own copy, recorded before the session ran, never the workspace.
        assert "/copies/" in copies[closure["label"]]
        assert bound["session_workspace_identity"] != flow_workspace
        assert "operation_id" not in bound  # a CLI flow


@linux
@pytest.mark.parametrize("names", ["the-workspace", "another-copy", "none"])
async def test_a_closure_not_bound_to_its_own_copy_quarantines(repo, monkeypatch, names):
    async def misbound(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        closure = _closure(launch, session)
        if names == "the-workspace":
            closure["session_workspace_identity"] = closure["workspace_identity"]
        elif names == "another-copy":
            other = Path(launch.workspace).parent.parent / "elsewhere"
            other.mkdir(exist_ok=True)
            closure["session_workspace_identity"] = [other.stat().st_dev, other.stat().st_ino]
        else:
            del closure["session_workspace_identity"]
        return StepResult(session, True, _block("notes", "web"), closure)

    launcher = Owned(_table(**{f"{STEP}:r1-web": misbound}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.cleanup_unproved", outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    assert SessionStore().load_meta(flow_id)["flow_state"] == "quarantined"
    assert _files(repo) == before
    assert _journal(flow_id) == [("intent", STEP, 1)]


@pytest.mark.parametrize("flag", [False, None])
async def test_a_dashboard_flow_with_an_editing_step_refuses_in_the_engine_with_the_setting_off(
        repo, flag):
    """With the setting off, a dashboard operation's runner refuses an editing delegate
    step before its session, lease or any step, exactly as before (with it on, part 4
    runs it: tests/test_web_flow_delegate_edit.py)."""
    _write_config(_config(flag=flag))
    resolved = gy.load_effective(repo)
    launcher = Owned({})

    async def admitted(*_args):
        raise AssertionError("never admitted")

    info = repo.stat()
    runner = FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                        task="go", launcher=launcher,
                        operation_binding={"operation_id": str(uuid.uuid4()),
                                           "workspace_identity": [info.st_dev, info.st_ino]},
                        on_admitted=admitted)
    assert runner.owned_flow
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == engine.DELEGATE_OWNED_STOP and stopped.value.step == STEP
    assert str(stopped.value) == OLD_MESSAGE
    assert launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()
