"""The flow picture's data (#1270): ``GET /api/sessions/<id>/picture``.

Two kinds of flow: ones the real engine runs with a scripted launcher, and the records the
browser check seeds (tests/browser/check_flow_picture.py) for the states a test cannot wait
for. The guarantee: the picture says only what a record says. A role comes from the session a
usage record names; a role, model, token count or cost nobody recorded is null, never zero.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import engine, launches
from garuda.flows.plan_record import step_plan
from garuda.interfaces.web import flow_picture as view
from garuda.interfaces.web.http import STATIC_DIR
from garuda.interfaces.web.routes import DashboardContext
from tests import test_orchestrate_loop as loop
from tests.planted_bugs import Fault, assert_catches
from tests.test_flow_delegate import Script
from tests.test_orchestrate_loop import API, DOCS, STEP, _runner, _summary, _tasks, _work
from tests.test_web_routes import PORT, TOKEN, body, call

repo = loop.repo  # the fixtures
switched_on = loop.switched_on

_spec = importlib.util.spec_from_file_location(
    "flow_picture_seed", Path(__file__).parent / "browser" / "check_flow_picture.py")
seeds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(seeds)
SOLO = [("plan", "role", ["planner"]), ("fix", "role", ["coder"])]
SID = "00000000-0000-4000-8000-00000abc0000"


def _get(session_id):
    ctx = DashboardContext(port=PORT, token=TOKEN, store=SessionStore())
    return call(ctx, f"/api/sessions/{session_id}/picture")


def _picture(session_id):
    response = _get(session_id)
    assert response.status == 200, response.body
    return body(response)


def _nodes(picture):
    return {node["id"]: node for group in picture["groups"] for node in group}




@pytest.fixture
def seeded(tmp_path):
    seeds.seed(tmp_path)
    return seeds.IDS


# --- the real engine ---------------------------------------------------------------------------


async def test_a_running_orchestrate_step_shows_its_lead_its_tasks_and_who_does_them(repo):
    seen = {}

    def look(name, reply):
        async def answer(launch):
            seen[name] = _picture(launch.flow_session)
            return await reply(launch) if callable(reply) else reply
        return answer

    script = Script({f"{STEP}:lead-1": look("splitting", _tasks(API, DOCS)),
                     f"{STEP}:r1-api": look("working", _work(("src/api/a.py", "a = 2\n"))),
                     f"{STEP}:r1-docs": _work(("README.md", "not mine\n")),
                     f"{STEP}:lead-2": look("combining", _summary("shipped"))})
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped

    splitting = _nodes(seen["splitting"])[STEP]
    assert splitting["state"] == "running" and splitting["kind"] == "orchestrate"
    assert splitting["lead"]["state"] == "running" and splitting["lead"]["turn"] == 1
    assert splitting["tasks"] == []
    working = _nodes(seen["working"])[STEP]
    assert working["lead"]["state"] == "queued" and working["lead"]["word"] == "Waits for its tasks"
    assert {t["name"]: t["agent"] for t in working["tasks"]} == {"api": "coder", "docs": "tester"}
    combining = {t["name"]: t for t in _nodes(seen["combining"])[STEP]["tasks"]}
    assert combining["api"]["state"] == "completed" and combining["docs"]["state"] == "failed"
    assert "README.md" in combining["docs"]["reason"]

    end = _picture(result.flow_session)
    assert end["state"] == "completed" and end["active"] is False
    (step,) = _nodes(end).values()
    assert end["harnesses"][step["lead"]["harness"]]["runtime"] == "claude"
    assert {end["harnesses"][t["harness"]]["runtime"] for t in step["tasks"]} == {"codex", "claude"}
    assert all(t["sec"] is None or t["sec"] >= 0 for t in step["tasks"])


async def test_the_flow_records_who_it_plans_to_ask_when_it_starts(repo):
    result = await _runner(repo, Script({f"{STEP}:lead-1": _summary()})).run()
    (step,) = SessionStore().load_meta(result.flow_session)["flow_plan"]["steps"]
    assert step["kind"] == "orchestrate"
    assert {m["part"]: m["runtime"] for m in step["members"]} == {
        "lead": "claude", "agent coder": "codex", "agent tester": "claude"}


def test_the_plan_never_raises_and_guesses_nothing():
    config = {"roles": {"coder": {"harness": "codex"}, "odd": "text"}}
    steps = [{"id": "a", "role": "coder"}, {"id": "b", "role": "gone"}, {"id": "c", "parallel": ["coder", "odd"]},
             {"id": "d", "check": {"run": "x"}}, {"id": "e", "signoff": {}}, {"id": "f", "parallel": 7}]
    plan = {s["id"]: s for s in step_plan(steps, config)["steps"]}
    assert plan["a"]["members"] == [{"part": None, "role": "coder", "runtime": "codex", "model": None}]
    assert plan["b"]["members"] == [{"part": None, "role": "gone", "runtime": None, "model": None}]
    assert [m["runtime"] for m in plan["c"]["members"]] == ["codex", None]
    assert (plan["d"]["kind"], plan["d"]["members"], plan["e"]["kind"]) == ("check", [], "signoff")
    assert plan["f"] == {"id": "f", "kind": None, "members": []}
    assert step_plan([{"id": "a", "role": "coder"}], {"roles": None})["steps"][0]["members"][0]["runtime"] is None


@pytest.mark.parametrize("step", ["build", "build:r1-api"])
def test_every_step_session_leaves_a_launch_record(step):
    from types import SimpleNamespace

    from garuda.flows.launch import _link

    flow = seeds.Flow(SID, "solo", "t", SOLO, ago=10)
    linked = _link(SimpleNamespace(step_id=step, flow_session=SID, attempt=1), flow.store, "worker-1")
    assert launches.read(flow.dir, step, 1)["session_id"] == "worker-1"
    # Only a step's own session carries the link; a member's is its receipt's to make.
    assert (linked is None) == (":" in step)


# --- roles and usage come from records ----------------------------------------------------------


def _one_step(role="coder", **use):
    """A finished step whose receipt names no role: only its session does."""
    flow = seeds.Flow(SID, "solo", "t", SOLO, ago=100, plan=False)
    flow.journal("intent", "plan", 1, 90)
    session = flow.session("plan", 1, role, 90, **use)
    flow.done("plan", 1, 50, 40, session=session)
    return flow, session


def _usage_scenario(root):
    _one_step(reported=0.5)
    picture = _picture(SID)
    node = _nodes(picture)["plan"]
    assert node["role"] == "coder", f"role lost: {node['role']}"
    assert picture["roles"]["coder"]["reported_usd"] == 0.5
    assert node["harness"] == "codex/gpt-codex" and node["planned"] is False
    usage = node["usage"]
    assert usage["tokens"] is None and usage["tokens_state"] == "unknown", f"tokens guessed: {usage}"
    assert usage["metered_usd"] is None and usage["cost_state"] == "known"


@pytest.mark.parametrize("fault", [
    Fault("the session's role is not looked up",
          lambda mp: mp.setattr(view._Sessions, "_read", lambda self, sid: {}), "role lost"),
    Fault("missing tokens become zero",
          lambda mp: mp.setattr(view, "_cover", lambda known, exact, sessions: "known"), "tokens guessed"),
], ids=lambda f: f.name)
def test_a_usage_record_finds_its_role_through_its_session(tmp_path, monkeypatch, fault):
    count = iter(range(9))

    def scenario(root):
        monkeypatch.setenv("GARUDA_SESSIONS_DIR", str(root / "sessions"))
        monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(root / f"home{next(count)}" / "settings.yaml"))
        _usage_scenario(root)

    assert_catches(scenario, fault, tmp_path)


def test_metered_and_reported_cost_are_two_figures_each_with_its_own_gap():
    """One flow, 0.19 metered and 1.00 reported: 1.19 is nowhere, in the answer or the drawing."""
    flow = seeds.Flow(SID, "solo", "t", [*SOLO, ("test", "role", ["tester"])], ago=400)
    flow.ran("plan", "planner", 300, 10, reported=1.0)
    flow.ran("test", "tester", 200, 10, tokens=5000, metered=0.19)
    usage = _picture(SID)["usage"]
    assert (usage["metered_usd"], usage["reported_usd"]) == (0.19, 1.0)
    assert (usage["metered_partial"], usage["reported_partial"], usage["cost_state"]) == (False, False, "known")
    flow.ran("fix", "coder", 100, 10)  # a harness that reported nothing: only that figure is short
    picture = _picture(SID)
    usage = picture["usage"]
    assert (usage["metered_partial"], usage["reported_partial"], usage["cost_state"]) == (False, True, "partial")
    assert 1.19 not in [v for v in usage.values() if isinstance(v, float)]
    one = picture["harnesses"]["claude/opus"]["usage"]
    one.update(metered_usd=0.19, tokens=7000)  # both kinds on one node
    svg = _draw(picture)["svg"]
    assert "$0.19 metered, $1.00 reported" in svg and "1.19" not in svg


def test_work_with_no_session_on_record_leaves_both_costs_short():
    usage = view._Usage([], {"a"}, lambda sid: None)
    usage.found["a"] = {"tokens": None, "tokens_exact": True, "metered": 1.0, "reported": 2.0,
                        "metered_exact": True, "reported_exact": True}
    assert usage.total({"a"})["metered_partial"] is False
    short = usage.total({"a"}, untold=1)
    assert short["metered_partial"] and short["reported_partial"]


def test_a_ledger_that_cannot_be_read_makes_usage_unknown(monkeypatch):
    from garuda.observability.ledger import Ledger

    _one_step(tokens=9000)
    view._CACHE.update(files=None, rows=None)
    monkeypatch.setattr(Ledger, "files", lambda self: (_ for _ in ()).throw(OSError("no")))
    usage = _picture(SID)["usage"]
    assert usage["tokens"] is None and (usage["tokens_state"], usage["cost_state"]) == ("unknown", "unknown")


def test_usage_written_later_is_seen_by_the_next_read():
    flow, session = _one_step(tokens=9000)
    assert _picture(SID)["usage"]["tokens"] == 9000
    flow.use(session, "codex", "gpt-codex", tokens=4000)
    assert _picture(SID)["usage"]["tokens"] == 13000


def test_work_without_a_session_on_record_is_unknown_and_makes_the_total_partial():
    flow, _session = _one_step(tokens=9000)
    flow.journal("intent", "fix", 1, 20)
    picture = _picture(SID)
    fix = _nodes(picture)["fix"]
    assert (fix["role"], fix["harness"], fix["session_id"]) == (None, None, None)
    assert fix["usage"]["tokens"] is None and fix["usage"]["tokens_state"] == "unknown"
    assert picture["usage"]["tokens_state"] == "partial"


def test_evidence_wins_over_the_plan_and_a_plan_says_it_is_one():
    flow = seeds.Flow(SID, "solo", "t", SOLO, ago=100)
    flow.journal("intent", "plan", 1, 90)
    flow.session("plan", 1, "tester", 90)  # a fallback ran it on another harness
    nodes = _nodes(_picture(SID))
    assert (nodes["plan"]["role"], nodes["plan"]["harness"], nodes["plan"]["planned"]) == ("tester", "native/qwen3-coder", False)
    assert (nodes["fix"]["role"], nodes["fix"]["harness"], nodes["fix"]["planned"]) == ("coder", "codex/gpt-codex", True)


def test_earlier_tries_count_for_the_role_and_harness_that_ran_them(seeded):
    picture = _picture(seeded["retry"])
    fix = _nodes(picture)["fix"]
    assert fix["attempt"] == 3 and [a["state"] for a in fix["attempts"]] == ["failed", "failed", "running"]
    assert fix["usage"]["tokens"] == 210_000 == picture["harnesses"]["codex/gpt-codex"]["usage"]["tokens"]
    assert picture["roles"]["coder"]["tokens"] == 210_000


# --- states -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name, state, step, step_state, reason", [
    ("linear", "completed", "review", "completed", None),
    ("paused", "paused", "fix", "paused", "codex usage limit reached"),
    ("failed", "failed", "fix", "failed", "The harness exited before it answered."),
    ("crashed", "crashed", "build", "crashed", "The flow's process stopped before this step recorded an outcome."),
    ("stopped", "cancelled", "fix", "cancelled", None),
])
def test_a_flow_that_is_over_says_how_it_ended(seeded, name, state, step, step_state, reason):
    picture = _picture(seeded[name])
    assert (picture["state"], picture["active"], picture["reason"]) == (state, False, reason)
    nodes = _nodes(picture)
    assert nodes[step]["state"] == step_state
    if state != "completed":
        last = list(nodes.values())[-1]
        assert last["state"] == "queued" and last["word"] == (None if state == "paused" else "Not run")


def test_a_question_to_the_user_makes_the_step_and_the_flow_wait(seeded):
    assert _picture(seeded["waiting"])["state"] == "running"
    seeds.ask(SessionStore())
    picture = _picture(seeded["waiting"])
    assert picture["state"] == "waiting" and _nodes(picture)["fix"]["state"] == "waiting"


def test_parallel_members_are_one_group_and_forty_tasks_all_come(seeded):
    ship = _picture(seeded["ship"])
    assert [len(group) for group in ship["groups"]] == [1, 2, 1, 2, 1]
    assert [n["role"] for n in ship["groups"][1]] == ["coder", "designer"]
    build = _nodes(ship)["build"]
    states = [t["state"] for t in build["tasks"]]
    assert (states.count("completed"), states.count("running"), states.count("queued")) == (7, 3, 2)
    tasks = _nodes(_picture(seeded["forty"]))["build"]["tasks"]
    assert len(tasks) == 40 and [t["name"] for t in tasks if t["state"] == "failed"] == ["report-16"]


def test_a_parallel_members_time_is_its_own_and_never_the_groups(seeded):
    # The seed stamps each record as it writes it: a busy machine adds a part of a second.
    coder, designer = _picture(seeded["ship"])["groups"][1]
    assert coder["finished_at"] - coder["started_at"] == pytest.approx(380, abs=5)
    assert designer["finished_at"] - designer["started_at"] == pytest.approx(410, abs=5)
    # A member whose session recorded no end has no time of its own.
    flow = seeds.Flow(SID, "pair", "t", [("look", "parallel", ["coder", "designer"])], ago=100)
    flow.journal("intent", "look", 1, 90)
    first, second = (flow.session(f"look:{role}", 1, role, 90) for role in ("coder", "designer"))
    flow.end(first, 60)
    running = _nodes(_picture(SID))
    assert (running["look:coder"]["state"], running["look:designer"]["state"]) == ("completed", "running")
    flow.done("look", 1, 10, 80, members=[
        {"role": role, "session_id": sid, "success": True, "outputs": [], "role_plan": flow.plan_of(role)}
        for role, sid in (("coder", first), ("designer", second))])
    done = _nodes(_picture(SID))
    assert done["look:coder"]["finished_at"] - done["look:coder"]["started_at"] == pytest.approx(30, abs=5)
    assert done["look:designer"]["finished_at"] is None and done["look:designer"]["sec"] is None


@pytest.mark.parametrize("model, shown", [("sonnet", "sonnet"), ("acp:claude", None)])
def test_a_step_session_without_a_role_is_named_from_its_runtime_segment(model, shown):
    """Home reads the segment (``session_row``); the picture used to say "unknown"."""
    from garuda.interfaces.web.flow_picture import _Sessions

    class Store:
        def load_meta(self, _sid):
            return {"session_id": SID, "model": model, "state": {"work": "running"},
                    "runtime_segments": [{"runtime_id": "codex"}, {"runtime_id": "claude"}]}

    found = _Sessions(Store())(SID)
    assert (found["role"], found["runtime"], found["model"]) == (None, "claude", shown)


def test_only_a_flow_has_a_picture():
    SessionStore().begin("plain", task="t", model="m", agent="a", workspace="/tmp/project")
    assert _get("plain").status == 404 and _get("no-such-session").status == 404


def test_bad_records_never_break_the_picture(seeded):
    store = SessionStore()
    folder = engine.flow_dir(store, seeded["ship"])
    (folder / "launches" / "build:r1-progress-bar-1.json").write_text("{")
    with (folder / "progress" / "build-1.delegate.jsonl").open("a") as handle:
        handle.write('{"event": "lead", "tasks": 5}\n{"event": "task", "id": 7}\nnot json\n{"event": "ta')
    store.update_meta(seeded["ship"], {"flow_plan": {"steps": [{"id": "review", "members": 4}, 5]}})
    assert len(_nodes(_picture(seeded["ship"]))["build"]["tasks"]) == 12
    receipt = folder / "receipts" / "plan-1.json"
    receipt.chmod(0o600)
    receipt.write_text("[1, 2")
    assert [node["state"] for node in _nodes(_picture(seeded["ship"])).values()].count("completed") < 3


# --- the drawing: a pure function of the data --------------------------------------------------------

DRAW = """
const fs = require('fs'), vm = require('vm'), dir = process.argv[1], flow = JSON.parse(process.argv[2]);
const ctx = {console, document: {createElement: () => ({getContext: () => null}), addEventListener() {}}, window: {}};
vm.createContext(ctx);
vm.runInContext("function esc(s) { return String(s === null || s === undefined ? '' : s).replace(/[&<>\\"']/g, c => '&#' + c.charCodeAt(0) + ';'); }", ctx);
vm.runInContext(fs.readFileSync(dir + '/flow_picture.js', 'utf8'), ctx);
ctx.flow = flow;
const run = code => vm.runInContext(code, ctx);
console.log(JSON.stringify({svg: run("wing(flow, 1060, {})"), again: run("wing(flow, 1060, {})"),
  strip: run("flowline(flowSteps(flow), 520, {})"), crossings: run(`(function () {
    var L = wingLayout(flow, 1060), y = {}; L.nodes.forEach(n => { y[n.id] = n.y; });
    var e = L.edges.filter(e => e.from.indexOf('role|') === 0).map(e => [e.from, e.to]);
    return wingCrossings(e, y, y); })()`)}));
"""


def _draw(picture):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run([node, "-e", DRAW, str(STATIC_DIR), json.dumps(picture)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_drawing_is_the_same_for_the_same_flow_and_escapes_every_name(seeded):
    for name, session_id in seeded.items():
        picture = _picture(session_id)
        drawn = _draw(picture)
        assert drawn["svg"] == drawn["again"], name
        for text in (drawn["svg"], drawn["strip"]):
            assert "undefined" not in text and "NaN" not in text and "style=" not in text, name
    picture["groups"][0][0]["step"] = '"><script>x</script>'
    drawn = _draw(picture)
    assert "<script" not in drawn["svg"] + drawn["strip"]


def test_shared_roles_and_models_cross_as_little_as_they_can(seeded):
    assert _draw(_picture(seeded["manyroles"]))["crossings"] <= 2


def test_a_cost_only_the_session_recorded_is_still_told():
    from garuda.interfaces.web.flow_picture import _Usage

    told = {"a": (0.5, True), "b": (0.25, False)}
    usage = _Usage([], {"a", "b", "c"}, lambda _sid: "claude", lambda sid: told.get(sid, (None, True)))
    assert usage.total({"a"})["reported_usd"] == 0.5 and usage.total({"a"})["cost_state"] == "known"
    both = usage.total({"a", "b"})
    assert both["reported_usd"] == 0.75 and both["reported_partial"] and both["cost_state"] == "partial"
    assert usage.total({"c"})["cost_state"] == "unknown" and usage.total({"a"})["tokens"] is None


def test_a_sessions_own_summary_is_its_reported_usage_when_the_ledger_has_none(tmp_path, monkeypatch):
    from garuda.core import read_model
    from garuda.core.sessions import SessionStore
    from garuda.observability.usage import reported_usage_line

    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(tmp_path / "home" / "settings.yaml"))
    store = SessionStore(tmp_path / "sessions")
    store.begin("s", task="t", model="acp:claude/opus", agent="claude", workspace=str(tmp_path))
    assert read_model.session(store, "s")["reported_usage"] is None
    store.update_meta("s", {"usage_summary": {"version": 1, "segments": [
        {"segment": "x", "reports": 2, "cost_usd": 0.61, "model": "claude-opus-5-6"}]}})
    told = read_model.session(store, "s")["reported_usage"]
    assert told["cost_usd"] == 0.61 and told["cost_complete"] is True
    assert "USD 0.61" in reported_usage_line(told)
