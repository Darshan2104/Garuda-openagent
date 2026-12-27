"""Home (#1269): today's figures, the rows it lists, and what the page says about them.

The server half reads real session records and a real usage ledger; the page half runs the
shipped script in Node. What only a browser can get wrong (focus, movement, clicking through)
is in ``tests/browser/check_home.py``.
"""

from __future__ import annotations

import json
import time

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import delegate, engine
from garuda.interfaces.web import today as today_module
from garuda.interfaces.web.orchestrate import task_states
from garuda.interfaces.web.overview import overview
from garuda.interfaces.web.routes import DashboardContext, dispatch
from garuda.interfaces.web.security import TOKEN_HEADER
from garuda.interfaces.web.today import today, valid_since
from garuda.interfaces.web.wire import Request
from garuda.observability import ledger
from garuda.runtime import session_state
from garuda.types import AgentResult
from tests.planted_bugs import Fault, assert_catches
from tests.test_web_dashboard_ui import run_node

NOW = 1_798_300_000.0
SINCE = NOW - 6 * 3600


def _iso(moment: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


def _run(sid, *, ended=NOW - 600, harness=None, outcome="completed", active=False, **extra) -> dict:
    state = session_state.started() if active else session_state.finished(success=outcome == "completed")
    segments = [{"runtime_id": harness, "segment_id": "s"}] if harness else []
    return {"session_id": sid, "updated_at": _iso(ended), "state": state,
            "status": "running" if active else outcome, "runtime_segments": segments, **extra}


def _record(kind, sid, at=NOW - 600, **fields) -> dict:
    return {"version": ledger.VERSION, "kind": kind, "key": f"{kind}-{sid}-{at}", "time": at,
            "session_id": sid, "root_id": sid, **fields}


def _native(sid, at=NOW - 600, *, tokens=100, cost=None) -> dict:
    return _record(ledger.NATIVE, sid, at, calls=1, total_tokens=tokens, input_tokens=tokens, cost_usd=cost)


# --- the day ---------------------------------------------------------------------------------------


def test_since_is_a_moment_of_today_or_refused():
    assert valid_since(str(SINCE), NOW) == SINCE
    assert valid_since(str(NOW - 25 * 3600), NOW) is not None  # the long day of a clock change
    for text in (None, "", "today", "nan", "inf", "-inf", "0", str(NOW - 28 * 3600), str(NOW + 3600)):
        assert valid_since(text, NOW) is None, text


def test_only_what_ended_since_the_readers_midnight_counts():
    metas = [_run("a"), _run("b", outcome="failed"), _run("late", ended=SINCE + 1),
             _run("yesterday", ended=SINCE - 1), _run("open", active=True), _run("torn", updated_at="?")]
    records = [_native("a"), _native("yesterday", SINCE - 1, tokens=5000)]
    out = today(metas, records, SINCE, NOW)
    assert out["finished"] == {"total": 3, "completed": 2, "failed": 1, "other": 0}
    assert out["tokens"] == {"state": "known", "total": 100, "unknown_calls": 0}


def test_a_flow_is_one_run_and_a_pause_is_not_an_end():
    paused = _run("paused", outcome="failed", kind="flow", flow={"name": "f", "steps": ["build"]},
                  flow_state="stopped", flow_stop={"code": engine.DEADLINE_STOP, "step": "build"})
    metas = [_run("flow"), _run("step", flow_step={"flow_session": "flow", "step": "build"}),
             _run("asked", origin="consult"), paused]
    assert today(metas, [], SINCE, NOW)["finished"]["total"] == 1


# --- partial figures -----------------------------------------------------------------------------------


def test_nothing_recorded_is_none_and_never_zero():
    out = today([], [], SINCE, NOW)
    assert out["tokens"] == {"state": "none", "total": None, "unknown_calls": 0}
    assert out["reported_cost"]["known_usd"] is None and out["cost"]["known_usd"] is None


def test_a_call_that_reported_no_tokens_makes_the_sum_partial_or_unknown():
    silent = {**_native("b"), "total_tokens": None, "input_tokens": None}
    assert today([], [_native("a"), silent], SINCE, NOW)["tokens"] == {
        "state": "partial", "total": 100, "unknown_calls": 1}
    assert today([], [silent], SINCE, NOW)["tokens"] == {"state": "unknown", "total": None, "unknown_calls": 1}


def test_a_harness_that_left_no_record_is_named_and_an_open_run_is_counted():
    metas = [_run("c1", harness="codex"), _run("c2", harness="codex"), _run("k", harness="claude"),
             _run("open", harness="claude", active=True), _run("mine")]
    snapshot = _record(ledger.SNAPSHOT, "k", harness="claude", cost_usd=0.5, segment="s", cumulative=True)
    out = today(metas, [snapshot, _native("mine")], SINCE, NOW)
    assert out["no_tokens"] == [{"harness": "claude", "sessions": 1}, {"harness": "codex", "sessions": 2}]
    assert out["no_cost"] == [{"harness": "codex", "sessions": 2}]
    assert out["still_open"] == 1


def _reported_stays_apart(_root) -> None:
    snapshot = _record(ledger.SNAPSHOT, "k", harness="claude", cost_usd=0.5, segment="s", cumulative=True)
    records = [_native("mine", cost=0.25), snapshot]
    out = today_module.today([_run("k", harness="claude"), _run("mine")], records, SINCE, NOW)
    metered, reported = out["cost"]["known_usd"], out["reported_cost"]["known_usd"]
    assert metered == 0.25, f"metered cost holds the harness's estimate: {metered}"
    assert reported == 0.5


def test_a_harness_estimate_is_never_added_to_the_metered_cost(tmp_path):
    from garuda.core import usage_stats

    def plant(mp):
        real = usage_stats.measure
        mp.setattr(usage_stats, "measure", lambda records: {
            **real(records), "cost": {**real(records)["cost"], "known_usd": 0.75}})

    _reported_stays_apart(tmp_path)
    assert_catches(_reported_stays_apart, Fault("costs added", plant, "metered cost holds"), tmp_path / "planted")


def test_yesterday_never_leaks_into_today(tmp_path):
    def scenario(_root):
        out = today_module.today([_run("old", ended=SINCE - 60)], [_native("old", SINCE - 60)],
                                 valid_since(str(SINCE), NOW), NOW)
        assert out["finished"]["total"] == 0 and out["tokens"]["total"] is None, f"yesterday counted: {out}"

    def plant(mp):
        real = today_module.today
        mp.setattr(today_module, "today", lambda metas, records, since, now: real(metas, records, since - 86400, now))

    assert_catches(scenario, Fault("rolling day", plant, "yesterday counted"), tmp_path)


# --- the route ------------------------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    return SessionStore(root=tmp_path / "sessions")


def _get(store, path, query=None, token="t"):
    return dispatch(Request(method="GET", path=path, query=query or {},
                            headers={"host": "127.0.0.1:8787", TOKEN_HEADER: token}),
                    DashboardContext(port=8787, token="t", store=store))


def test_the_route_reads_and_writes_nothing(store):
    store.begin("done", task="t", model="m/x", agent="build", workspace="/tmp")
    store.finish("done", AgentResult(success=True, final_message="ok", messages=[], turns=1, metadata={}))
    before = {p: p.stat().st_mtime_ns for p in store.root.rglob("*")}
    response = _get(store, "/api/today", {"since": [str(time.time() - 3600)]})
    assert response.status == 200
    body = json.loads(response.body)
    assert body["finished"]["total"] == 1 and body["unreadable_sessions"]["count"] == 0
    assert {p: p.stat().st_mtime_ns for p in store.root.rglob("*")} == before
    assert _get(store, "/api/today").status == 400
    assert _get(store, "/api/today", {"since": ["0"]}).status == 400
    assert _get(store, "/api/today", {"since": [str(time.time())]}, token="wrong").status in (401, 403)


def test_a_session_begun_over_a_month_ago_counts_only_what_it_cost_today(store):
    """Its report from before the 31 days Home reads still keeps the old cost out."""
    now = time.time()
    rows = [{"version": 1, "kind": ledger.SNAPSHOT, "key": f"k{days}", "time": now - days * 86400 - 60,
             "session_id": "old", "harness": "claude", "adapter": "claude", "adapter_version": "1",
             "segment": "claude:1:n", "cumulative": True, "cost_usd": cost}
            for days, cost in ((40, 5.00), (0, 5.70))]
    ledger.Ledger().append_many(rows)
    body = json.loads(_get(store, "/api/today", {"since": [str(now - 3600)]}).body)
    assert round(body["reported_cost"]["known_usd"], 8) == 0.70


# --- the overview's additions ------------------------------------------------------------------------------------


def _flow(store, sid, steps, *, done=(), now=None, **meta):
    store.begin(sid, task="t", model="flow", agent="flow", workspace="/tmp")
    store.update_meta(sid, {"kind": "flow", "flow": {"name": "f", "steps": list(steps)}, **meta})
    directory = engine.flow_dir(store, sid)
    (directory / "receipts").mkdir(parents=True)
    for step in done:
        engine._write_once(directory / "receipts" / f"{step}-1.json", {
            "index": steps.index(step), "step": step, "role": "coder", "attempt": 1, "session_id": None,
            "success": True, "status": "done", "inputs": [], "outputs": []})
    if now:
        engine._append(directory / engine.JOURNAL, {"event": "intent", "index": steps.index(now), "step": now,
                                                    "attempt": 1, "at": _iso(time.time())})
    return directory


def test_a_running_flows_steps_carry_their_state(store):
    _flow(store, "f", ["plan", "build", "ship"], done=("plan",), now="build", flow_state="running",
          state=session_state.started())
    (row,) = overview(store)["running"]["items"]
    assert row["flow"]["steps"] == [{"id": "plan", "state": "completed", "tasks": []},
                                    {"id": "build", "state": "running", "tasks": []},
                                    {"id": "ship", "state": "queued", "tasks": []}]


def test_a_usage_limit_pauses_the_step_it_stopped_even_without_a_receipt(store):
    _flow(store, "f", ["plan", "build"], done=("plan",), flow_state="stopped", status="failed",
          state=session_state.finished(success=False),
          flow_stop={"code": "flow.quota_wait", "step": "build", "message": "limit"})
    (row,) = overview(store)["attention"]["paused"]["items"]
    assert [s["state"] for s in row["flow"]["steps"]] == ["completed", "paused"]
    assert "resume_check" not in row  # started in a terminal: the dashboard cannot resume it


def test_finished_lists_runs_and_not_their_parts(store):
    for sid, extra in (("run", {}), ("step", {"flow_step": {"flow_session": "flow", "step": "x", "attempt": 1}}),
                       ("asked", {"origin": "consult"})):
        store.begin(sid, task="t", model="m/x", agent="build", workspace="/tmp")
        store.finish(sid, AgentResult(success=True, final_message="ok", messages=[], turns=1, metadata={}))
        store.update_meta(sid, extra)
    out = overview(store)
    assert [r["session_id"] for r in out["finished"]] == ["run"]
    assert len(out["recent"]) == 3  # the older field keeps its meaning


def test_an_orchestrate_steps_tasks_have_the_states_its_page_shows(tmp_path):
    def task(name):
        return {"id": name, "agent": "coder", "task": "t", "files": [name]}

    path = delegate.progress_path(tmp_path, "build", 1)
    path.parent.mkdir(parents=True)
    rows = [{"event": "start", "attempt": 1, "orchestrate": {"lead": "boss"}},
            {"event": "lead", "status": "settled", "turn": 1, "decision": "tasks", "tasks": [task("r1-a"), task("r1-b")]},
            {"event": "copy", "attempt": 1, "label": "r1-a", "dir": "0" * 32}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert task_states(tmp_path, "build", 1, running=True) == ["running", "queued"]
    assert task_states(tmp_path, "build", 1, running=False) == ["cancelled", "cancelled"]
    path.write_text("not json\n")
    assert task_states(tmp_path, "build", 1, running=True) == []
    assert task_states(tmp_path, "other", 1, running=True) == []


# --- what the page says --------------------------------------------------------------------------------------------


def _facts(**change) -> str:
    payload = today([], [], SINCE, NOW)
    payload.update(change)
    return run_node("out.html = context.homeFactsHtml({today: " + json.dumps(payload) + "});")["html"]


def test_an_unknown_figure_is_the_word_unknown_and_never_zero():
    silent = _facts(no_tokens=[{"harness": "codex", "sessions": 1}], no_cost=[{"harness": "codex", "sessions": 1}])
    assert silent.count("data-unknown>unknown<") == 2
    assert "Codex did not report tokens." in silent and "Codex did not report a cost." in silent
    assert ">0<" not in silent and "$0" not in silent
    open_run = _facts(still_open=1)
    assert open_run.count("data-unknown>unknown<") == 2 and "1 open run come when it ends" in open_run
    assert _facts().count(">none<") == 3  # nothing ran at all


def test_a_partial_sum_says_what_it_lacks_and_the_estimate_is_told_apart():
    html = _facts(tokens={"state": "partial", "total": 1200, "unknown_calls": 2})
    assert "At least: 2 calls recorded no count." in html
    cost = today([], [_native("a", cost=0.25)], SINCE, NOW)["cost"]
    html = _facts(cost=cost, reported_cost={"state": "known", "known_usd": 0.5, "sessions": 1,
                                            "sessions_unknown": 0, "label": "x"})
    assert "<dd>$0.25</dd>" in html and "report $0.50 more, by their own estimate" in html and "0.75" not in html


APPROVAL = {"session_id": "s1", "approval_id": "a1", "digest": "d" * 64, "action": "rm <b>x</b>", "family": "terminal",
            "name": "n", "task": "t", "expires_at": time.time() + 600}


def test_an_approval_card_has_buttons_only_where_they_work():
    out = run_node("const a = " + json.dumps(APPROVAL) + """;
const state = {inbox: {}, answered: {}, overview: null, skew: 0};
context.STATE.health = {mode: "read-only", capabilities: {}};
out.readOnly = context.homeApprovalItem(state, a).html;
context.STATE.health = {mode: "read-write", capabilities: {approvals: true}};
context.canAnswer = () => true;
out.write = context.homeApprovalItem(state, a);
out.other = context.homeApprovalItem(state, Object.assign({}, a, {digest: "e".repeat(64)})).key;
""")
    assert "<button" not in out["readOnly"] and "read-only" in out["readOnly"]
    assert out["write"]["html"].count("<button") == 2 and 'data-digest="' + "d" * 64 in out["write"]["html"]
    assert "rm &lt;b&gt;x" in out["write"]["html"]
    assert out["write"]["key"] != out["other"], "a changed request must be another card"


def test_resume_is_offered_only_when_the_engine_and_this_computer_allow_it():
    out = run_node("""
const row = {session_id: "f1", name: "f", flow: {name: "f", state: "stopped", stop: {step: "build"}}};
const yes = {available: true}, no = {available: false, code: "flow.interrupted_unsettled"};
const health = (start, mode) => { context.STATE.health = {mode, capabilities: {starter_start: start}}; };
health(true, "read-write"); out.yes = context.homeResume(row, yes); out.no = context.homeResume(row, no);
out.unknown = context.homeResume(row, null);
health(false, "read-only"); out.readOnly = context.homeResume(row, yes);
health(false, "read-write"); out.mac = context.homeResume(row, yes);
""")
    assert "data-resume-flow" in out["yes"]["action"]
    for case in ("no", "unknown", "readOnly", "mac"):
        assert "data-resume-flow" not in out[case]["action"], case
    assert out["no"]["why"] and "--read-only" in out["readOnly"]["why"] and "Linux" in out["mac"]["why"]


def test_an_agent_working_in_a_flows_copy_belongs_to_that_flow():
    from garuda.interfaces.web.overview import _nest_steps
    from garuda.interfaces.web.today import flow_of, part_of_other

    agent = {"session_id": "a", "workspace": "/h/.agent/sessions/f/flow/copies/0c1d/work"}
    assert flow_of(agent) == "f" and part_of_other(agent)
    assert flow_of({"session_id": "a", "flow_step": {"flow_session": "g", "step": "s"},
                    "workspace": agent["workspace"]}) == "g"
    for workspace in ("/h/project", "/h/flow/copies", "/h/x/flow/copies/", None, 3):
        assert flow_of({"session_id": "a", "workspace": workspace}) is None
    # A flow started inside a copy is not its own part.
    assert flow_of({"session_id": "f", "workspace": agent["workspace"]}) is None
    flow, own = {"session_id": "f", "kind": "flow"}, {"session_id": "z"}
    top = _nest_steps([flow, {"session_id": "a"}, own], {"a": "f"})
    assert top == [flow, own] and flow["children"] == [{"session_id": "a"}]
