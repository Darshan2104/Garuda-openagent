"""Background dashboard admission at the detached worker and queue boundary."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import threading
import uuid
from pathlib import Path

import pytest
import yaml

from garuda.acp.fake_agent import MODE_AUTHORITY as FAKE_AGENT_MODES
from garuda.config import garuda_yaml as gy
from garuda.interfaces import bg_sessions
from garuda.runtime.capacity import CapacityStore
from garuda.runtime.queue import QueueStore, scope_for
from garuda.scenarios.gateway import FlowStartGateway, FlowStartRequest
from tests.test_web_flow_starts import LINUX, _body, _call
from tests.test_web_run_starts import _context, _preview, _start, _workspace


def configure(tmp_path, *, parked=False):
    fixture = tmp_path / "fixture.py"
    counter = tmp_path / "prompts"
    fixture.write_text(
        "import sys,pathlib\n"
        f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
        "from garuda.acp import fake_agent\n"
        "original=fake_agent._handle_prompt\n"
        "def prompt(*args,**kwargs):\n"
        f"    with pathlib.Path({str(counter)!r}).open('a') as output: output.write('prompt\\n')\n"
        "    return original(*args,**kwargs)\n"
        "fake_agent._handle_prompt=prompt\n"
        f"raise SystemExit(fake_agent.main(['--profile',{'approval' if parked else 'success'!r}]))\n")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(yaml.safe_dump({"runtimes": [{"runtime_id": "background-fixture", "kind": "acp", "modes": FAKE_AGENT_MODES,
        "version": "1", "command": [sys.executable, str(fixture)]}], "capacity": {"background-fixture": 1}}))
    gy.user_path().write_text(gy.dump({"version": 1, "roles": {"coder": {"harness": "background-fixture"}}}))
    return counter


async def wait_for(call, predicate, timeout=30):
    async with asyncio.timeout(timeout):
        while True:
            value = await call()
            if predicate(value):
                return value
            await asyncio.sleep(0.05)


async def terminal(gateway, operation):
    return await wait_for(lambda: gateway.status(operation),
                          lambda row: row["status"] in {"terminal", "quarantined"})


@LINUX
@pytest.mark.parametrize("action", ["finish", "cancel", "answer"])
async def test_detached_start_survives_server_close_and_duplicate_without_second_prompt(tmp_path, action):
    workspace = _workspace(tmp_path)
    counter = configure(tmp_path, parked=action != "finish")
    ctx = await _context(tmp_path, workspace)
    replacement = None
    session = None
    try:
        inputs = {"goal": "execute exactly once in the detached worker", "options": {"bg": True}}
        preview = await _preview(ctx, "run-with-role", inputs)
        assert preview["authority"]["can_start"], preview["authority"]["diagnostics"]
        operation = str(uuid.uuid4())
        request = _start(preview, operation, "run-with-role", inputs)
        response = await _call(ctx, "/api/scenarios/start", method="POST", body=request)
        assert response.status in {201, 202}, _body(response)
        session = _body(response)["session_id"]
        await ctx.flow_starts.aclose()
        replacement = FlowStartGateway(store=ctx.store, workspaces=ctx.workspaces,
            max_permission="smart", approvals=ctx.flow_starts.approvals)
        # No compile, enqueue or spawn path is reachable through this duplicate.
        duplicate = await replacement.admit(FlowStartRequest.parse(request))
        assert duplicate["duplicate"] and duplicate["session_id"] == session
        if action != "finish":
            from garuda.acp.approval_channel import FileApprovalChannel

            async def pending():
                for child in ctx.store.list_sessions():
                    if child.get("flow_step", {}).get("flow_session") == session:
                        channel = FileApprovalChannel(ctx.store.session_dir(child["session_id"]) / "approvals", child["session_id"])
                        rows = channel.pending()
                        if rows:
                            return channel, rows[0]
                return None

            channel, approval = await wait_for(pending, bool)
            assert CapacityStore().holders("background-fixture") == [session]
            if action == "cancel":
                assert bg_sessions.cancel(ctx.store, session) == "asked the running worker to stop"
            else:
                from garuda.acp.approval_channel import write_answer

                write_answer(channel.directory, channel.session_id, approval["approval_id"], True,
                             expect_digest=approval["digest"])
        result = await terminal(replacement, operation)
        assert result["status"] == "terminal", result
        assert result["outcome"] == ("interrupted" if action == "cancel" else "completed"), result
        assert counter.read_text().splitlines() == ["prompt"]
        if action == "cancel":
            # #898: once its worker tree is proved closed, the stopped run's step
            # session settles cancelled with its parent; it never reads as crashed.
            from garuda.runtime import session_state

            steps = [m for m in ctx.store.list_sessions(limit=None)
                     if (m.get("flow_step") or {}).get("flow_session") == session]
            assert len(steps) == 1
            state = session_state.effective_state(steps[0])
            assert (state["process"], state["work"], state["outcome"]) == (
                "exited", "stopped", "cancelled"), steps[0]
            assert steps[0]["status"] == "cancelled" and not session_state.is_crashed(state)
        assert QueueStore().entries() == []
        assert CapacityStore().holders("background-fixture") == []
        meta = ctx.store.load_meta(session)
        assert meta["background_closure"]["queue_released"]
        assert meta["flow_operation"]["operation_id"] == operation
        assert replacement.intents.read(operation)["phase"] == "launch-authorized"
        again = await replacement.admit(FlowStartRequest.parse(request))
        assert again["session_id"] == session and counter.read_text().splitlines() == ["prompt"]
    finally:
        if session:
            bg_sessions.cancel(ctx.store, session)
        await ctx.flow_starts.aclose()
        if replacement:
            await replacement.aclose()
        await ctx.live.aclose()


@LINUX
@pytest.mark.parametrize("action", ["cancel", "drift"])
async def test_waiting_background_holds_no_workspace_and_never_dispatches_after_cancel_or_drift(tmp_path, action):
    from garuda.workspace.lease import LeaseStore

    workspace = _workspace(tmp_path)
    counter = configure(tmp_path)
    capacity = CapacityStore()
    blocker = capacity.reserve("background-fixture", "foreground-blocker", 1)
    ctx = await _context(tmp_path, workspace)
    session = None
    try:
        inputs = {"goal": "wait without a workspace lease", "sources": ["source.txt"],
                  "options": {"bg": True, "isolation": "worktree"}}
        preview = await _preview(ctx, "run-with-role", inputs)
        operation = str(uuid.uuid4())
        response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start(
            preview, operation, "run-with-role", inputs))
        assert response.status in {201, 202}, _body(response)
        session = _body(response)["session_id"]
        assert (await ctx.flow_starts.status(operation))["status"] == "queued"
        assert LeaseStore().live_holders_for_session(session) == []
        assert not ctx.store.load_meta(session).get("worktree")
        if action == "cancel":
            assert bg_sessions.cancel(ctx.store, session) == "removed from the queue before it started"
        else:
            (workspace / "source.txt").write_text("changed while queued\n")
        capacity.release(blocker)
        result = await terminal(ctx.flow_starts, operation)
        assert result["status"] == "terminal", result
        assert result["outcome"] == ("interrupted" if action == "cancel" else "stopped")
        assert not counter.exists()
        assert QueueStore().entries(scope_for("background-fixture")) == []
        assert capacity.holders("background-fixture") == []
    finally:
        capacity.release(blocker)
        if session:
            bg_sessions.cancel(ctx.store, session)
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()


@LINUX
@pytest.mark.parametrize("isolation,checked", [("worktree", True), ("auto", False)])
async def test_detached_native_run_keeps_workspace_metadata_and_owned_checks(tmp_path, monkeypatch, isolation, checked):
    from tests.test_web_flow_starts import _local_model
    from tests.test_web_run_starts import _configure

    monkeypatch.setenv("OPENAI_API_KEY", "local-protocol-fixture")
    workspace = _workspace(tmp_path)
    _configure(workspace)
    server, requests, _started, _release = _local_model()
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({
        "models": {"owned": {"model": "openai/owned-start",
                              "api_base": f"http://127.0.0.1:{server.server_port}/v1"}},
        "model_bindings": {"default": {"reasoning": "owned"}}, "capacity": {"native": 1}}))
    ctx = await _context(tmp_path, workspace)
    session = None
    try:
        inputs = {"goal": "finish one detached native run",
                  "options": {"bg": True, "isolation": isolation,
                              **({"checks": ["git status --porcelain"]} if checked else {})}}
        preview = await _preview(ctx, "run-with-role", inputs)
        operation = str(uuid.uuid4())
        response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start(
            preview, operation, "run-with-role", inputs))
        assert response.status in {201, 202}, _body(response)
        session = _body(response)["session_id"]
        result = await terminal(ctx.flow_starts, operation)
        assert result["status"] == "terminal" and result["outcome"] == "completed", result
        assert len(requests) == 1
        meta = ctx.store.load_meta(session)
        if isolation == "worktree":
            assert meta["workspace"] == meta["worktree"] != str(workspace)
            assert meta["source_repo"] == str(workspace)
        assert bool(meta.get("acceptance_receipts")) is checked
        assert meta["background_closure"]["workspace_released"]
        assert CapacityStore().holders("native") == []
    finally:
        if session and ctx.store.session_dir(session).joinpath("meta.json").exists():
            bg_sessions.cancel(ctx.store, session)
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("cut,status", [("enqueue", "uncertain"), ("spawn", "terminal")])
async def test_partial_background_publication_is_projected_without_reenqueue(tmp_path, monkeypatch, cut, status):
    workspace = _workspace(tmp_path)
    counter = configure(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    ctx = await _context(tmp_path, workspace)
    calls = []
    original = QueueStore.enqueue

    def enqueue(queue, *args, **kwargs):
        calls.append("enqueue")
        if cut == "enqueue":
            raise OSError("publication cut before queue admission")
        return original(queue, *args, **kwargs)

    def spawn(*args, **kwargs):
        calls.append("spawn")
        raise OSError("worker could not be created")

    monkeypatch.setattr(QueueStore, "enqueue", enqueue)
    monkeypatch.setattr(bg_sessions, "_spawn_worker", spawn)
    try:
        inputs = {"goal": "never retry a partial detached launch", "options": {"bg": True}}
        preview = await _preview(ctx, "run-with-role", inputs)
        operation = str(uuid.uuid4())
        request = _start(preview, operation, "run-with-role", inputs)
        response = await _call(ctx, "/api/scenarios/start", method="POST", body=request)
        assert _body(response)["status"] == status
        await ctx.flow_starts.aclose()
        replacement = FlowStartGateway(store=ctx.store, workspaces=ctx.workspaces,
                                      max_permission="smart", approvals=ctx.flow_starts.approvals)
        before = list(calls)
        row = await replacement.admit(FlowStartRequest.parse(request))
        assert row["status"] == status and row["duplicate"]
        assert calls == before and not counter.exists()
        assert QueueStore().entries() == []
        assert replacement.intents.read(operation)["queue_admission"]["item_id"] == row["session_id"]
        await replacement.aclose()
    finally:
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()


@LINUX
async def test_live_pending_claim_publication_stays_pollable_and_finishes_once(tmp_path, monkeypatch):
    """A queue journal publication is uncertainty for dispatch, not for a bound live starter."""
    from garuda.scenarios.background import project

    workspace = _workspace(tmp_path)
    counter = configure(tmp_path)
    barriers = tmp_path / "claim-publications"
    barriers.mkdir()
    wrapper = tmp_path / "background-worker.py"
    wrapper.write_text(textwrap.dedent("""
        import os
        import sys
        import time
        import traceback
        from pathlib import Path

        from garuda.runtime.queue import QueueStore

        session_id = sys.argv[1]
        barriers = Path(os.environ["GARUDA_CLAIM_BARRIERS"])
        (barriers / "started").write_text("started\\n")
        deadline = time.monotonic() + 30
        while not (barriers / "release-started").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("worker start barrier was not released")
            time.sleep(0.01)
        original_publish = QueueStore._publish
        observed = set()

        def publish(queue, state):
            original_publish(queue, state)
            pending = [record for record in state.get("pending", {}).values()
                       if record.get("operation") == "claim"
                       and record.get("entry", {}).get("id") == session_id]
            if len(pending) != 1:
                return
            phase = pending[0].get("phase")
            if phase not in {"intent", "published"} or phase in observed:
                return
            observed.add(phase)
            (barriers / phase).write_text("published\\n")
            deadline = time.monotonic() + 30
            while not (barriers / f"release-{phase}").exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"claim {phase} barrier was not released")
                time.sleep(0.01)

        QueueStore._publish = publish
        try:
            from garuda.interfaces.bg_sessions import run_worker
            code = run_worker(session_id)
        except BaseException:
            (barriers / "error").write_text(traceback.format_exc())
            raise
        raise SystemExit(code)
    """))

    workers = []

    def spawn(session_id, *, store_root=None):
        env = dict(os.environ, GARUDA_CLAIM_BARRIERS=str(barriers),
                   PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        if store_root is not None:
            env["GARUDA_SESSIONS_DIR"] = str(store_root.resolve())
        stderr = (barriers / "stderr").open("wb")
        try:
            process = subprocess.Popen(
                [sys.executable, str(wrapper), session_id], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=stderr,
                start_new_session=True, close_fds=True, env=env)
        finally:
            stderr.close()
        workers.append(process)
        return process

    def evidence():
        roots = [ctx.store.root, QueueStore().root, CapacityStore().root,
                 Path(os.environ["GARUDA_LEASES_DIR"])]
        return {str(path): path.read_bytes() for root in roots if root.exists()
                for path in root.rglob("*") if path.is_file()}

    async def publication(phase):
        error = barriers / "error"
        if error.exists():
            pytest.fail(error.read_text())
        if workers and workers[0].poll() is not None:
            stderr = barriers / "stderr"
            pytest.fail(f"worker exited before {phase}: poll={workers[0].poll()} args={workers[0].args!r} "
                        f"stderr={stderr.read_text() if stderr.exists() else ''}")
        return (barriers / phase).exists()

    monkeypatch.setattr(bg_sessions, "_spawn_worker", spawn)
    ctx = await _context(tmp_path, workspace)
    session = None
    resume_projection = threading.Event()
    resume_pending_projection = threading.Event()
    try:
        inputs = {"goal": "execute exactly once after a journaled claim", "options": {"bg": True}}
        preview = await _preview(ctx, "run-with-role", inputs)
        operation = str(uuid.uuid4())
        response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start(
            preview, operation, "run-with-role", inputs))
        assert response.status in {201, 202}, _body(response)
        session = _body(response)["session_id"]
        intent = ctx.flow_starts.intents.read(operation)

        await wait_for(lambda: publication("started"), bool)
        original_load_meta = ctx.store.load_meta
        initial_meta_read = threading.Event()
        reads = 0

        def load_meta(session_id):
            nonlocal reads
            meta = original_load_meta(session_id)
            if session_id == session and reads == 0:
                reads += 1
                initial_meta_read.set()
                if not resume_projection.wait(30):
                    raise TimeoutError("projector metadata barrier was not released")
            return meta

        monkeypatch.setattr(ctx.store, "load_meta", load_meta)
        projection = asyncio.create_task(ctx.flow_starts.status(operation))
        assert await asyncio.to_thread(initial_meta_read.wait, 30)
        launcher_worker = original_load_meta(session)["worker"]
        assert "epoch" not in launcher_worker
        (barriers / "release-started").touch()
        await wait_for(lambda: publication("intent"), bool)
        claimed_worker = original_load_meta(session)["worker"]
        assert isinstance(claimed_worker.get("epoch"), str) and claimed_worker != launcher_worker
        before = evidence()
        resume_projection.set()
        projected = await projection
        assert projected["status"] == "admitted", projected
        assert projected["reason"] == "admission.pending" and projected["outcome"] is None
        assert projected["flow_state"] == "queued"
        assert evidence() == before and not counter.exists()

        mismatched = json.loads(json.dumps(intent))
        mismatched["queue_admission"]["config_digest"] = "0" * 64
        assert project(ctx.store, mismatched)["status"] == "uncertain"

        meta = ctx.store.load_meta(session)
        worker = meta["worker"]
        ctx.store.update_meta(session, {"worker": {**worker, "epoch": "0" * 32}})
        assert (await ctx.flow_starts.status(operation))["status"] in {"uncertain", "quarantined"}
        ctx.store.update_meta(session, {"worker": worker})

        ctx.store.update_meta(session, {"status": "success", "flow_state": "completed"})
        assert (await ctx.flow_starts.status(operation))["status"] != "terminal"
        ctx.store.update_meta(session, {"status": meta["status"], "flow_state": meta["flow_state"]})

        for verdict in (False, None):
            with monkeypatch.context() as patch:
                patch.setattr("garuda.runtime.ownership.owner_liveness", lambda _owner, value=verdict: value)
                assert (await ctx.flow_starts.status(operation))["status"] in {"uncertain", "quarantined"}

        launch_path = ctx.store.session_dir(session) / bg_sessions.LAUNCH_FILE
        launch_bytes = launch_path.read_bytes()
        launch_path.write_text("{}\n")
        assert (await ctx.flow_starts.status(operation))["status"] == "uncertain"
        launch_path.write_bytes(launch_bytes)

        (barriers / "release-intent").touch()
        await wait_for(lambda: publication("published"), bool)
        before = evidence()
        projected = await ctx.flow_starts.status(operation)
        assert projected["status"] == "admitted", projected
        assert projected["reason"] == "admission.pending" and projected["flow_state"] == "queued"
        assert evidence() == before and not counter.exists()

        queue_path = QueueStore().root / "state.json"
        queue_bytes = queue_path.read_bytes()
        queue_document = json.loads(queue_bytes)
        claim = queue_document["scopes"][intent["queue_admission"]["scope"]]["claims"][session]
        claim["quarantined"] = True
        queue_path.write_text(json.dumps(queue_document))
        assert (await ctx.flow_starts.status(operation))["status"] == "quarantined"
        queue_path.write_bytes(queue_bytes)

        corrupt = json.loads(queue_bytes)
        transaction = next(iter(corrupt["pending"]))
        corrupt["pending"][transaction]["phase"] = "invalid"
        queue_path.write_text(json.dumps(corrupt))
        assert (await ctx.flow_starts.status(operation))["status"] == "uncertain"
        queue_path.write_bytes(queue_bytes)

        original_inspect = QueueStore.inspect
        pending_claim_read = threading.Event()

        def inspect(queue, scope=None):
            snapshot = original_inspect(queue, scope)
            if (not pending_claim_read.is_set()
                    and any(row.get("pending_operation") == "claim" for row in snapshot[1])):
                pending_claim_read.set()
                if not resume_pending_projection.wait(30):
                    raise TimeoutError("projector queue barrier was not released")
            return snapshot

        monkeypatch.setattr(QueueStore, "inspect", inspect)
        projection = asyncio.create_task(ctx.flow_starts.status(operation))
        assert await asyncio.to_thread(pending_claim_read.wait, 30)
        (barriers / "release-published").touch()
        await wait_for(
            lambda: asyncio.to_thread(original_load_meta, session),
            lambda current: current.get("flow_state") == "completed"
            and current.get("background_closure") is not None)
        resume_pending_projection.set()
        result = await projection
        assert result["status"] == "terminal" and result["outcome"] == "completed", result
        assert counter.read_text().splitlines() == ["prompt"]
        assert QueueStore().entries() == [] and CapacityStore().holders("background-fixture") == []
        meta = ctx.store.load_meta(session)
        assert meta["background_closure"] == {
            "version": 1, "worker": meta["worker"],
            "queue_released": True, "workspace_released": True}
    finally:
        resume_projection.set()
        resume_pending_projection.set()
        (barriers / "release-started").touch()
        (barriers / "release-intent").touch()
        (barriers / "release-published").touch()
        if session:
            bg_sessions.cancel(ctx.store, session)
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()


async def test_queue_coordinator_cannot_release_an_active_owned_role_loan(tmp_path):
    from garuda.interfaces.run_guard import BorrowedLease, WorkspaceLeaseGuard
    from garuda.runtime.ownership import current_owner
    from garuda.scenarios.background import BackgroundAdmission

    capacity = CapacityStore(tmp_path / "capacity")
    queue = QueueStore(tmp_path / "queue", capacity=capacity, ceiling=lambda _key: 1)
    session, child = str(uuid.uuid4()), str(uuid.uuid4())
    scope, owner = scope_for("native"), current_owner()
    queue.enqueue(scope, session, harness="native", session_id=session, config_digest="a" * 64)
    assert queue.try_claim(scope, session, owner)
    queue.begin_dispatch(scope, session, owner)
    admission = BackgroundAdmission(queue, session, scope, owner, {"queue": {
        "scope": scope, "item_id": session, "harness": "native", "config_digest": "a" * 64}})
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    parent = WorkspaceLeaseGuard(str(workspace), session, capacity_key="native", queued_admission=admission)
    parent.acquire()
    capability = parent.delegate(child)
    borrower = BorrowedLease(capability, capacity_key="native")
    borrower.acquire()
    try:
        from garuda.runtime.capacity import CapacityError

        with pytest.raises(CapacityError, match="borrower"):
            queue.release(scope, session, owner)
        assert capacity.holders("native") == [session]
        assert queue.entries(scope)[0]["quarantined"]  # failed release keeps its durable intent
    finally:
        await borrower.release()
        parent.revoke(capability)
        await parent.release()
    assert queue.release(scope, session, owner)
    assert capacity.holders("native") == [] and queue.entries(scope) == []


def _dead_mutating_holder(workspace, session_id):
    """A mutating lease whose owner was SIGKILLed: a dashboard killed mid-flow."""
    script = textwrap.dedent("""
        import os, signal, sys
        from garuda.workspace.lease import LeaseStore
        LeaseStore().acquire(sys.argv[1], sys.argv[2], "mutating", ttl_sec=3600)
        os.kill(os.getpid(), signal.SIGKILL)
    """)
    process = subprocess.run(
        [sys.executable, "-c", script, str(workspace), session_id],
        env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])),
        capture_output=True, text=True, timeout=60)
    assert process.returncode == -9, process.stderr


def _failing_worker_spawn(tmp_path, workers):
    """Spawn the real detached worker with its run raising an unexpected error."""
    wrapper = tmp_path / "failing-worker.py"
    wrapper.write_text(textwrap.dedent("""
        import sys

        from garuda.agents.role_runs import RoleRunService

        async def broken(*_args, **_kwargs):
            raise RuntimeError("fixture broke\\n  on a second line with sk-ant-api03-"
                               + "A" * 40)

        RoleRunService.run_prepared = broken
        from garuda.interfaces.bg_sessions import run_worker
        raise SystemExit(run_worker(sys.argv[1]))
    """))

    def spawn(session_id, *, store_root=None):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        if store_root is not None:
            env["GARUDA_SESSIONS_DIR"] = str(store_root.resolve())
        log = (tmp_path / "failing-worker.stderr").open("wb")
        try:
            process = subprocess.Popen(
                [sys.executable, str(wrapper), session_id], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=log, start_new_session=True,
                close_fds=True, env=env)
        finally:
            log.close()
        workers.append(process)
        return process

    return spawn


@LINUX
@pytest.mark.parametrize("failure", ["busy-workspace", "unexpected"])
async def test_background_worker_failure_records_its_cause_on_session_and_operation(
        tmp_path, monkeypatch, failure):
    """N1: a background run that fails before launch says why, not only in worker.log.

    A workspace still mutably held by a dead flow is refused with the
    foreground's `workspace.busy` and the lease's own next step; any other
    error records a redacted one-line cause. One writer per workspace holds.
    """
    from garuda.core import read_model
    from garuda.workspace.lease import LeaseStore

    workspace = _workspace(tmp_path)
    counter = configure(tmp_path)
    workers = []
    dead = "dead-flow-holder"
    if failure == "busy-workspace":
        _dead_mutating_holder(workspace, dead)
    else:
        monkeypatch.setattr(bg_sessions, "_spawn_worker", _failing_worker_spawn(tmp_path, workers))
    ctx = await _context(tmp_path, workspace)
    session = None
    try:
        inputs = {"goal": "wait in the background", "options": {"bg": True}}
        preview = await _preview(ctx, "run-with-role", inputs)
        operation = str(uuid.uuid4())
        response = await _call(ctx, "/api/scenarios/start", method="POST", body=_start(
            preview, operation, "run-with-role", inputs))
        assert response.status in {201, 202}, _body(response)
        session = _body(response)["session_id"]
        result = await wait_for(lambda: ctx.flow_starts.status(operation),
                                lambda row: row["status"] in {"terminal", "quarantined", "refused"})
        meta = ctx.store.load_meta(session)
        row = read_model.session(ctx.store, session)
        assert not counter.exists()  # nothing ran
        if failure == "busy-workspace":
            # As the foreground reports it: refused, with the code and the next step.
            assert result["status"] == "refused" and result["outcome"] is None, result
            assert result["reason"] == "workspace.busy"
            assert f"garuda runtime recover --session {dead}" in result["detail"]
            assert meta["status"] == "refused" and row["state"]["outcome"] == "refused"
            assert row["error"]["code"] == "workspace.busy"
            assert f"mutably held by session {dead}" in row["error"]["detail"]
            assert f"garuda runtime recover --session {dead}" in row["error"]["detail"]
            # Only reporting changed: the dead flow still holds the workspace.
            assert [lease.session_id for lease in LeaseStore().holders_of(workspace)] == [dead]
        else:
            assert result["status"] == "terminal" and result["outcome"] == "stopped", result
            assert result["reason"] == "flow.failed"
            assert row["state"]["outcome"] == "failed" and row["error"]["code"] == "flow.failed"
            detail = row["error"]["detail"]
            assert detail.startswith("RuntimeError: fixture broke on a second line")
            assert "\n" not in detail and "sk-ant-" not in detail and "[REDACTED" in detail
            assert result["detail"] == detail
            # The traceback stays in the worker's log.
            log = (ctx.store.session_dir(session) / bg_sessions.LOG_FILE).read_text()
            assert "Traceback" in log and "RuntimeError: fixture broke" in log
        assert meta["background_closure"]["queue_released"]
        assert QueueStore().entries() == [] and CapacityStore().holders("background-fixture") == []
    finally:
        for process in workers:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=30)
        if session:
            bg_sessions.cancel(ctx.store, session)
        await ctx.flow_starts.aclose()
        await ctx.live.aclose()
