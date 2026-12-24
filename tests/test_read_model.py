"""The shared read model and the live stream (#167, plan task D.3)."""

import http.client
import json
import sys
import threading
import time

import pytest

from garuda.acp.approval_channel import FileApprovalChannel
from garuda.acp.broker import ApprovalRequest
from garuda.core import read_model
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.interfaces.main import main
from garuda.interfaces.web.routes import DashboardContext, sse_frames
from garuda.runtime import session_state
from garuda.runtime.queue import QueueStore, scope_for
from garuda.types import AgentResult
from tests.test_resume_baseline import repo as _repo

repo = _repo

TOKEN = "t" * 24


def _ids():
    return {n: f"00000000-0000-0000-0000-00000000000{i}" for i, n in enumerate(
        ["done", "queued", "crashed", "flow", "waiting"], start=1)}


@pytest.fixture
def world(tmp_path):
    """Sessions in every interesting state, written by the production writers."""
    store = SessionStore()
    ids = _ids()
    ws = str(tmp_path)
    for name, sid in ids.items():
        store.begin(sid, task=f"task {name}", model="m/x", agent="build", workspace=ws)
    store.finish(ids["done"], AgentResult(success=True, final_message="ok", messages=[], turns=2,
                                          metadata={"completion_gate": {"verifier": True}}))
    # a queued background session
    store.update_meta(ids["queued"], {"status": "queued", "state": session_state.queued(),
                                      "background": True})
    queue = QueueStore()
    blocker = queue.enqueue(scope_for("native"), "blocker")
    queue.try_claim(scope_for("native"), blocker)
    queue.enqueue(scope_for("native"), ids["queued"], harness="native", session_id=ids["queued"])
    # a crashed one: its recorded owner is gone
    store.update_meta(ids["crashed"], {"state": session_state.started(
        {"pid": 2_000_000_000, "identity": "gone", "pgid": 1, "epoch": "e"})})
    # a flow with a review that is not verification
    store.update_meta(ids["flow"], {
        "kind": "flow", "flow": {"name": "review-loop", "steps": ["code", "review"]},
        "flow_state": "running", "review": {"verdict": "approved", "reviewer": "r"}})
    directory = engine.flow_dir(store, ids["flow"])
    (directory / "receipts").mkdir(parents=True, exist_ok=True)
    ref = {"type": "diff", "digest": "d" * 64, "producer_step": "code",
           "producer_session": ids["done"], "attempt": 1, "size": 12,
           "workspace_version": "v1", "path": "artifacts/x", "version": 1}
    engine._write_once(directory / "receipts" / "code-1.json", {
        "index": 0, "step": "code", "role": "coder", "attempt": 1, "session_id": ids["done"],
        "success": True, "inputs": [], "outputs": [ref], "status": "done",
        "workspace_version_before": "v1", "workspace_version_after": "v2",
        "recorded_at": "2026-10-02T00:00:00+00:00"})
    engine._write_once(directory / "receipts" / "review-1.json", {
        "index": 1, "step": "review", "role": "reviewer", "attempt": 1,
        "session_id": ids["queued"], "success": True, "inputs": [ref], "outputs": [],
        "status": "stopped", "stop": {"code": "flow.no_edits_changed", "message": "m"},
        "no_edits": {"result": "changed"},
        "workspace_version_before": "v2", "workspace_version_after": "v2",
        "recorded_at": "2026-10-02T00:01:00+00:00"})
    # a session waiting on an approval
    store.update_meta(ids["waiting"], {"state": {**session_state.started(), "work": "waiting"}})
    channel = FileApprovalChannel(store.session_dir(ids["waiting"]) / "approvals", ids["waiting"])
    channel.publish(ApprovalRequest("a1", "bash({'command': 'rm -rf build'})", "terminal",
                                    "native", ids["waiting"]),
                    ceiling="smart", expires_at=time.time() + 600)
    return store, queue, ids


def _by_id(rows):
    return {r["session_id"]: r for r in rows}


def test_rows_report_the_four_facts_and_derived_crash(world):
    store, queue, ids = world
    rows = _by_id(read_model.sessions(store, queue=queue))
    done, queued, crashed, waiting = (rows[ids[k]] for k in ("done", "queued", "crashed", "waiting"))
    assert (done["state"]["work"], done["state"]["outcome"], done["label"]) == \
        ("done", "completed", "completed")
    assert done["verification"]["status"] == "unavailable"  # a self-check is not verification
    assert queued["label"] == "queued" and queued["queue"]["state"] == "queued"
    assert queued["queue"]["position"] == 1
    assert crashed["crashed"] and crashed["label"] == "crashed"
    assert waiting["approvals_pending"] == 1
    assert done["usage"] == "unknown" and done["cost"] == "unknown"  # accounting is Set E's
    assert done["metered"] is None


def test_a_native_runs_recorded_metrics_are_its_metered_usage():
    def metered(purposes):
        return read_model.session_row(None, {"session_id": "s", "metrics": {"by_call_purpose": purposes}})["metered"]

    assert metered({
        "controller": {"calls": 2, "total_tokens": 2100, "cost_usd": 0.004, "cost_unknown_calls": 0},
        "summarizer": {"calls": 1, "total_tokens": 50, "cost_usd": 0.0, "cost_unknown_calls": 1,
                       "usage_unknown_calls": {"completion_tokens": 1, "total_tokens": 1}},
    }) == {"calls": 3, "total_tokens": 2150, "tokens_unknown_calls": 1, "cost_usd": 0.004,
           "cost_unknown_calls": 1}
    assert metered({}) is None and metered("damaged") is None


def test_a_review_outcome_is_never_verification(world):
    store, queue, ids = world
    row = read_model.session(store, ids["flow"], queue=queue)
    assert row["flow"]["review"] == {"verdict": "approved", "reviewer": "r"}
    assert row["verification"]["status"] == "unavailable"
    assert [s["id"] for s in row["flow"]["steps"]] == ["code", "review"]
    code, review = row["flow"]["steps"]
    assert (code["attempts"][0]["status"], code["attempts"][0]["delta"]) == ("done", True)
    assert code["attempts"][0]["outputs"][0]["type"] == "diff"
    attempt = review["attempts"][0]
    assert (attempt["status"], attempt["delta"], attempt["no_edits"]) == ("stopped", False, "changed")
    assert attempt["stop"]["code"] == "flow.no_edits_changed"
    # Which attempt produced it and which consumed it: two review rounds pass two patches
    # along the same pair of steps, and the list must tell them apart.
    assert row["flow"]["edges"] == [
        {"from_step": "code", "to_step": "review", "type": "diff", "digest": "d" * 64,
         "from_attempt": 1, "to_attempt": 1}]


def _stopped_flow(store, sid, ws, stop, **meta):
    store.begin(sid, task="pause", model="m/x", agent="build", workspace=ws)
    store.update_meta(sid, {"kind": "flow", "flow": {"name": "f", "steps": ["code"]},
                            "flow_state": "stopped", "status": "failed",
                            "state": session_state.finished(success=False), "flow_stop": stop,
                            **meta})
    directory = engine.flow_dir(store, sid)
    (directory / "receipts").mkdir(parents=True, exist_ok=True)
    engine._write_once(directory / "receipts" / "code-1.json", {
        "index": 0, "step": "code", "role": "coder", "attempt": 1, "session_id": None,
        "success": False, "inputs": [], "outputs": [], "status": "stopped", "stop": stop,
        "workspace_version_before": "v1", "workspace_version_after": "v1"})


def test_a_flow_on_a_resumable_pause_says_so_and_keeps_its_outcome(tmp_path):
    """The session row reports why a stopped flow is paused (`pause`), so the CLI JSON, the
    session page and the Overview agree; the recorded outcome and label are unchanged. An
    ordinary failed step is resumable too, but it is a failure, never a pause."""
    store = SessionStore()
    deadline = {"code": engine.DEADLINE_STOP, "step": "code", "message": "past its deadline"}
    failed = {"code": "flow.step_failed", "step": "code", "message": "it failed"}
    _stopped_flow(store, "paused-flow", str(tmp_path), deadline)
    _stopped_flow(store, "failed-flow", str(tmp_path), failed)
    _stopped_flow(store, "quota-flow", str(tmp_path), failed,
                  quota_recovery={"state": "waiting-for-quota", "reset_at": 1_900_000_000})
    rows = {row["session_id"]: row for row in read_model.sessions(store, limit=None)}
    paused = read_model.session(store, "paused-flow")
    assert rows["paused-flow"]["pause"] == paused["pause"] == {"kind": "deadline"}
    assert (paused["label"], paused["state"]["outcome"]) == ("failed", "failed")
    assert paused["flow"]["steps"][0]["attempts"][0]["pause"] == "deadline"
    assert rows["failed-flow"]["pause"] is None
    assert read_model.session(store, "failed-flow")["flow"]["steps"][0]["attempts"][0]["pause"] is None
    assert rows["quota-flow"]["pause"] == {"kind": "quota", "reset_at": 1_900_000_000,
                                           "resume": "automatic",
                                           "action": "resumes after the reset"}


def test_a_checked_flows_usage_limit_stop_reads_as_a_quota_pause(tmp_path):
    """A checked flow's Claude usage limit settles as `flow.step_failed` with cause
    `harness.limit_reached` (#834); the read model presents it as a quota pause that
    `flow resume` continues after the reset, never as a failure. Read side only: the
    recorded stop code and outcome are unchanged. A plain step failure stays a failure."""
    def limit_stop(limit):
        return {"code": "flow.step_failed", "step": "code", "message": "usage limit",
                "cause": {"code": "harness.limit_reached", "detail": "limit reached",
                          **({"limit": limit} if limit is not None else {})}}

    store = SessionStore()
    _stopped_flow(store, "limit-reset", str(tmp_path),
                  limit_stop({"resets_at": 1_900_000_000, "rate_limit_type": "five_hour"}))
    _stopped_flow(store, "limit-no-reset", str(tmp_path), limit_stop(None))
    _stopped_flow(store, "limit-bad-reset", str(tmp_path),
                  limit_stop({"resets_at": "soon", "rate_limit_type": "five hour!"}))
    _stopped_flow(store, "plain-failure", str(tmp_path),
                  {"code": "flow.step_failed", "step": "code", "message": "it failed",
                   "cause": {"code": "harness.exit", "detail": "exited 1"}})
    rows = {row["session_id"]: row for row in read_model.sessions(store, limit=None)}

    reset = read_model.session(store, "limit-reset")
    assert rows["limit-reset"]["pause"] == reset["pause"] == {
        "kind": "quota", "reset_at": 1_900_000_000, "rate_limit_type": "five_hour",
        "resume": "manual",
        "action": "run `garuda flow resume limit-reset` after 2030-03-17T17:46:40+00:00"}
    assert (reset["label"], reset["state"]["outcome"]) == ("failed", "failed")
    assert reset["flow"]["stop"]["code"] == "flow.step_failed"  # as recorded
    for sid in ("limit-no-reset", "limit-bad-reset"):  # an unvalidated reset is never shown
        assert rows[sid]["pause"] == {
            "kind": "quota", "resume": "manual",
            "action": f"run `garuda flow resume {sid}` after the limit resets"}
    assert rows["plain-failure"]["pause"] is None
    assert read_model.flow_pause(store.load_meta("plain-failure")) is None


def test_a_flow_totals_its_receipts_measures_like_flow_show(world):
    """The web's flow view and `flow show --json` carry one flow-level measure (#832): the
    shared read model totals the receipts exactly as the trajectory summary does."""
    from garuda.flows import measure
    from garuda.flows.trajectory import trajectory

    store, queue, ids = world
    directory = engine.flow_dir(store, ids["flow"])
    usage = {"source": "adapter_reported", "reports": 3, "first_context_used": 900,
             "peak_context_used": 4000, "context_size": 200000, "cost_usd": 0.0125,
             "cost_complete": True, "models": ["m-1"]}
    engine._write_once(directory / "receipts" / "code-2.json", {
        "index": 0, "step": "code", "role": "coder", "attempt": 2, "session_id": ids["done"],
        "success": True, "status": "done", "inputs": [], "outputs": [],
        "measure": {**measure.attempt(store, prompt="p" * 400, parts=None,
                                      session_ids=[ids["done"]], duration_ms=1500),
                    "turns": 3, "tool_calls": 7, "usage": usage}})

    total = read_model.session(store, ids["flow"], queue=queue)["flow"]["measure"]

    assert total == trajectory(store, ids["flow"])["summary"]["measure"]
    assert (total["attempts"], total["measured_attempts"]) == (3, 1)
    assert (total["turns"], total["tool_calls"], total["prompt_chars"]) == (3, 7, 400)
    assert (total["peak_context_used"], total["reported_cost_usd"]) == (4000, 0.0125)
    assert total["cost_complete"] is False  # two attempts recorded no measure: not complete


def test_session_detail_uses_the_authorized_bounded_artifact_projection(world):
    from garuda.core.artifact_read_model import project_session_artifacts
    from garuda.core.buffer import ToolOutputBuffer

    store, _queue, ids = world
    sid = ids["done"]
    meta = store.load_meta(sid)
    buffer = ToolOutputBuffer(sid, root=store.session_dir(sid) / "buffers")
    buffer.store("result", "complete", tool_name="bash")

    detail = read_model.session(store, sid)
    result_ref = next(ref for ref in detail["artifacts"]["references"]
                      if ref["owner"]["reference"] == "result")
    assert result_ref["owner"] == {
        "kind": "buffer", "reference": "result"
    }
    assert result_ref["availability"]["state"] == "available"
    with pytest.raises(ValueError, match="different project"):
        project_session_artifacts(
            store, sid, expected_project_id=meta["project_id"] + "-foreign"
        )


def test_pending_approvals_are_listed_and_redacted(world):
    store, queue, ids = world
    detail = read_model.session(store, ids["waiting"], queue=queue)
    (approval,) = detail["approvals"]
    assert approval["approval_id"] == "a1" and approval["family"] == "terminal"
    channel = FileApprovalChannel(store.session_dir(ids["waiting"]) / "approvals", ids["waiting"])
    channel.decide("a1", "allow", "test", None)
    assert read_model.session(store, ids["waiting"], queue=queue)["approvals"] == []


def test_an_unreadable_queue_is_visibly_unknown_not_an_error(world, tmp_path):
    store, _queue, ids = world
    broken = QueueStore(tmp_path / "broken-q")
    broken.root.mkdir(mode=0o700)
    (tmp_path / "broken-q" / "state.json").write_text("{nope")
    import os
    os.chmod(tmp_path / "broken-q" / "state.json", 0o600)
    row = _by_id(read_model.sessions(store, queue=broken))[ids["queued"]]
    assert row["queue"] == {"state": "unknown"}


# --- CLI and web render the same model ----------------------------------------------------


def _web(store, path):
    from tests.test_web_routes import body, call

    ctx = DashboardContext(port=8787, token="test-token-value", store=store)
    response = call(ctx, path)
    assert response.status == 200, response.body
    return body(response)


@pytest.mark.parametrize("flow_declaration", [
    "valid", [1], {"steps": 1}, {"steps": "code"},
    {"steps": [{}]}, {"steps": ["code", "code"]},
    "receipt-input", "receipt-output", "receipt-member", "receipt-no-edits", "receipt-container",
    "receipt-child-id", "receipt-member-id", "receipt-status",
])
def test_cli_json_and_the_web_api_expose_the_same_state(
    world, monkeypatch, capsys, flow_declaration,
):
    from tests.test_runtime_cli import _main

    store, _queue, ids = world
    from garuda.core.buffer import ToolOutputBuffer
    from garuda.core.failure_evidence import append_causal_record, causal_record

    directory = store.session_dir(ids["flow"])
    ToolOutputBuffer(ids["flow"], root=directory / "buffers").store("retained", "known bytes")
    assert append_causal_record(directory, causal_record(
        RuntimeError("retained failure"), phase="execution", code="execution.failed",
    ))
    receipt_fields = {"receipt-input": "inputs", "receipt-output": "outputs",
                      "receipt-member": "members", "receipt-no-edits": "no_edits"}
    receipt_bad = isinstance(flow_declaration, str) and flow_declaration.startswith("receipt-")
    if receipt_bad:
        path = directory / "flow/receipts/code-1.json"
        receipt = json.loads(path.read_text())
        if flow_declaration == "receipt-container":
            receipt = []
        elif flow_declaration == "receipt-child-id":
            receipt["session_id"] = {"invalid": "child"}
        elif flow_declaration == "receipt-member-id":
            receipt["members"] = [{"session_id": ["invalid-child"]}]
        elif flow_declaration == "receipt-status":
            receipt["status"] = []
        else:
            receipt[receipt_fields[flow_declaration]] = [None]
        path.unlink()
        path.write_text(json.dumps(receipt))
    elif flow_declaration != "valid":
        store.update_meta(ids["flow"], {"flow": flow_declaration})
    code, out = _main(monkeypatch, capsys, "sessions", "--json")
    assert code == 0
    cli = json.loads(out)["sessions"]
    web = _web(store, "/api/sessions")["sessions"]
    assert cli == json.loads(json.dumps(web))
    assert {r["session_id"] for r in cli} == set(ids.values())
    for key in ("state", "verification", "label", "crashed", "agent_digest", "queue", "kind"):
        assert [r[key] for r in cli] == [r[key] for r in web]

    code, out = _main(monkeypatch, capsys, "sessions", "show", ids["flow"], "--json")
    assert code == 0
    detail = json.loads(out)
    assert detail == json.loads(json.dumps(_web(store, f"/api/sessions/{ids['flow']}")))
    assert detail["flow"].get("coverage", {}).get("declarations", "complete") == (
        "complete" if flow_declaration == "valid" or receipt_bad else "unknown"
    )
    if receipt_bad:
        review = next(step for step in detail["flow"]["steps"] if step["id"] == "review")
        assert len(review["attempts"]) == 1
        assert detail["flow"]["coverage"].get("receipts", "complete") == "unknown"
    assert any(ref["owner"]["reference"] == "retained" for ref in detail["artifacts"]["references"])
    assert detail["failure_evidence"]["original_cause"]["value"]["code"] == "execution.failed"


def test_the_plain_table_shows_queue_position(world, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "sessions")
    assert code == 0 and "QUEUE" in out and "#1" in out and "crashed" in out


def test_the_cli_leaves_out_a_record_with_no_session_id(world, monkeypatch, capsys):
    """#1092: a meta.json of `{}` was listed as a row with a blank ID and a made-up
    `failed` state. It is now left out and counted like any damaged record."""
    from tests.test_runtime_cli import _main

    store, _queue, ids = world
    empty = store.root / "empty-meta"
    empty.mkdir()
    (empty / "meta.json").write_text("{}")
    code, out = _main(monkeypatch, capsys, "sessions", "--json")
    assert code == 0, out
    listed = json.loads(out)
    assert all(row["session_id"] for row in listed["sessions"])
    assert {row["session_id"] for row in listed["sessions"]} == set(ids.values())
    assert listed["unreadable_sessions"] == {"count": 1, "ids": ["empty-meta"]}

    monkeypatch.setattr(sys, "argv", ["garuda", "sessions"])
    with pytest.raises(SystemExit) as exited:
        main()
    captured = capsys.readouterr()
    assert exited.value.code == 0
    assert "1 session(s) could not be read and are not listed: empty-meta" in captured.err
    assert not any(line.startswith(" ") for line in captured.out.splitlines()[1:])


def test_the_cli_lists_around_a_damaged_record(world, monkeypatch, capsys):
    """`garuda sessions` crashed with a traceback (`metadata must be a mapping`, exit 1)
    on one meta.json that is not an object, while the dashboard listed the rest. It now
    leaves the record out and says how many it left out."""
    from tests.test_runtime_cli import _main

    store, _queue, ids = world
    bad = store.root / "damaged-record"
    bad.mkdir()
    (bad / "meta.json").write_text("[1, 2, 3]")
    code, out = _main(monkeypatch, capsys, "sessions", "--json")
    assert code == 0, out
    listed = json.loads(out)
    assert {row["session_id"] for row in listed["sessions"]} == set(ids.values())
    assert listed["unreadable_sessions"] == {"count": 1, "ids": ["damaged-record"]}

    monkeypatch.setattr(sys, "argv", ["garuda", "sessions"])
    with pytest.raises(SystemExit) as exited:
        main()
    captured = capsys.readouterr()
    assert exited.value.code == 0
    assert "Traceback" not in captured.err
    assert "1 session(s) could not be read and are not listed: damaged-record" in captured.err
    assert "damaged-record" not in captured.out and ids["done"][:8] in captured.out
    # A row the read model cannot build is left out the same way, not a crash.
    original = read_model.listed_row

    def broken(store_, meta, **kwargs):
        if meta.get("session_id") == ids["done"]:
            raise TypeError("a field of the wrong type")
        return original(store_, meta, **kwargs)

    monkeypatch.setattr(read_model, "listed_row", broken)
    code, out = _main(monkeypatch, capsys, "sessions", "--json")
    assert code == 0, out
    listed = json.loads(out)
    assert ids["done"] not in {row["session_id"] for row in listed["sessions"]}
    assert listed["unreadable_sessions"] == {"count": 2,
                                             "ids": sorted(["damaged-record", ids["done"]])}


# --- the live stream ---------------------------------------------------------------------------


def _append(path, *events, partial=None):
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")
        if partial:
            handle.write(partial)


def _frames(generator):
    out, buffer = [], b""
    for chunk in generator:
        buffer += chunk
    for block in buffer.decode().split("\n\n"):
        if block and not block.startswith(":"):
            out.append(dict(line.split(": ", 1) for line in block.splitlines()))
    return out


def test_a_reconnect_resumes_without_duplicated_or_skipped_events(world):
    store, _queue, ids = world
    sid = ids["done"]  # finished: the stream drains and ends
    path = store.events_path(sid)
    _append(path, *({"type": "t", "n": i} for i in range(5)))

    first = _frames(sse_frames(store, sid, 0, max_seconds=5, poll=0.01, sleep=lambda s: None))
    events = [f for f in first if f["event"] == "event"]
    assert [json.loads(f["data"])["n"] for f in events] == [0, 1, 2, 3, 4]
    assert first[-1]["event"] == "end"

    # The client drops after the third event and reconnects with that frame's id...
    resumed = _frames(sse_frames(store, sid, int(events[2]["id"]), max_seconds=5, poll=0.01,
                                 sleep=lambda s: None))
    assert [json.loads(f["data"])["n"] for f in resumed if f["event"] == "event"] == [3, 4]
    # ...and events appended meanwhile arrive once, after the ones already seen.
    _append(path, {"type": "t", "n": 5})
    later = _frames(sse_frames(store, sid, int(events[-1]["id"]), max_seconds=5, poll=0.01,
                               sleep=lambda s: None))
    assert [json.loads(f["data"])["n"] for f in later if f["event"] == "event"] == [5]


def test_a_torn_last_line_is_held_back_until_it_is_whole(world):
    store, _queue, ids = world
    sid = ids["done"]
    path = store.events_path(sid)
    _append(path, {"n": 1}, partial='{"n": ')
    frames = _frames(sse_frames(store, sid, 0, max_seconds=1, poll=0.01, sleep=lambda s: None,
                                clock=iter(range(0, 100, 1)).__next__))
    assert [json.loads(f["data"])["n"] for f in frames if f["event"] == "event"] == [1]
    with path.open("a") as handle:
        handle.write("2}\n")
    rest = _frames(sse_frames(store, sid, int(frames[0]["id"]), max_seconds=5, poll=0.01,
                              sleep=lambda s: None))
    assert [json.loads(f["data"])["n"] for f in rest if f["event"] == "event"] == [2]


def test_a_quiet_live_stream_sends_heartbeats_and_stops_at_its_limit(world):
    store, _queue, ids = world
    sid = ids["waiting"]  # still active: never "ends"
    ticks = iter(float(i) for i in range(0, 1000))
    chunks = list(sse_frames(store, sid, 0, max_seconds=40, poll=0.0, heartbeat=15,
                             sleep=lambda s: None, clock=lambda: next(ticks)))
    assert chunks and all(c.startswith(b":") for c in chunks)  # heartbeats only, then it stops


def test_the_stream_over_a_real_socket_resumes_with_last_event_id(world):
    from garuda.interfaces.web.http import bind

    store, _queue, ids = world
    sid = ids["done"]
    _append(store.events_path(sid), *({"n": i} for i in range(4)))
    ctx = DashboardContext(port=0, token=TOKEN, store=store)
    server, port = bind(ctx, 18790)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def fetch(last=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            headers = {"x-garuda-token": TOKEN, "Host": f"127.0.0.1:{port}"}
            if last is not None:
                headers["Last-Event-ID"] = str(last)
            conn.request("GET", f"/api/sessions/{sid}/stream", headers=headers)
            response = conn.getresponse()
            assert response.status == 200
            assert response.getheader("Content-Type").startswith("text/event-stream")
            text = response.read().decode()
            conn.close()
            return text

        text = fetch()
        ids_seen = [line[4:] for line in text.splitlines() if line.startswith("id: ")]
        assert text.count("event: event") == 4 and "event: end" in text
        again = fetch(ids_seen[1])
        assert again.count("event: event") == 2  # events 2 and 3 only

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", f"/api/sessions/{sid}/stream", headers={"Host": f"127.0.0.1:{port}"})
        refused = conn.getresponse()
        refused.read()
        assert refused.status == 401  # the same token gate as every API route
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_a_bad_resume_id_or_session_is_refused(world):
    from tests.test_web_routes import call

    store, _queue, ids = world
    ctx = DashboardContext(port=8787, token="test-token-value", store=store)
    assert call(ctx, f"/api/sessions/{ids['done']}/stream", query="last_event_id=abc").status == 400
    assert call(ctx, f"/api/sessions/{ids['done']}/stream", query="last_event_id=-5").status == 400
    assert call(ctx, "/api/sessions/does-not-exist/stream").status == 404


@pytest.mark.parametrize('damage', ['none', 'corrupt', 'symlink'])
def test_starter_projection_preserves_unknown_approval_evidence(world, tmp_path, damage):
    store, _queue, ids = world
    path = store.session_dir(ids['waiting']) / 'approvals' / 'a1.request.json'
    if damage == 'corrupt':
        path.write_text('{unfinished')
    elif damage == 'symlink':
        target = tmp_path / 'outside-approval.json'
        target.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(target)
    row = read_model.starter_result(store, ids['waiting'])
    assert row['coverage']['complete'] == (damage == 'none')
    if damage == 'none':
        assert row['approvals'][0]['approval_id'] == 'a1'
        assert row['next_action']['command'] == 'garuda approvals list ' + ids['waiting']
    else:
        assert row['approvals_evidence']['status'] == 'unknown'
        assert row['next_action']['id'] == 'inspect-records'


def test_starter_result_does_not_verify_from_missing_or_disagreeing_inline_receipts(world):
    store, _queue, ids = world
    sid = ids['done']
    state = session_state.finished(success=True)
    state['verification'] = {'status': 'passed', 'authority': 'user-request'}
    store.update_meta(sid, {'state': state})
    for receipt in (None, [], [{'run': 'false', 'authority': 'user-request', 'status': 'failed', 'exit_code': 1}],
                    [{'run': 'true', 'authority': 'user-request', 'status': 'passed', 'exit_code': 1, 'fingerprint': 'f' * 16}]):
        if receipt is not None:
            store.update_meta(sid, {'acceptance_receipts': receipt})
        row = read_model.starter_result(store, sid)
        assert row['state']['outcome'] == 'completed'
        assert row['verification']['status'] == 'unknown' and not row['coverage']['complete']
        assert row['next_action']['id'] == 'inspect-records'


def test_a_flow_starter_result_points_at_artifacts_not_a_stored_summary(world):
    """#661: a flow parent stores no final_message, so it must not claim a stored summary."""
    store, _queue, ids = world
    flow_sid = ids['flow']
    output = read_model.starter_result(store, flow_sid)['output']
    assert output == {'text': None, 'scope': 'artifacts', 'may_be_clipped': False,
                      'pointer': {'field': 'artifacts', 'command': f'garuda flow show {flow_sid}'}}
    # A stray final_message on the flow parent is never surfaced as its summary.
    store.update_meta(flow_sid, {'final_message': 'stray'})
    output = read_model.starter_result(store, flow_sid)['output']
    assert output['text'] is None and output['scope'] == 'artifacts'
    store.update_meta(flow_sid, {'outputs_withheld': True})
    output = read_model.starter_result(store, flow_sid)['output']
    assert output['text'] is None and output['scope'] == 'withheld' and 'pointer' not in output
    # A single session keeps its stored, possibly clipped summary.
    output = read_model.starter_result(store, ids['done'])['output']
    assert output == {'text': 'ok', 'scope': 'stored-summary', 'may_be_clipped': True}


# --- ownership, progress and reconciliation in one read-only projection (#376) -----------------


def _ownership(store, sid, queue):
    return read_model.session(store, sid, queue=queue)["ownership"]


def test_inspection_reports_ownership_without_writing_signalling_or_recovering(
    world, tmp_path, monkeypatch,
):
    import os

    from garuda.runtime import recovery
    from garuda.workspace.lease import LeaseStore

    store, queue, ids = world
    LeaseStore().acquire(tmp_path, ids["crashed"])
    roots = [store.root, queue.root, queue.capacity.root, LeaseStore().root]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
              for root in roots for p in root.rglob("*") if p.is_file()}
    signals = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: signals.append(sig))
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signals.append(sig))
    monkeypatch.setattr(recovery, "recover", lambda *a, **k: pytest.fail("inspection recovered"))

    for sid in ids.values():
        _ownership(store, sid, queue)
    after = {p: (p.read_bytes(), p.stat().st_mtime_ns)
             for root in roots for p in root.rglob("*") if p.is_file()}
    assert after == before
    assert set(signals) <= {0}  # liveness checks only; nothing is ever delivered


def test_a_dead_owner_is_eligible_only_through_the_existing_recover_path(world, tmp_path):
    from garuda.workspace.lease import LeaseStore

    store, queue, ids = world
    sid = ids["crashed"]
    view = _ownership(store, sid, queue)
    assert view["owner"]["liveness"] == "dead"
    assert view["reconciliation"]["status"] == "eligible"
    assert view["reconciliation"]["path"]["command"] == f"garuda runtime recover --session {sid}"
    assert view["reconciliation"]["performs_repair"] is False

    leases = LeaseStore()
    leases.acquire(tmp_path, sid)
    view = _ownership(store, sid, queue)
    assert [h["mode"] for h in view["workspace_leases"]["holders"]] == ["mutating"]
    assert view["reconciliation"]["status"] == "blocked"
    assert view["reconciliation"]["blockers"] == ["workspace_lease_retained"]
    assert view["reconciliation"]["path"] is None
    leases.release(tmp_path, sid)
    assert _ownership(store, sid, queue)["reconciliation"]["status"] == "eligible"


@pytest.mark.parametrize("owner, field", [
    ("lease", "workspace_leases"), ("capacity", "capacity"), ("misnamed-capacity", "capacity"),
])
def test_unreadable_ownership_records_make_reconciliation_unknown(world, owner, field):
    import json
    import os

    from garuda.workspace.lease import LeaseStore

    store, queue, ids = world
    root = LeaseStore().root if owner == "lease" else queue.capacity.root
    root.mkdir(parents=True, exist_ok=True)
    path = root / "corrupt.json"
    path.write_text(json.dumps({"version": 2, "key": "native", "slots": {}})
                    if owner == "misnamed-capacity" else "{nope")
    os.chmod(path, 0o600)
    view = _ownership(store, ids["crashed"], queue)
    assert view[field]["coverage"] == "unavailable"
    assert view["reconciliation"]["status"] == "unknown"
    assert view["reconciliation"]["path"] is None
    assert f"{field}_unreadable" in view["reconciliation"]["blockers"]


def test_waiting_reasons_keep_unknown_owners_unknown(world):
    store, queue, ids = world
    waiting = _ownership(store, ids["waiting"], queue)
    assert waiting["progress"]["waiting"] == [{"reason": "approval", "count": 1}]
    assert waiting["owner"]["liveness"] == "unknown"
    assert waiting["reconciliation"]["status"] == "unknown"
    assert waiting["reconciliation"]["blockers"] == ["owner_liveness_unknown"]
    queued = _ownership(store, ids["queued"], queue)
    assert queued["progress"]["waiting"] == [{"reason": "queue", "position": 1}]
    assert queued["queue"]["entry"]["state"] == "queued"
    assert queued["progress"]["budget"] == "unknown"
    done = _ownership(store, ids["done"], queue)
    assert done["reconciliation"]["status"] == "not_needed"
    assert done["progress"]["waiting"] == []


@pytest.mark.parametrize("quota_state, status, blockers", [
    ("waiting-for-quota", "owner_scheduled", []),
    ("uncertain", "blocked", ["quota_recovery_uncertain"]),
])
def test_quota_recovery_owns_its_continuation_and_uncertain_work_is_not_revivable(
    world, quota_state, status, blockers,
):
    store, queue, ids = world
    sid = ids["crashed"]
    store.update_meta(sid, {"quota_recovery": {"state": quota_state, "next_check": 123.0}})
    view = _ownership(store, sid, queue)
    assert view["owner"]["liveness"] == "dead"
    assert view["reconciliation"]["status"] == status
    assert view["reconciliation"]["blockers"] == blockers
    assert view["reconciliation"]["path"] == {"command": "garuda recovery status"}
    reasons = [w["reason"] for w in view["progress"]["waiting"]]
    assert reasons == (["quota"] if quota_state == "waiting-for-quota" else [])


def test_a_quarantined_claim_with_late_progress_stays_blocked(world, tmp_path, monkeypatch):
    from garuda.runtime.capacity import CapacityStore
    from garuda.runtime.queue import QueueError
    from tests.test_queue_crash_recovery import interrupt_publication

    store, _queue, ids = world
    sid = ids["crashed"]
    capacity = CapacityStore(tmp_path / "q-capacity")
    queue = QueueStore(tmp_path / "q", capacity=capacity, ceiling=lambda _: 1)
    queue.enqueue("u:native", sid, user="u", harness="native", session_id=sid,
                  config_digest="config-a")
    with monkeypatch.context() as patch:
        interrupt_publication(patch, queue, claimed=True, message="claim interrupted")
        with pytest.raises(QueueError):
            queue.try_claim("u:native", sid)
    # Progress recorded after the owner died is not evidence the owner is alive.
    store.update_meta(sid, {"task": "late progress"})
    fresh = QueueStore(queue.root, capacity=CapacityStore(capacity.root))
    view = _ownership(store, sid, fresh)
    assert view["owner"]["liveness"] == "dead"
    assert view["queue"]["entry"]["quarantined"] is True
    assert view["progress"]["operation"] == "claim"
    assert view["progress"]["waiting"] == [{"reason": "quarantine", "operation": "claim"}]
    assert [(s["key"], s["kind"]) for s in view["capacity"]["slots"]] == [("native", "queue")]
    assert view["reconciliation"]["status"] == "blocked"
    assert view["reconciliation"]["blockers"] == ["queue_claim_quarantined"]
    assert view["reconciliation"]["retained"] == ["queue_claim", "capacity_slot"]
    assert view["reconciliation"]["path"] is None
    assert _ownership(store, sid, QueueStore(queue.root, capacity=CapacityStore(capacity.root))) == view


def test_recorded_children_are_reported_as_recorded_not_probed(world):
    store, queue, ids = world
    sid = ids["crashed"]
    children = [{"session_id": sid, "runtime_id": "native", "pid": 2_000_000_001 + i,
                 "state": "live"} for i in range(40)]
    store.update_meta(sid, {"runtime_children": children, "resumed_from": ids["done"]})
    lineage = _ownership(store, sid, queue)["lineage"]
    assert lineage["resumed_from"] == ids["done"]
    assert lineage["children"]["coverage"] == "complete"
    assert lineage["children"]["omitted"] == 8
    assert {(c["state"], c["process"]) for c in lineage["children"]["entries"]} == {("live", "unknown")}
    store.update_meta(sid, {"runtime_children": "broken"})
    assert _ownership(store, sid, queue)["lineage"]["children"]["coverage"] == "unavailable"


@pytest.mark.parametrize("usage", [
    {"total_tokens": 100, "cost_usd": 0.01},
    {"total_tokens": 100},
], ids=["priced", "unpriced"])
async def test_session_spend_projects_a_real_run(repo, tmp_path, usage):
    from tests.test_spend_gate import _run_task

    store = SessionStore(tmp_path / "sessions")
    assert (await _run_task(store, repo, "spend", usage, max_run_tokens=1_000_000,
                            max_run_cost_usd=2)).success
    before = (store.session_dir("spend") / "meta.json").read_bytes()
    spend = read_model.session(store, "spend")["spend"]
    assert spend["state"] == "recorded" and spend["scope"] == "native_run_tree"
    assert spend["max_tokens"] == 1_000_000 and spend["max_cost_usd"] == 2
    assert spend["settled_tokens"] == 200 and spend["reserved_tokens"] == 0
    assert spend["inherited"] is None
    assert all(spend[k] == 0 for k in ("interrupted_calls", "unknown_outcome_calls", "refused",
                                       "unreported_failed_attempts", "estimated_token_calls"))
    if "cost_usd" in usage:
        assert spend["cost_usd"] == 0.02 and spend["settled_cost_usd"] == 0.02
        assert spend["cost_status"] == "reported" and spend["cost_unknown_calls"] == 0
    else:
        assert spend["cost_usd"] == "unknown" and spend["cost_status"] == "unknown"
        assert spend["cost_unknown_calls"] == 2
    assert (store.session_dir("spend") / "meta.json").read_bytes() == before


async def test_resumed_session_spend_keeps_unknown_prior_spend(repo, tmp_path):
    from tests.test_spend_gate import _run_task

    store = SessionStore(tmp_path / "sessions")
    usage = {"total_tokens": 100, "cost_usd": 0.01}
    assert (await _run_task(store, repo, "legacy", usage)).success
    assert (await _run_task(store, repo, "resumed", usage, resume="legacy",
                            max_run_tokens=1_000_000)).success
    spend = read_model.session(store, "resumed")["spend"]
    assert spend["prior_spend_unknown"] is True
    assert spend["cost_usd"] == "unknown" and spend["settled_cost_usd"] == 0.02
    assert spend["cost_unknown_calls"] == 1
    assert spend["inherited"] == {"source": "unavailable", "inherited_tokens": None,
                                   "inherited_cost_usd": None}


def test_legacy_session_has_no_spend_snapshot(world):
    store, _, ids = world
    assert read_model.session(store, ids["done"])["spend"] is None


@pytest.mark.parametrize("older", [False, True], ids=["pre-457", "earliest"])
@pytest.mark.parametrize("evidence, status", [
    ({}, "reported"),
    ({"cost_unknown_calls": 1}, "unknown"),
    ({"prior_spend_unknown": True}, "unknown"),
    ({"interrupted_calls": 1}, "unknown"),
])
def test_legacy_spend_counters_default_to_zero(world, older, evidence, status):
    store, _, ids = world
    snapshot = {"max_tokens": 1000, "max_cost_usd": None,
                "settled_tokens": 80, "settled_cost_usd": 0.03, "cost_unknown_calls": 0,
                "prior_spend_unknown": False}
    if not older:
        snapshot.update(reserved_tokens=0, interrupted_calls=0, estimated_token_calls=0, refused=0)
    snapshot.update(evidence)
    store.update_meta(ids["done"], {"spend_gate": snapshot})
    before = (store.session_dir(ids["done"]) / "meta.json").read_bytes()

    spend = read_model.session(store, ids["done"])["spend"]
    assert spend["state"] == "recorded"
    assert spend["settled_tokens"] == 80 and spend["settled_cost_usd"] == 0.03
    assert all(spend[k] == 0 for k in ("reserved_calls", "unknown_outcome_calls",
                                      "unreported_failed_attempts", "reserved_tokens",
                                      "estimated_token_calls", "refused"))
    assert spend["interrupted_calls"] == evidence.get("interrupted_calls", 0)
    assert spend["cost_status"] == status
    assert spend["cost_usd"] == (0.03 if status == "reported" else "unknown")
    assert (store.session_dir(ids["done"]) / "meta.json").read_bytes() == before


@pytest.mark.parametrize("missing", ["settled_tokens", "settled_cost_usd", "cost_unknown_calls"])
def test_spend_missing_required_field_is_unreadable(world, missing):
    from garuda.core.spend import SpendGate

    store, _, ids = world
    snapshot = SpendGate(max_tokens=1000).snapshot()
    del snapshot[missing]
    store.update_meta(ids["done"], {"spend_gate": snapshot})
    assert read_model.session(store, ids["done"])["spend"] == {"state": "unreadable"}


@pytest.mark.parametrize("bad", [None, [], {}, {"settled_tokens": True},
    {"settled_cost_usd": float("nan")}, {"settled_cost_usd": float("inf")},
    {"reserved_tokens": -1}, {"reserved_calls": -1}, {"reserved_calls": True},
    {"reserved_calls": "1"},
    {"max_tokens": "1000"}, {"max_cost_usd": False},
    {"cost_unknown_calls": 1.5}, {"prior_spend_unknown": "false"},
    {"unreported_failed_attempts": None}])
def test_malformed_session_spend_is_explicitly_unreadable(world, bad):
    from garuda.core.spend import SpendGate

    store, _, ids = world
    snapshot = SpendGate(max_tokens=1000).snapshot()
    if isinstance(bad, dict) and bad:
        snapshot.update(bad)
    else:
        snapshot = bad
    store.update_meta(ids["done"], {"spend_gate": snapshot})
    assert read_model.session(store, ids["done"])["spend"] == {"state": "unreadable"}


@pytest.mark.parametrize("inherited", [[], {"source": []}, {"source": "spend_gate"},
    {"source": "unavailable", "inherited_tokens": 0},
    {"source": "unavailable", "inherited_cost_unknown_calls": "unknown"}])
def test_malformed_spend_inheritance_is_unreadable(world, inherited):
    from garuda.core.spend import SpendGate

    store, _, ids = world
    store.update_meta(ids["done"], {"spend_gate": SpendGate(max_tokens=1000).snapshot(),
                                   "spend_inherited": inherited})
    assert read_model.session(store, ids["done"])["spend"] == {"state": "unreadable"}


async def test_admission_checkpoint_spend_stays_unknown_after_crash(world):
    from garuda.core.spend import SpendGate

    store, _, ids = world
    sid = ids["crashed"]
    gate = SpendGate(max_tokens=10000, checkpoint=lambda snapshot: store.update_meta(
        sid, {"spend_gate": snapshot}))
    reservation = await gate.admit("controller", estimate_tokens=100)
    await gate.settle(reservation, {"total_tokens": 80, "cost_usd": 0.5})
    await gate.admit("controller", estimate_tokens=5000)
    before = (store.session_dir(sid) / "meta.json").read_bytes()

    row = read_model.session(store, sid)
    assert row["crashed"] is True
    spend = row["spend"]
    assert spend["reserved_calls"] == 1 and spend["reserved_tokens"] == 5000
    assert spend["cost_unknown_calls"] == 0 and spend["prior_spend_unknown"] is False
    assert spend["cost_status"] == "unknown" and spend["cost_usd"] == "unknown"
    assert spend["settled_cost_usd"] == 0.5
    assert (store.session_dir(sid) / "meta.json").read_bytes() == before


@pytest.mark.parametrize("snapshot_updates, inherited", [
    ({"interrupted_calls": 1}, None),
    ({"unknown_outcome_calls": 1}, None),
    ({"unreported_failed_attempts": 1}, None),
    ({}, {"source": "unavailable", "inherited_tokens": None, "inherited_cost_usd": None}),
    ({}, {"source": "spend_gate", "inherited_tokens": 100, "inherited_cost_usd": 0.2,
          "inherited_cost_unknown_calls": 1}),
], ids=["interrupted", "unknown-outcome", "unreported-attempt", "unavailable", "inherited-unknown"])
def test_contradictory_spend_counters_keep_cost_unknown(world, snapshot_updates, inherited):
    from garuda.core.spend import SpendGate

    store, _, ids = world
    snapshot = SpendGate(max_tokens=10000, settled_cost_usd=0.5).snapshot()
    snapshot.update(snapshot_updates)
    meta = {"spend_gate": snapshot}
    if inherited is not None:
        meta["spend_inherited"] = inherited
    store.update_meta(ids["done"], meta)

    spend = read_model.session(store, ids["done"])["spend"]
    assert spend["cost_unknown_calls"] == 0 and spend["prior_spend_unknown"] is False
    assert spend["cost_status"] == "unknown" and spend["cost_usd"] == "unknown"
    assert spend["settled_cost_usd"] == 0.5


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_sessions_show_spend(world, capsys, tmp_path, as_json):
    from garuda.core.spend import SpendGate
    from garuda.interfaces.main import build_parser, run_sessions

    store, _, ids = world
    gate = SpendGate(max_tokens=1000, max_cost_usd=2)
    inherited = gate.inherit(None)
    store.update_meta(ids["done"], {"spend_gate": gate.snapshot(), "spend_inherited": inherited})
    argv = ["sessions", "show", ids["done"], "--workspace", str(tmp_path)]
    if as_json:
        argv.append("--json")
    assert run_sessions(build_parser().parse_args(argv)) == 0
    out = capsys.readouterr().out
    if as_json:
        spend = json.loads(out)["spend"]
        assert spend["scope"] == "native_run_tree" and spend["max_tokens"] == 1000
        assert spend["cost_usd"] == "unknown" and spend["inherited"]["source"] == "unavailable"
    else:
        assert "Spend: native_run_tree" in out
        assert "tokens=1000, USD=2" in out and "settled tokens: 0" in out
        assert "cost: unknown; known settled USD (lower bound): 0" in out
        assert "inherited: unavailable; tokens: unknown" in out


@pytest.mark.parametrize("kind", ["priced", "unpriced", "inherited_unknown", "checkpoint"])
async def test_recorded_spend_projection(world, kind):
    from garuda.core.spend import SpendGate

    store, _, ids = world
    sid = ids["done"]
    gate = SpendGate(max_tokens=1000, max_cost_usd=2)
    inherited = None
    if kind == "inherited_unknown":
        inherited = gate.inherit(None)
    reservation = await gate.admit("controller", estimate_tokens=100)
    await gate.settle(reservation, {"total_tokens": 80, "cost_usd": 0.03})
    if kind == "unpriced":
        reservation = await gate.admit("controller", estimate_tokens=100)
        await gate.settle(reservation, {"total_tokens": 20})
    if kind == "checkpoint":
        await gate.admit("controller", estimate_tokens=60)
        continued = SpendGate(max_tokens=1000)
        inherited = continued.inherit(gate.snapshot())
        gate = continued
    meta = {"spend_gate": gate.snapshot()}
    if inherited is not None:
        meta["spend_inherited"] = inherited
    store.update_meta(sid, meta)
    before = (store.session_dir(sid) / "meta.json").read_bytes()
    spend = read_model.session(store, sid)["spend"]
    assert (store.session_dir(sid) / "meta.json").read_bytes() == before
    assert spend["scope"] == "native_run_tree" and spend["max_tokens"] == 1000
    assert spend["reserved_tokens"] == 0 and spend["reserved_calls"] == 0
    assert spend["settled_tokens"] == {"priced": 80, "unpriced": 100,
                                        "inherited_unknown": 80, "checkpoint": 140}[kind]
    assert spend["settled_cost_usd"] == 0.03
    assert spend["cost_usd"] == (0.03 if kind == "priced" else "unknown")
    assert spend["cost_unknown_calls"] == (0 if kind == "priced" else 1)
    assert spend["prior_spend_unknown"] is (kind == "inherited_unknown")
    if kind == "checkpoint":
        assert spend["inherited"]["source"] == "spend_checkpoint"
        assert spend["inherited"]["inherited_tokens"] == 140
        assert spend["interrupted_calls"] == 1 and spend["estimated_token_calls"] == 1
    elif kind == "inherited_unknown":
        assert spend["inherited"]["source"] == "unavailable"
        assert spend["inherited"]["inherited_tokens"] is None
    else:
        assert spend["inherited"] is None
