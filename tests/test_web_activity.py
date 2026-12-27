"""``GET /api/activity``: one list over every session (#1273).

The guarantees: old runs without an outcome never bury recent work and are never dropped
silently; a search, a filter and paging reach every session; the row, the filter and the
counts say one status; and a run is called working only while it is.
"""

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from garuda.core.sessions import SessionStore
from garuda.interfaces.web import activity
from garuda.interfaces.web.routes import DashboardContext, dispatch
from garuda.interfaces.web.security import TOKEN_HEADER
from garuda.interfaces.web.session_index import CachedSessionStore
from garuda.interfaces.web.wire import Request
from garuda.runtime import session_state
from garuda.types import AgentResult
from tests.planted_bugs import Fault, assert_catches

PORT, TOKEN = 8787, "test-token-value"
DEAD = {"pid": 2_000_000_000, "identity": "gone", "pgid": 1, "epoch": "e"}


def get(store, query="", *, expect=200):
    from urllib.parse import parse_qs

    ctx = DashboardContext(port=PORT, token=TOKEN, store=store)
    response = dispatch(Request(method="GET", path="/api/activity", query=parse_qs(query),
                                headers={"host": f"127.0.0.1:{PORT}", TOKEN_HEADER: TOKEN}), ctx)
    assert response.status == expect, response.body
    return json.loads(response.body)


def run(store, sid, *, hours=0.0, model="m/x", agent="build", state=None, task="routine work", **meta):
    """A session last written ``hours`` ago; without ``state``, one that completed."""
    store.begin(sid, task=task, model=model, agent=agent, workspace="/tmp", name=sid)
    if state is None:
        store.finish(sid, AgentResult(success=True, final_message="ok", messages=[], turns=1, metadata={}))
    else:
        store.update_meta(sid, {"state": state})
    stamp = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    store.update_meta(sid, {**meta, "updated_at": stamp})


def ids(page):
    return [row["session_id"] for row in page["rows"]]


def crash(store, sid, **kwargs):
    run(store, sid, state=session_state.started(DEAD), **kwargs)


def _old_crashes_are_folded_and_counted(root):
    store = CachedSessionStore(root=root / "sessions")
    run(store, "done", hours=200)
    crash(store, "crashed-today", hours=1)
    for i in range(12):
        crash(store, f"crashed-old-{i:02d}", hours=48 + i)
    page = get(store, "limit=5")
    assert ids(page) == ["crashed-today", "done"], ids(page)
    assert page["folded"]["stopped"] == 12, "the folded runs were not counted"
    # Asked for, or searched for, every one of them is there.
    assert get(store, "status=crashed")["matched"] == 13, "the status filter hid folded runs"
    assert get(store, "fold=0")["matched"] == 14
    assert get(store, "q=crashed-old-07")["matched"] == 1, "a search did not reach a folded run"


@pytest.mark.parametrize("fault", [
    Fault("nothing is folded", lambda mp: mp.setattr(activity, "STOPPED", ()), r"crashed-old-00"),
    Fault("everything stopped is folded", lambda mp: mp.setattr(activity, "FOLD_AFTER_SECONDS", 0.0),
          r"\['done'\]"),
], ids=lambda f: f.name)
def test_old_crashes_do_not_bury_recent_work_and_are_counted(tmp_path, fault):
    assert_catches(_old_crashes_are_folded_and_counted, fault, tmp_path)


def test_a_finished_or_failed_run_is_never_folded(tmp_path):
    store = SessionStore(root=tmp_path / "sessions")
    run(store, "done", hours=5000)
    run(store, "failed", hours=5001, state=session_state.finished(success=False))
    run(store, "stopped", hours=5002, state=session_state.interrupted(cancelled=True))
    assert ids(get(store)) == ["done", "failed", "stopped"]


def test_work_going_on_now_comes_first(tmp_path):
    store = SessionStore(root=tmp_path / "sessions")
    run(store, "working", hours=5, state=session_state.started(), kind="flow",
        flow={"name": "review-loop", "steps": []})
    run(store, "new", hours=0)
    page = get(store)
    assert ids(page) == ["working", "new"]
    assert page["rows"][0]["activity"]["status"] == "working"


def test_a_steps_session_is_listed_inside_its_flow_until_asked_for(tmp_path):
    store = SessionStore(root=tmp_path / "sessions")
    run(store, "the-flow", model="flow", agent="flow:pair", kind="flow", flow={"name": "pair", "steps": ["code"]})
    link = {"step": "code", "attempt": 1}
    run(store, "step", model="acp:codex/gpt-x", flow_step={**link, "flow_session": "the-flow"})
    run(store, "orphan", flow_step={**link, "flow_session": "deleted-flow"})
    page = get(store)
    assert sorted(ids(page)) == ["orphan", "the-flow"] and page["folded"]["steps"] == 1
    assert "step" in ids(get(store, "steps=1")) and ids(get(store, "q=step")) == ["step"]
    # The flow answers to its steps' models, and its name also finds its steps.
    assert ids(get(store, "model=gpt-x")) == ["the-flow"]
    assert sorted(ids(get(store, "flow=pair&steps=1"))) == ["step", "the-flow"]
    assert page["flows"] == [{"name": "pair", "count": 1}]


def test_a_flow_whose_step_asks_the_user_needs_the_user(tmp_path):
    """The step is inside its flow, so only the flow's row can say that someone must answer."""
    store = SessionStore(root=tmp_path / "sessions")
    working = {**session_state.started(DEAD), "owner": None}
    run(store, "flow", kind="flow", state=working)
    run(store, "other", kind="flow", state=working)
    run(store, "step", state={**working, "work": "waiting"},
        flow_step={"flow_session": "flow", "step": "check", "attempt": 1})
    page = get(store)
    assert {r["session_id"]: r["activity"]["status"] for r in page["rows"]} == {
        "flow": "waiting", "other": "working"}
    assert page["counts"] == {"waiting": 1, "working": 1}
    assert ids(get(store, "status=waiting")) == ["flow"]


def test_a_flows_own_page_names_the_step_that_asks(tmp_path):
    """The request is in the step's files; the flow's page must not say it is just working."""
    from types import SimpleNamespace

    from garuda.acp.approval_channel import FileApprovalChannel
    from garuda.acp.broker import ApprovalRequest
    from garuda.interfaces.web.operation_approvals import add_step_questions

    store = SessionStore(root=tmp_path / "sessions")
    working = session_state.started()
    ctx = SimpleNamespace(store=store)

    def step(sid, flow, **state):
        run(store, sid, state={**working, **state}, flow_step={"flow_session": flow, "step": sid, "attempt": 1})

    def asking(flow="flow"):
        return add_step_questions(ctx, {"session_id": flow, "kind": "flow", "state": working}).get("steps_asking")

    def ask(sid, expires_in):
        FileApprovalChannel(store.session_dir(sid) / "approvals", sid).publish(
            ApprovalRequest("a1", "bash(make)", "terminal", "codex", sid), ceiling="smart",
            expires_at=time.time() + expires_in)

    run(store, "flow", kind="flow", state=working)
    step("build", "flow")
    step("elsewhere", "other-flow")
    ask("elsewhere", 600)
    assert asking() is None  # the row is then exactly the command line's
    ask("build", 600)
    step("parked", "flow", work="waiting")
    assert sorted(asking(), key=lambda s: s["step"]) == [
        {"session_id": "build", "step": "build", "live": 1}, {"session_id": "parked", "step": "parked", "live": 0}]
    done = {"session_id": "flow", "kind": "flow", "state": {"work": "done"}}
    assert add_step_questions(ctx, done) == done


def test_the_status_filter_means_what_it_means_on_runs(tmp_path):
    store = SessionStore(root=tmp_path / "sessions")
    crash(store, "crashed")
    run(store, "paused", state=session_state.finished(success=False), kind="flow",
        flow={"name": "pair", "steps": []}, flow_stop={"code": "flow.quota_wait", "step": "code"})
    run(store, "failed", state=session_state.finished(success=False))
    assert ids(get(store, "status=no_outcome")) == ["crashed"]
    assert sorted(ids(get(store, "status=failed"))) == ["failed", "paused"]
    assert ids(get(store, "status=paused")) == ["paused"]
    assert get(store)["counts"] == {"crashed": 1, "paused": 1, "failed": 1}


def test_every_session_is_reached_by_paging_and_none_twice(tmp_path):
    store = CachedSessionStore(root=tmp_path / "sessions")
    for i in range(23):
        run(store, f"s-{i:02d}", hours=i)
    seen, offset = [], 0
    while offset is not None:
        page = get(store, f"limit=10&offset={offset}")
        seen += ids(page)
        offset = page["next_offset"]
    assert seen == [f"s-{i:02d}" for i in range(23)]


def test_a_dead_owner_is_probed_once_and_a_resumed_run_again(tmp_path, monkeypatch):
    """Kept only while the record is unchanged: resuming a crashed run rewrites it."""
    store = CachedSessionStore(root=tmp_path / "sessions")
    crash(store, "s")
    probes = []
    real = activity._status_now
    monkeypatch.setattr(activity, "_status_now", lambda *a: probes.append(1) or real(*a))
    for _ in range(3):
        assert get(store)["rows"][0]["activity"]["status"] == "crashed"
    assert len(probes) == 1
    store.update_meta("s", {"state": session_state.started(), "kind": "flow"})
    assert get(store)["rows"][0]["activity"]["status"] == "working"


def test_a_damaged_record_is_counted_and_the_rest_still_listed(tmp_path):
    store = SessionStore(root=tmp_path / "sessions")
    run(store, "good")
    run(store, "odd", flow=["not", "a", "flow"], updated_at=7)
    (tmp_path / "sessions" / "bad").mkdir()
    (tmp_path / "sessions" / "bad" / "meta.json").write_text("{")
    page = get(store)
    assert "good" in ids(page) and page["unreadable_sessions"]["count"] >= 1


@pytest.mark.parametrize("query", ["offset=-1", "limit=x", "status=busy"])
def test_a_bad_query_is_refused(tmp_path, query):
    get(SessionStore(root=tmp_path / "sessions"), query, expect=400)


def test_two_lists_do_not_evict_each_others_summaries(tmp_path):
    """/api/sessions and /api/activity summarize the same records differently."""
    store = CachedSessionStore(root=tmp_path / "sessions")
    run(store, "s", hours=1)
    calls = []

    def first(meta):
        calls.append("first")
        return meta["name"]

    def second(meta):
        calls.append("second")
        return meta["task"]

    for _ in range(3):
        store.summaries(first, unreadable=[])
        store.summaries(second, unreadable=[])
    assert calls == ["first", "second"]
