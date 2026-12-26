"""An orchestrate step on the dashboard (#1243): the task table the session page draws.

``GET /api/sessions/<id>`` gains ``flow.orchestrate`` (garuda.interfaces.web.orchestrate)
for a flow with an orchestrate step and for no other. The flows here run through the real
engine with the scripted launcher of tests/test_orchestrate_loop.py, as a terminal's
``garuda flow run`` would, and the dashboard only reads the store. What only a browser shows
(updates in place, scroll, focus, width) is in tests/browser/check_orchestrate.py.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from garuda.core import read_model
from garuda.core.sessions import SessionStore
from garuda.flows import delegate, engine
from garuda.flows.engine import StepResult
from garuda.interfaces.web import orchestrate as view
from garuda.interfaces.web.http import STATIC_DIR
from garuda.interfaces.web.routes import DashboardContext
from garuda.runtime import session_state
from tests import test_orchestrate_loop as loop
from tests.test_flow_delegate import Script, _block, _ok
from tests.test_orchestrate_loop import (
    API,
    DOCS,
    STEP,
    _config,
    _flow,
    _runner,
    _summary,
    _task,
    _tasks,
    _work,
)
from tests.test_web_routes import PORT, TOKEN, body, call

repo = loop.repo  # the fixtures
switched_on = loop.switched_on

A2 = ("src/api/a.py", "a = 2\n")
GUIDE = ("docs/guide.md", "new guide\n")
HOSTILE = '<img src=x onerror="window.pwned=1"> [link](https://evil.example) javascript:alert(1)'


def _ctx():
    return DashboardContext(port=PORT, token=TOKEN, store=SessionStore())


def _page(flow_session):
    return body(call(_ctx(), f"/api/sessions/{flow_session}"))


def _attempts(flow_session):
    (entry,) = _page(flow_session)["flow"]["orchestrate"]
    assert entry["step"] == STEP
    return entry["attempts"]


def _s(**table):
    return Script({f"{STEP}:{label.replace('_', '-')}": reply for label, reply in table.items()})


def _limit():
    return StepResult("q1", False, "", error="limit", error_code="harness.limit_reached")


def _statuses(attempt):
    return {task["id"]: task["status"] for entry in attempt["rounds"] for task in entry["tasks"]}


# --- a running flow ---------------------------------------------------------------------------


async def test_a_running_step_is_followed_from_the_first_lead_turn_to_the_end(repo):
    seen = {}

    def look(name, reply):
        async def answer(launch):
            (seen[name],) = _attempts(launch.flow_session)
            return await reply(launch) if callable(reply) else reply
        return answer

    result = await _runner(repo, _s(
        lead_1=look("first", _tasks(API, DOCS, plan="plan one")),
        r1_api=look("api", _work(A2)), r1_docs=_work(("README.md", "not mine\n")),
        lead_2=look("second", _tasks(_task("more", "tester", ["docs"], ["r1-api"]), plan="plan two")),
        r2_more=look("more", _work(GUIDE)), lead_3=look("last", _summary("shipped")))).run()
    assert result.completed, result.stopped

    first = seen["first"]
    assert first["state"] == "running" and first["rounds"] == [] and first["plan"] is None
    assert first["now"] == {"phase": "lead", "turn": 1, "retry": False}
    assert first["lead"] == "boss" and first["max_rounds"] == 3
    assert {a["name"]: a["runtime"] for a in first["agents"]} == {"coder": "codex", "tester": "claude"}

    api = seen["api"]
    assert api["now"] == {"phase": "round", "turn": 1, "retry": False}
    assert api["plan"]["text"] == "plan one" and api["plan_turn"] == 1
    assert set(_statuses(api)) == {"r1-api", "r1-docs"} and _statuses(api)["r1-api"] == "running"
    task = api["rounds"][0]["tasks"][0]
    assert (task["agent"], task["runtime"], task["task"]["text"], task["paths"]) == (
        "coder", "codex", "do api", ["src/api"])
    assert task["notes"] is None and task["changed"] == []

    second = seen["second"]
    assert second["now"] == {"phase": "lead", "turn": 2, "retry": False}
    assert _statuses(second) == {"r1-api": "done", "r1-docs": "failed"}
    done, failed = second["rounds"][0]["tasks"]
    assert done["changed"] == ["src/api/a.py"] and done["changed_total"] == 1
    assert "notes of r1-api" in done["notes"]["text"] and done["session_id"]
    assert "README.md" in failed["reason"] and "notes of r1-docs" in failed["notes"]["text"]
    assert seen["more"]["plan"]["text"] == "plan two" and seen["more"]["plan_turn"] == 2
    assert seen["more"]["rounds"][1]["tasks"][0]["inputs"] == ["r1-api"]

    (end,) = _attempts(result.flow_session)
    assert end["state"] == "done" and end["now"] is None and end["stop"] is None
    assert end["summary"]["text"] == "shipped" and end["summary_by"] == "lead" and end["warning"] is None
    assert end["applied"] == {"status": "applied", "paths": 2, "code": None}
    # Every lead turn's session is there to open, and an earlier plan stays readable.
    assert [lead["turn"] for lead in end["leads"]] == [1, 2, 3]
    assert all(len(lead["sessions"]) == 1 for lead in end["leads"])
    assert end["plan"]["text"] == "plan two"
    assert [(p["turn"], p["plan"]["text"]) for p in end["earlier_plans"]] == [(1, "plan one")]
    assert end["lead_runtime"] == "claude"
    assert _statuses(end) == {"r1-api": "done", "r1-docs": "failed", "r2-more": "done"}


async def test_a_lead_retry_is_named(repo):
    seen = []

    async def retry(launch):
        seen.append(_attempts(launch.flow_session)[0]["now"])
        return _summary()

    assert (await _runner(repo, _s(lead_1="no block", lead_1_retry=retry)).run()).completed
    assert seen == [{"phase": "lead", "turn": 1, "retry": True}]


async def test_a_half_written_last_record_is_skipped_and_the_rest_still_shows(repo):
    seen = []

    async def lead_two(launch):
        path = delegate.progress_path(engine.flow_dir(SessionStore(), launch.flow_session), STEP, 1)
        whole = path.read_bytes()
        for torn in (b'{"event": "task", "id": "r1-api", "status": "fa', b'{"event": "round", "a\xe2\x82'):
            path.write_bytes(whole + torn)
            seen.append(_attempts(launch.flow_session)[0])
        path.write_bytes(whole)
        seen.append(_attempts(launch.flow_session)[0])
        return _summary()

    assert (await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2), lead_2=lead_two)).run()).completed
    assert seen[0] == seen[1] == seen[2] and _statuses(seen[0]) == {"r1-api": "done"}


# --- stopped, resumed and Garuda's summary ----------------------------------------------------------


async def test_a_paused_step_then_its_resume_with_reused_tasks(repo):
    script = _s(lead_1=_tasks(API, DOCS, plan="plan one"), r1_api=_work(A2), r1_docs=_limit())
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.quota_wait"
    (paused,) = _attempts(result.flow_session)
    assert paused["state"] == "stopped" and paused["paused"] is True and paused["now"] is None
    assert paused["stop"]["code"] == "flow.quota_wait" and paused["summary"] is None
    assert _statuses(paused) == {"r1-api": "done", "r1-docs": "quota"}
    assert paused["applied"]["status"] == "not_applied"

    resumed = await _runner(repo, _s(r1_docs=_work(GUIDE), lead_2=_summary()),
                            flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    newest, older = _attempts(result.flow_session)
    assert (newest["attempt"], older["attempt"]) == (2, 1)
    assert newest["reused"] == {"from": 1, "turns": 1, "tasks": 1, "sessions": 2}
    api, docs = newest["rounds"][0]["tasks"]
    assert api["reused_from"] == 1 and "notes of r1-api" in api["notes"]["text"]
    assert docs["reused_from"] is None and docs["status"] == "done"
    assert _statuses(older) == {"r1-api": "done", "r1-docs": "quota"}


async def test_a_step_that_stopped_says_why_and_lists_every_failed_task(repo):
    boom = StepResult("f1", False, "", error="boom")
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=boom, lead_2=_tasks(API), r2_api=boom)).run()
    assert result.stopped.code == "flow.orchestrate_stalled"
    (stopped,) = _attempts(result.flow_session)
    assert stopped["stop"]["code"] == "flow.orchestrate_stalled" and stopped["paused"] is False
    assert [t["reason"] for r in stopped["rounds"] for t in r["tasks"]] == ["its session failed"] * 2
    assert [t["error"] for r in stopped["rounds"] for t in r["tasks"]] == ["boom"] * 2


async def test_garudas_own_summary_carries_its_warning(repo):
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2), lead_2="none",
                                    lead_2_retry="none again"), _config(max_rounds=1)).run()
    assert result.completed, result.stopped
    (attempt,) = _attempts(result.flow_session)
    assert attempt["summary_by"] == "garuda" and "r1-api" in attempt["summary"]["text"]
    assert attempt["warning"]["code"] == "flow.orchestrate_lead_no_summary"
    assert "Garuda applied the accepted work and wrote the summary" in attempt["warning"]["message"]


def _recorded(rows, *, state=None, intent=True):
    """A flow whose open attempt left ``rows`` in its progress file."""
    store = SessionStore()
    store.begin("flow-1", task="t", model="flow", agent="flow:solve", workspace="/tmp")
    store.update_meta("flow-1", {"kind": "flow", "flow": {"name": "solve", "steps": [STEP]},
                                 "flow_state": "running", "state": state or session_state.started()})
    directory = engine.flow_dir(store, "flow-1")
    (directory / "receipts").mkdir(parents=True)
    if intent:
        engine._append(directory / engine.JOURNAL, {"event": "intent", "index": 0, "step": STEP,
                                                    "attempt": 1, "at": "2026-12-23T10:00:00+00:00"})
    path = delegate.progress_path(directory, STEP, 1)
    path.parent.mkdir()
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return directory


START = {"event": "start", "attempt": 1, "at": "2026-12-23T10:00:01+00:00",
         "orchestrate": {"lead": "boss", "max_rounds": 3, "max_parallel": 3,
                         "agents": {"coder": {"role": "coder", "web": False}}},
         "agents": {"coder": {"role": "coder", "web": False, "runtime": "codex", "model": "m"}}}


def _lead(*tasks, **fields):
    return {"event": "lead", "status": "settled", "turn": 1, "decision": "tasks", "tasks": list(tasks),
            "plan": None, "summary": None, "session_ids": [], **fields}


def test_a_task_waits_until_its_copy_exists_and_is_unfinished_once_the_process_is_gone():
    rows = [START, _lead(_task("r1-a", "coder", ["a"]), _task("r1-b", "coder", ["b"])),
            {"event": "copy", "attempt": 1, "label": "r1-a", "dir": "0" * 32}]
    _recorded(rows)
    (live,) = _attempts("flow-1")
    assert _statuses(live) == {"r1-a": "running", "r1-b": "waiting"}
    dead = {"pid": 2_000_000_000, "identity": "gone", "pgid": 1, "epoch": "e"}
    SessionStore().update_meta("flow-1", {"state": session_state.started(dead)})
    (gone,) = _attempts("flow-1")
    assert gone["state"] == "interrupted" and gone["now"] is None
    assert _statuses(gone) == {"r1-a": "unfinished", "r1-b": "unfinished"}


# --- what agents wrote is data, and bounded -----------------------------------------------------------


async def test_every_agent_text_is_bounded_and_without_control_characters(repo, monkeypatch):
    monkeypatch.setattr(view, "TASK_MAX", 200)
    monkeypatch.setattr(view, "NOTES_MAX", 300)
    esc = "\x1b[31mred\x00\u202egnp.exe"
    name = "src/api/<b>x</b>.py"
    result = await _runner(repo, _s(
        lead_1=_tasks({**API, "task": HOSTILE + " " + "t" * 900}, plan=esc + "p" * 30_000),
        r1_api=lambda launch: _written(launch, name, "n" * 5_000), lead_2=_summary(HOSTILE))).run()
    assert result.completed, result.stopped
    (attempt,) = _attempts(result.flow_session)
    (task,) = attempt["rounds"][0]["tasks"]
    assert len(attempt["plan"]["text"]) == view.PLAN_MAX and attempt["plan"]["cut"] is True
    assert not set("\x1b\x00\u202e") & set(attempt["plan"]["text"])
    assert len(task["task"]["text"]) == 200 and task["task"]["chars"] > 900 and task["task"]["cut"]
    assert task["notes"] == {"text": "n" * 300, "chars": 5_000, "cut": True}
    assert task["changed"] == [name] and attempt["summary"]["text"] == HOSTILE


async def _written(launch, name, notes):
    from pathlib import Path

    (Path(launch.workspace) / name).parent.mkdir(parents=True, exist_ok=True)
    (Path(launch.workspace) / name).write_text("x = 1\n")
    return _ok(_block("notes", notes))


def test_lists_and_the_whole_answer_are_bounded(monkeypatch):
    task = _task("r1-a", "coder", [f"p{i}" for i in range(200)], task="t" * 500)
    done = {"event": "task", "round": 1, "id": "r1-a", "status": "done", "notes": None,
            "changed": ["f" * 5_000] * 80, "changed_total": 5_000, "session_id": "../../etc/passwd"}
    _recorded([START, _lead(task), done])
    (attempt,) = _attempts("flow-1")
    shown = attempt["rounds"][0]["tasks"][0]
    assert len(shown["paths"]) == view.NAMES_MAX and shown["paths_total"] == 200
    assert len(shown["changed"]) == view.NAMES_MAX and shown["changed_total"] == 5_000
    assert max(map(len, shown["changed"])) <= view.NAME_CHARS
    assert shown["session_id"] is None  # not a session id: never a link
    monkeypatch.setattr(view, "TEXT_BUDGET", 100)
    (attempt,) = _attempts("flow-1")
    assert attempt["rounds"][0]["tasks"][0]["task"] == {"text": "t" * 100, "chars": 500, "cut": True}


async def test_a_stored_text_that_changed_or_left_the_flow_is_not_shown(repo):
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2), lead_2=_summary())).run()
    (notes,) = (_flow(result) / "artifacts").glob("*notes*")
    notes.chmod(0o600)
    notes.write_text("rewritten")
    (attempt,) = _attempts(result.flow_session)
    assert attempt["rounds"][0]["tasks"][0]["notes"] == {"unavailable": True}
    texts = view._Texts(_flow(result))
    ref = {"type": "notes", "digest": "sha256:0", "producer_step": "x", "producer_session": "s",
           "attempt": 1, "size": 1, "workspace_version": None, "path": "../../../etc/passwd", "version": 1}
    assert texts.artifact(ref, "notes", 100) == {"unavailable": True}


@pytest.mark.parametrize("rows", [
    [START, {"event": "lead", "status": "settled", "turn": 1, "decision": "tasks", "tasks": "x"}],
    [START, _lead({"id": ["r1"], "agent": {}, "task": 3, "paths": "a", "inputs": None})],
    [START, _lead({"id": "r1-a"}), {"event": "task", "round": 1, "id": "r1-a", "status": 7,
                                    "changed": 3, "notes": "x", "reason": ["y"]}],
    [{**START, "agents": [], "orchestrate": {"agents": [1]}}, {"event": "copy", "label": []}],
])
def test_malformed_records_never_break_the_page(rows):
    _recorded(rows)
    (attempt,) = _attempts("flow-1")
    assert attempt["attempt"] == 1 and attempt["state"] == "running"


# --- every other flow is as before --------------------------------------------------------------------


@pytest.mark.parametrize("rows", [[], [{"event": "start", "attempt": 1, "delegate": {"lead": "x"}}]])
def test_a_flow_without_an_orchestrate_step_gets_the_same_answer(rows):
    _recorded(rows)
    row = _page("flow-1")
    assert "orchestrate" not in row["flow"]
    expected = json.loads(json.dumps(read_model.session(SessionStore(), "flow-1"), default=str))
    for answer in (row, expected):  # the clock moves between the two reads
        answer["flow"]["in_flight"].pop("idle_sec")
    assert row["flow"] == expected["flow"]


def test_a_plain_session_gets_no_table():
    store = SessionStore()
    store.begin("plain", task="t", model="m", agent="build", workspace="/tmp")
    assert "orchestrate" not in json.dumps(_page("plain"))


# --- the shipped renderer -------------------------------------------------------------------------------


def _node(script: str, data) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the shipped renderer")
    prelude = r"""
const fs = require("fs"), vm = require("vm");
const context = vm.createContext({sessionStorage: {getItem: () => ""}, location: {hash: ""},
  document: {addEventListener: () => {}}, window: {addEventListener: () => {}}});
for (const name of ["core.js", "views_sessions.js", "views_activity.js", "views_orchestrate.js", "views_flows.js",
                    "views_trajectory.js", "views_chat.js", "views_run.js"]) {
  vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), context);
}
const data = JSON.parse(fs.readFileSync(0, "utf8"));
"""
    result = subprocess.run([node, "-e", prelude + script, str(STATIC_DIR)], capture_output=True,
                            text=True, timeout=20, input=json.dumps(data))
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _hostile_flow():
    text = {"text": HOSTILE, "chars": 9, "cut": False}
    task = {"id": HOSTILE, "agent": HOSTILE, "role": HOSTILE, "runtime": HOSTILE, "model": HOSTILE,
            "status": HOSTILE, "reason": HOSTILE, "task": text, "paths": [HOSTILE], "paths_total": 1,
            "inputs": [HOSTILE], "changed": [HOSTILE] * 5, "changed_total": 5, "session_id": None,
            "reused_from": 1, "notes": text}
    return {"orchestrate": [{"step": HOSTILE, "attempts_total": 12, "attempts": [{
        "attempt": 1, "state": HOSTILE, "paused": False, "lead": HOSTILE, "now": None,
        "agents": [{"name": HOSTILE, "role": HOSTILE, "runtime": HOSTILE, "model": HOSTILE, "web": True}],
        "rounds": [{"round": 1, "tasks": [task], "combined": {"status": "refused", "code": HOSTILE}}],
        "plan": text, "summary": text, "summary_by": "garuda", "stop": {"code": HOSTILE, "message": HOSTILE},
        "warning": {"code": HOSTILE, "message": HOSTILE}, "applied": None, "reused": None}]}]}


def test_the_page_escapes_every_recorded_value_and_links_none():
    out = _node("console.log(JSON.stringify(context.orchestrateHtml(data)))", _hostile_flow())
    assert "<img" not in out and "&lt;img" in out and "<a " not in out and "href" not in out
    assert 'onerror="' not in out and "Garuda wrote this summary, not the lead" in out


def test_a_flow_without_the_step_draws_nothing_new():
    out = _node("""console.log(JSON.stringify([context.orchestrateHtml(null), context.orchestrateHtml({}),
      context.orchestrateLiveHtml({session_id: "f", flow: {}}, {step: "s", attempt: 1})]))""", {})
    assert out == ["", "", ""]


@pytest.mark.parametrize("change, said", [
    ({}, "The final answer is the lead's summary below."),
    ({"by": "garuda"}, "The final answer is Garuda's summary below."),
    ({"later": ["review"]}, "The final answer is the lead's summary below."),
    ({"later": ["plan"]}, "The answer of step solve is the lead's summary below."),
    ({"text": {"unavailable": True}}, "This flow stored no final text"),
    ({"state": "stopped"}, "This flow stored no final text"),
    ({"plain": True}, "This flow stored no final text"),
    ({"outcome": "failed"}, None),  # it did not finish, so no result is claimed
])
def test_the_result_card_points_to_the_summary_of_a_completed_flow(change, said):
    steps = [{"id": "solve", "attempts": [{"attempt": 1, "outputs": [{"type": "summary"}]}]},
             {"id": "next", "attempts": [{"attempt": 1, "outputs": [
                 {"type": kind} for kind in change.get("later", [])]}]},
             {"id": "tests", "attempts": [{"attempt": 1, "kind": "check", "outputs": [{"type": "log"}]}]}]
    flow = {"state": change.get("state", "completed"), "steps": steps}
    if not change.get("plain"):
        flow["orchestrate"] = [{"step": "solve", "attempts_total": 1, "attempts": [{
            "attempt": 1, "summary_by": change.get("by", "lead"),
            "summary": change.get("text", {"text": "done", "chars": 4, "cut": False})}]}]
    row = {"session_id": "f", "kind": "flow", "flow": flow, "state": {
        "process": "exited", "work": "finished", "outcome": change.get("outcome", "completed")}}
    if change.get("outcome"):
        flow["state"] = "stopped"
    out = _node("console.log(JSON.stringify(context.sessionResultHtml(data)))", row)
    text = out.replace("&#39;", "'").replace("&#x27;", "'")
    if said is None:
        assert "What to do" in text and "answer" not in text and 'id="session-final"' not in text
    else:
        assert said in text


def _finished(**row):
    ref = {"type": "plan", "digest": "a" * 64}
    return {"session_id": "f", "kind": "flow", "flow": {"name": "p", "state": "completed", "steps": [
        {"id": "plan", "attempts": [{"attempt": 1, "status": "done", "outputs": [ref]}]}]},
        "state": {"process": "exited", "work": "done", "outcome": "completed"}, **row}


def test_a_finished_flow_shows_what_its_last_step_wrote_and_opens_each_output():
    row = _finished()
    data = {"row": row, "artifacts": [{"producer_step": "plan", "attempt": 1, "type": "plan",
                                       "content": "# Plan <img src=x>"}]}
    result, pipeline, unread = _node("""console.log(JSON.stringify([
      context.sessionResultHtml(data.row, data.artifacts),
      context.flowHtml(data.row.flow, null, {artifacts: data.artifacts}),
      context.flowHtml(data.row.flow, null, {})]))""", data)
    for out in (result, pipeline):
        assert "# Plan &lt;img src=x&gt;" in out and "<img" not in out
    assert 'data-key="artifact:plan:1:plan"' in pipeline
    assert "<details" not in unread.split('class="attempts"')[1].split("</ul>")[0]


def test_a_run_that_just_started_does_not_say_its_records_are_old():
    now = datetime.now(timezone.utc)
    rows = [_finished(created_at=(now - timedelta(seconds=age)).isoformat(),
                      state={"process": "running", "work": work, "outcome": None},
                      flow={"name": "p", "state": "running", "steps": []})
            for age, work in ((1, "working"), (900, "queued"), (900, "working"))]
    starting, queued, old = _node(
        "console.log(JSON.stringify(data.map(row => context.flowLiveHtml(row))))", rows)
    assert "Starting the first step" in starting and "Waiting in the queue" in queued
    assert "No live detail recorded" in old


def test_a_stalled_flow_is_explained_once_with_the_command_to_resume_it():
    code = "flow.orchestrate_stalled"
    row = _finished(state={"process": "exited", "work": "done", "outcome": "failed"})
    row["flow"].update(state="stopped", stop={"code": code, "step": "plan", "message": "m"})
    row["flow"]["steps"][0]["attempts"] = [{"attempt": 1, "status": "stopped", "stop": {"code": code}}]
    result, pipeline, told = _node("""console.log(JSON.stringify([context.sessionResultHtml(data),
      context.flowHtml(data.flow, null, {ended: true, result: "session-cause"}), context.flowStopTold(data)]))""", row)
    assert told is True and 'data-copy-text="garuda flow resume f"' in result
    assert "Every task failed in two rounds" in result and "Every task failed" not in pipeline
    assert 'href="#session-cause"' in pipeline and "paused" not in pipeline


def test_the_flows_page_names_the_lead_the_agents_and_the_bounds():
    members = [{"role": "boss", "runtime_id": "claude", "model_id": "opus"},
               {"role": "coder", "runtime_id": "codex", "model_id": None}]
    pipeline = {"steps": [{"id": "solve", "kind": "orchestrate", "members": members, "orchestrate": {
        "lead": "boss", "max_rounds": 3, "max_parallel": 2, "agents": {
            "coder": {"role": "coder", "web": False}, "scout": {"role": "coder", "web": True}}}}]}
    out = _node("""console.log(JSON.stringify([context.compactPipelineHtml(data), context.flowPipelineHtml(data)]))""",
                pipeline)
    text = ("orchestrate: lead boss → claude/opus; agents coder → codex, scout: coder → codex (web); "
            "up to 3 rounds of 2 tasks")
    assert text in out[0] and "orchestrate step" in out[1]
    # The flow's own page has a row for the lead and for each agent, under its own name.
    assert "up to 3 rounds of 2 tasks" in out[1]
    assert [out[1].count(f'data-agent="{name}"') for name in ("coder", "scout")] == [1, 1]
