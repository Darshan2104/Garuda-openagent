"""The run page's words, facts and timeline (#1273), from the shipped scripts.

The page explains a failure only with what was recorded: a recorded code picks its plain
sentence and fix, a recorded text is shown as recorded, and with neither the page says so and
points at the evidence. Outcome and verification are two facts, whatever each of them says.
The browser side (tabs, keyboard, scroll, links) is tests/browser/check_run.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from garuda.interfaces.web.http import STATIC_DIR
from tests.planted_bugs import Fault, assert_catches
from tests.test_web_live_step import _node

PACKAGE = Path(STATIC_DIR).parents[2]
#: Script lines run after the page's own scripts: how a planted bug replaces a function.
PLANTED = {"js": ""}


def _page(script: str) -> dict:
    return _node(r"""
context.document = {addEventListener() {}, getElementById() { return null; }};
const ago = m => new Date(Date.now() - m * 60000).toISOString();
const row = (outcome, more) => Object.assign({session_id: "s-1", kind: "session", runtime: "native", task: "Do the thing",
  created_at: ago(30), updated_at: ago(1), ended_at: outcome ? ago(1) : null, duration_ms: outcome ? 1740000 : null,
  state: {process: outcome ? "exited" : "live", work: outcome ? "done" : "working", outcome: outcome || null},
  verification: {status: "unavailable"}, event_log: {native: true}}, more || {});
const words = html => html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
""" + "vm.runInContext(" + json.dumps(PLANTED["js"]) + ", context);\n" + script)


def _plant(js: str):
    return lambda monkeypatch: monkeypatch.setitem(PLANTED, "js", js)


# --- why it failed --------------------------------------------------------------------------


def _no_reason_scenario(_root) -> None:
    out = _page(r"""
const bare = row("failed", {failure_evidence: {original_cause: {status: "present", value: {code: "error", detail: {status: "unavailable"}}}}});
const why = context.runWhy(bare, {trajectory: {end_reason: "error", turns: []}});
console.log(JSON.stringify({none: why.none, code: why.code || null, text: words(context.runWhyHtml(row("failed"), null)),
  details: context.runWhyHtml(row("failed"), null).includes('data-tab="details"')}));""")
    assert out["none"] is True and "no reason was recorded" in out["text"], f"guessed a cause: {out['text']}"
    assert "there is no fix to suggest" in out["text"] and out["details"], f"guessed a fix: {out['text']}"
    assert "garuda run --resume" not in out["text"], f"guessed a fix: {out['text']}"


def test_a_failure_nothing_explains_is_never_given_a_cause(tmp_path):
    assert_catches(_no_reason_scenario, Fault(
        "an unknown failure gets a likely cause",
        _plant("""runWhy = (was => function (row, payload) {
          var why = was(row, payload); return why.none ? Object.assign(why, {none: false, cause: "The model failed.", fix: "Try again."}) : why;
        })(runWhy);"""), "guessed a cause"), tmp_path)


def test_a_recorded_code_gets_its_sentence_and_fix_and_an_unknown_one_is_shown_as_recorded():
    out = _page(r"""
const failed = code => row("failed", {error: {code: code, detail: "the recorded words <b>x</b>"}});
const out = {};
for (const code of ["harness.logged_out", "acp.brand_new_code", "constructor"]) {
  const html = context.runWhyHtml(failed(code), null);
  out[code] = {html, text: words(html)};
}
out.end = words(context.runWhyHtml(row("failed"), {run: {}, trajectory: {end_reason: "max_turns", turns: []}}));
console.log(JSON.stringify(out));""")
    known = out["harness.logged_out"]
    assert known["text"].index("What to do") < known["text"].index("What happened")
    assert "Log in to the harness" in known["text"] and "is logged out" in known["text"]
    assert 'href="#/connections"' in known["html"] and "harness.logged_out" in known["text"]
    for code in ("acp.brand_new_code", "constructor"):
        assert code in out[code]["text"] and "the recorded words" in out[code]["text"], out[code]["text"]
        assert "undefined" not in out[code]["text"]
    assert all("<b>x</b>" not in out[code]["html"] for code in ("harness.logged_out", "acp.brand_new_code"))
    assert "used every turn it was allowed" in out["end"] and "garuda run --resume s-1" in out["end"]


def test_every_code_with_its_own_words_is_one_garuda_records():
    source = (Path(STATIC_DIR) / "views_run.js").read_text(encoding="utf-8")
    table = source[source.index("var RUN_CAUSES = {"):source.index("function runCause(")]
    codes = re.findall(r'^  "?([\w.]+)"?: \{ short:', table, re.M)
    assert len(codes) > 15
    recorded = "\n".join(p.read_text(encoding="utf-8") for p in PACKAGE.rglob("*.py"))
    assert [c for c in codes if not re.search(rf"""["']{re.escape(c)}["']""", recorded)] == []


# --- the facts ------------------------------------------------------------------------------


def _two_facts_scenario(_root) -> None:
    out = _page(r"""
const fact = (r, name) => { const m = new RegExp('data-fact="' + name + '".*?</dd>').exec(context.runFactsHtml(r, null)); return m ? words(m[0].replace(/^[^>]*>/, "")) : null; };
const both = r => [fact(r, "outcome"), fact(r, "verification")];
console.log(JSON.stringify({done: both(row("completed")), passed: both(row("completed", {verification: {status: "passed", authority: "user-request"}})),
  bad: both(row("completed", {verification: {status: "failed", authority: "user-request"}})),
  self: both(row("completed", {self_check: {status: "passed"}})), live: both(row(null))}));""")
    assert out["done"] == ["Outcome Completed", "Verification Not verified"], f"facts: {out['done']}"
    assert out["self"] == out["done"], f"facts: a self-check read as verification: {out['self']}"
    assert out["passed"] == ["Outcome Completed", "Verification Passed"], f"facts: {out['passed']}"
    assert out["bad"] == ["Outcome Completed", "Verification Failed"], f"facts: {out['bad']}"
    assert out["live"] == ["Outcome Still working", None], f"facts: {out['live']}"


def test_outcome_and_verification_are_two_facts(tmp_path):
    assert_catches(_two_facts_scenario, Fault(
        "a completed run reads as verified",
        _plant("""runFactsHtml = (was => function (row, payload) {
          return was(row.state.outcome === "completed" ? Object.assign({}, row, {verification: {status: "passed"}}) : row, payload);
        })(runFactsHtml);"""), "facts:"), tmp_path)


def test_a_cost_nobody_recorded_is_unknown_and_a_reported_one_is_never_called_metered():
    out = _page(r"""
console.log(JSON.stringify({none: context.runCost(row("completed"), null),
  reported: context.runCost(row("completed", {runtime: "claude", reported_usage: {cost_usd: 0.2}}), null),
  flow: context.runCost(row("completed", {kind: "flow", step_reported_usage: {cost_usd: 0.2, cost_complete: false}}), null)}));""")
    assert out["none"][0] == "unknown"
    assert "not metered" in out["reported"][1] and out["reported"][0].startswith("$0.2")
    assert out["flow"][0].startswith("at least $")


# --- the timeline ---------------------------------------------------------------------------


def _failures_stand_alone_scenario(_root) -> None:
    out = _page(r"""
let n = 0;
const step = (name, args, more) => Object.assign({name, arguments: args, index: n, call_event_index: ++n, status: "ok", content: "fine"}, more || {});
const turn = (index, steps) => ({index, turn: index + 1, finished: true, phase_index: null, gates: [], model_calls: [{timestamp: ago(20), event_index: ++n, tool_steps: steps, content: ""}]});
const traj = {turns: [turn(0, [step("read_file", {path: "a.py"}), step("read_file", {path: "b.py"}), step("grep", {pattern: "x"})]),
  turn(1, [step("bash", {command: "true"}), step("bash", {command: "false"}, {status: "error", is_error: true, content: "boom"}), step("bash", {command: "ls"})]),
  turn(2, [step("bash", {command: "sleep 9"}, {status: "pending", content: null})])]};
const rows = context.runLogRows(traj, {live: false, lastIndex: 2});
console.log(JSON.stringify(rows.map(r => [(r.items || []).length, !!r.bad, r.items && r.items.length ? words(context.groupTitle(r.items)) : ""])));""")
    assert out[0] == [3, False, "Read 2 files, searched once"], f"rows: {out}"
    assert [r[1] for r in out[1:]] == [False, True, False, True], f"rows: a failure was grouped away: {out}"


def test_repeated_calls_are_one_row_and_a_failure_always_has_its_own(tmp_path):
    assert_catches(_failures_stand_alone_scenario, Fault(
        "a failed call joins the group around it",
        _plant("""runLogRows = (was => function (traj, ctx) {
          traj.turns.forEach(t => t.model_calls.forEach(c => c.tool_steps.forEach(s => { s.is_error = false; if (s.status === "error") s.status = "ok"; })));
          return was(traj, ctx);
        })(runLogRows);"""), "grouped away"), tmp_path)


def test_a_failed_runs_last_message_is_not_said_twice():
    out = _page(r"""
const same = row("failed", {final_message: "Model call failed: no key"}), other = row("failed", {final_message: "I got halfway."});
console.log(JSON.stringify([same, other].map(r => context.sessionResultHtml(r, null, null).includes('id="session-final"'))));""")
    assert out == [False, True]


def test_the_live_line_leaves_a_working_flows_verification_out():
    out = _page(r"""
const flow = row(null, {kind: "flow", agent: "build", runtime: "flow", model: "flow", flow: {name: "ship", steps: [{id: "a", attempts: []}], state: "running"},
  flow_progress: {step: "a", index: 1, total: 1, attempt: 1}});
console.log(JSON.stringify({facts: words(context.runFactsHtml(flow, null)), state: words(context.sessionEvidenceHtml(flow)),
  overview: words(context.sessionOverviewHtml(flow)), headline: context.runHeadline(flow, null)}));""")
    assert "Still working" in out["facts"] and "erification" not in out["facts"] + out["state"].split("Failure")[0]
    assert "outcome:" not in out["state"].split("Failure")[0]
    assert "Flow ship" in out["overview"] and "flow · flow" not in out["overview"] and "agent build" not in out["overview"]
    assert out["headline"][1] == "Step 1 of 1: a."


# --- a flow whose step asks -------------------------------------------------------------------


def _asking_scenario(_root) -> None:
    out = _page(r"""
const flow = more => row(null, Object.assign({kind: "flow", runtime: "flow", flow: {name: "docs", steps: []}}, more));
const said = r => ({status: context.runStatus(r), line: context.runHeadline(r, null).join(" ")});
console.log(JSON.stringify({
  asks: said(flow({steps_asking: [{session_id: "s-2", step: "check", live: 1}]})),
  elsewhere: said(flow({steps_asking: [{session_id: "s-2", step: "check", live: 0}]})),
  free: said(flow({steps_asking: []})),
  died: context.runStatus(flow({crashed: true, steps_asking: [{session_id: "s-2", step: "check", live: 1}]}))}));""")
    for case in ("asks", "elsewhere"):
        assert out[case] == {"status": "waiting", "line": "It is waiting for you. Step check needs an answer."}, (
            f"a waiting flow reads as working: {out[case]}")
    assert out["free"]["status"] == "working" and out["died"] == "crashed"


def test_a_flow_whose_step_asks_says_that_it_waits(tmp_path):
    assert_catches(_asking_scenario, Fault(
        "the page looks at the flow's own requests only",
        _plant("""runStatus = (was => row => was(Object.assign({}, row, {steps_asking: []})))(runStatus);"""),
        "reads as working"), tmp_path)


# --- run it again -----------------------------------------------------------------------------


def _run_again_scenario(_root) -> None:
    out = _page(r"""
context.STATE.config = {workspaces: [{index: 0, path: "/w"}]};
const flow = row("completed", {kind: "flow", runtime: "flow", workspace: "/w", flow: {name: "ship", steps: []}});
const page = more => Object.assign({id: "s-1", row: flow, stop: {}}, more);
const starter = Object.assign({}, flow, {starter_id: "run-flow"});
console.log(JSON.stringify({started: context.runActionsHtml(page({starter: starter})), other: context.runActionsHtml(page())}));""")
    assert 'id="flow-run-again"' in out["started"], "no way to run it again"
    assert 'id="flow-run-again"' not in out["other"]


def test_a_flow_the_dashboard_started_can_be_run_again_from_its_first_screen(tmp_path):
    """Which starter began a run is not on the session's row; it comes with the starter's record."""
    assert_catches(_run_again_scenario, Fault(
        "the actions look at the session's row only",
        _plant("""runActionsHtml = (was => page => was(Object.assign({}, page, {starter: null})))(runActionsHtml);"""),
        "no way to run it again"), tmp_path)
