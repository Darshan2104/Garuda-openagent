"""The combined requirements table of a parallel review group, and its gate (#1174)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import packaged
from garuda.flows import requirements as rq
from garuda.flows.engine import FlowRunner, StepResult

ROLES = {"reviewer": {"harness": "native", "model_id": "a/1"},
         "second-reviewer": {"harness": "native", "model_id": "b/1"},
         "lead": {"harness": "native", "model_id": "c/1", "write_policy": "no-edits"},
         "planner": {"harness": "native", "model_id": "d/1", "write_policy": "no-edits"}}

#: The two reviewers disagree on R2 only; R3 is in the first reviewer's ledger only.
FIRST = ("requirements:\n- R1 met: the endpoint exists; curl returns 200\n"
         "- R2 unmet: errors are logged; nothing is logged on 500\n"
         "- R3 met: docs updated; README section present\n"
         "findings:\n- [major] R2: the 500 handler swallows the error")
SECOND = ("requirements:\n- R1 met: the endpoint exists; checked the route\n"
          "- R2 met: errors are logged; logger.error in handler\n"
          "findings:\n- [nit] naming")
AGREED = "requirements:\n- R1 met: ok\n- R2 met: ok\n- R3 met: ok\nfindings:\n- none"
PLAN = ("requirements:\n- R1 (verified): add the endpoint\n- R2: log errors\n"
        "- R3: update the docs\nuncertainties:\n- R9 is not a requirement here\n")
PLAN_LEDGER = "Number your requirements ledger with the plan's requirement ids exactly"


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True, env=env)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "base"], check=True,
                   capture_output=True, env=env)
    path.chmod(0o755)
    return path


def _dual_review(**group) -> dict:
    flow = json.loads(json.dumps(packaged.FLOWS["dual-review"]))
    flow["steps"][0].update(group)
    return flow


def _planned(**group) -> dict:
    """dual-review with a plan step first, whose plan the group reads."""
    flow = _dual_review(inputs=["plan"], **group)
    flow["steps"].insert(0, {"id": "plan", "role": "planner", "write_policy": "no-edits",
                             "outputs": ["plan"]})
    return flow


def _runner(repo, launcher, flow, **kwargs):
    resolved = gy.resolve(gy.parse({"version": 1, "roles": ROLES,
                                    "flows": {"dual-review": flow}}), None)
    return FlowRunner(SessionStore(), repo, "dual-review", resolved.config["flows"]["dual-review"],
                      resolved, task="add the endpoint", launcher=launcher, **kwargs)


def _block(kind, body):
    return f'<garuda-artifact type="{kind}">\n{body}\n</garuda-artifact>'


class Script:
    """Each reviewer's findings by role; the planner writes ``plan``, the lead a summary."""

    def __init__(self, findings: dict[str, str], plan: str = PLAN):
        self.findings = findings
        self.plan = plan
        self.prompts: dict[str, str] = {}

    async def __call__(self, launch):
        self.prompts[launch.step_id] = launch.prompt
        if launch.role == "lead":
            return StepResult(str(uuid.uuid4()), True, _block("summary", "merged"))
        if launch.role == "planner":
            return StepResult(str(uuid.uuid4()), True, _block("plan", self.plan))
        return StepResult(str(uuid.uuid4()), True, _block("findings", self.findings[launch.role]))


def _show(monkeypatch, capsys, repo, flow_session) -> str:
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "flow", "show", flow_session, "--workspace", str(repo))
    assert code == 0, out
    return out


# --- the table --------------------------------------------------------------------------


def test_combine_without_a_plan_joins_ids_and_says_they_are_independent():
    table = rq.combine([("a", {"type": "findings", "digest": "d1"},
                         [("R1", "met", "x"), ("R2", "unmet", "y"), ("R3", "met", "z"),
                          ("R3", "unverified", "z again")]),
                        ("b", {"type": "findings", "digest": "d2"},
                         [("R1", "met", "x"), ("R2", "met", "y"), ("R10", "met", "w")]),
                        ("c", {"type": "findings", "digest": "d3"}, None)])
    assert table["basis"] == "independent" and table["unknown"] == []
    rows = {row["id"]: row for row in table["rows"]}
    assert list(rows) == ["R1", "R2", "R3", "R10"]  # id order, not text order
    assert rows["R1"]["statuses"] == {"a": "met", "b": "met", "c": "missing"}
    assert rows["R1"]["combined"] == "unverified" and not rows["R1"]["agree"]
    assert rows["R2"]["combined"] == "unmet"
    assert rows["R3"]["statuses"]["a"] == "unverified"  # a reviewer's own duplicate: strictest
    assert rows["R3"]["texts"] == {"a": "z"}
    assert table["counts"] == {"met": 0, "unmet": 1, "unverified": 3}
    assert [s["ledger"] for s in table["sources"]] == [True, True, False]
    assert rq.verify(table)
    assert not rq.verify({**table, "rows": table["rows"][:1]})
    assert rq.combine([("a", None, None), ("b", None, None)]) is None


def test_combine_with_a_plan_uses_its_ids_and_keeps_an_unknown_id_apart():
    plan = {"sources": [{"step": "plan", "digest": "p"}], "ids": ["R1", "R2", "R3"]}
    table = rq.combine([("a", {"type": "findings", "digest": "d1"},
                         [("R1", "met", "x"), ("R2", "unmet", "y")]),
                        ("b", {"type": "findings", "digest": "d2"},
                         [("R1", "met", "x"), ("R2", "met", "y"), ("R7", "unmet", "z" * 200)])],
                       plan)
    assert table["basis"] == "plan" and [r["id"] for r in table["rows"]] == ["R1", "R2", "R3"]
    r3 = table["rows"][2]
    assert r3["statuses"] == {"a": "missing", "b": "missing"} and r3["combined"] == "unverified"
    (unknown,) = table["unknown"]
    assert unknown["role"] == "b" and unknown["id"] == "R7" and unknown["status"] == "unmet"
    assert len(unknown["text"]) == rq.TEXT_CHARS  # cut
    assert rq.unmet(table) == ["R2"]  # R7 is never combined
    assert table["plan"]["ids"] == ["R1", "R2", "R3"] and rq.verify(table)


@pytest.mark.parametrize("text, ids", [
    (PLAN, ["R1", "R2", "R3"]),
    ("# Plan\nrequirements:\nFunctional:\n1. **R1**: a\n2. R2) b\n  detail line\n* `R4` c\n"
     "## Steps\n- R5 is mentioned later", ["R1", "R2", "R4"]),
    ("requirements:\n- R3 a\n- R3a b\n- R3ab no\n- R3A no", ["R3", "R3a"]),
    ("A plan without a ledger.\n- R1 do this", []),
    ("requirements:\n- add the endpoint\n- log errors\nuncertainties:\n- none", []),
])
def test_plan_ids_reads_the_plans_numbered_requirements(text, ids):
    assert rq.plan_ids(text) == ids


@pytest.mark.parametrize("text, kind, expected", [
    (FIRST, "findings", [("R1", "met"), ("R2", "unmet"), ("R3", "met")]),
    ("Overall fine.\n\nRequirements:\n* **R1** (met) works\n- r2 unverified: not run\nmore prose",
     "findings", [("R1", "met"), ("R2", "unverified")]),
    ("requirements: the task asks for an endpoint\n- R1 met: x", "findings", None),
    ("- [major] something is off", "findings", None),
    ("verdict: changes\nrequirements:\n- R1 unmet: x\nfindings:", "review", [("R1", "unmet")]),
    (json.dumps({"verdict": "approve", "findings": [],
                 "requirements": [{"id": "r4", "status": "met", "evidence": "e"}]}),
     "review", [("R4", "met")]),
    ("verdict: approve\nfindings:", "review", None),
])
def test_a_ledger_is_read_from_findings_and_reviews(text, kind, expected):
    found = rq.ledger(text, kind)
    assert (None if found is None else [(rid, status) for rid, status, _ in found]) == expected


# --- dual-review without a plan --------------------------------------------------------


async def test_dual_review_disagreeing_reviewers_show_both_statuses_and_combined_unmet(
        repo, monkeypatch, capsys):
    script = Script({"reviewer": FIRST, "second-reviewer": SECOND})
    result = await _runner(repo, script, _dual_review()).run()

    assert result.completed  # the gate is off by default: nothing stops
    group, merge = result.receipts
    table = group["requirements"]
    assert table["basis"] == "independent" and "plan" not in table
    row = next(r for r in table["rows"] if r["id"] == "R2")
    assert row["statuses"] == {"reviewer": "unmet", "second-reviewer": "met"}
    assert row["combined"] == "unmet" and row["agree"] is False
    assert row["texts"] == {"reviewer": "errors are logged; nothing is logged on 500",
                            "second-reviewer": "errors are logged; logger.error in handler"}
    r3 = next(r for r in table["rows"] if r["id"] == "R3")
    assert r3["statuses"]["second-reviewer"] == "missing" and r3["combined"] == "unverified"
    assert "requirements_gate" not in group
    # Bound to the artifacts it was read from.
    assert [s["digest"] for s in table["sources"]] == [o["digest"] for o in group["outputs"]]
    assert rq.verify(table)

    # Each reviewer was asked for a ledger (no plan: no shared-ids line); the lead gets
    # Garuda's table as a fact, outside the fenced findings, saying the ids are independent.
    member = script.prompts["reviews:reviewer"]
    assert "Start the findings block with `requirements:`" in member
    assert PLAN_LEDGER not in member
    lead = script.prompts["merge"]
    assert ("[garuda] - R2: unmet (reviewer unmet, second-reviewer met); "
            "the reviewers disagree") in lead
    assert "each reviewer chose its own ids from the task, so the same id may name" in lead
    assert "logger.error" not in lead.split("[garuda] Requirements across")[1]  # no ledger text
    assert lead.index("[garuda] Requirements across the parallel reviewers of step `reviews`") \
        > lead.rfind("</flow-input")
    assert merge["status"] == "done"

    # flow show (text and JSON) and flow export carry it.
    from garuda.flows import lookup
    from garuda.flows.trajectory import export_records

    out = _show(monkeypatch, capsys, repo, result.flow_session)
    assert ("requirements (combined from 2 reviewers' ledgers, strictest wins; ids chosen "
            "independently by each reviewer: the same id may name different requirements): "
            "1 met, 1 unmet, 1 unverified") in out
    assert ('    R2  unmet       reviewer unmet "errors are logged; nothing is logged on 500", '
            'second-reviewer met "errors are logged; logger.error in handler"  (disagree)') in out
    shown = lookup.shown(SessionStore(), result.flow_session)
    attempt = next(a for a in shown["attempts"] if a["step"] == "reviews")
    assert attempt["requirements"]["verified"] is True
    assert attempt["requirements"]["basis"] == "independent"
    assert attempt["requirements"]["rows"] == table["rows"]
    exported = [r for r in export_records(SessionStore(), result.flow_session)
                if r["record"] == "attempt" and r["step"] == "reviews"]
    assert exported[0]["requirements"]["counts"] == {"met": 1, "unmet": 1, "unverified": 1}


# --- with a plan -----------------------------------------------------------------------


async def test_a_group_reading_a_plan_shares_its_ids_and_keeps_unknown_ids_apart(
        repo, monkeypatch, capsys):
    second = SECOND.replace("findings:", "- R9 unmet: rate limiting; not in the plan\nfindings:")
    script = Script({"reviewer": FIRST, "second-reviewer": second})
    result = await _runner(repo, script, _planned()).run()

    assert result.completed
    plan, group, _ = result.receipts
    table = group["requirements"]
    assert table["basis"] == "plan"
    assert table["plan"] == {"sources": [{"step": "plan", "digest": plan["outputs"][0]["digest"]}],
                             "ids": ["R1", "R2", "R3"]}
    assert [r["id"] for r in table["rows"]] == ["R1", "R2", "R3"]
    assert table["rows"][2]["statuses"] == {"reviewer": "met", "second-reviewer": "missing"}
    assert table["unknown"] == [{"role": "second-reviewer", "id": "R9", "status": "unmet",
                                 "text": "rate limiting; not in the plan"}]
    assert table["counts"] == {"met": 1, "unmet": 1, "unverified": 1}  # R9 not counted
    assert PLAN_LEDGER in script.prompts["reviews:reviewer"]
    lead = script.prompts["merge"]
    assert "The rows are the plan's requirement ids" in lead
    assert ("[garuda] - second-reviewer listed R9, which the plan does not number: unmet "
            "(not combined)") in lead
    out = _show(monkeypatch, capsys, repo, result.flow_session)
    assert "strictest wins; ids from the plan (step plan)): 1 met, 1 unmet, 1 unverified" in out
    assert ('      unknown id: second-reviewer R9 unmet "rate limiting; not in the plan" '
            "(not in the plan; not combined)") in out


async def test_with_the_gate_on_an_unmet_plan_requirement_stops_and_resume_reviews_again(repo):
    flow = _planned(requirements_gate=True)
    script = Script({"reviewer": FIRST, "second-reviewer": SECOND})
    result = await _runner(repo, script, flow).run()

    assert result.stopped.code == rq.GATE_STOP == "flow.requirements_unmet"
    assert result.stopped.step == "reviews"
    assert "R2 (reviewer unmet, second-reviewer met)" in str(result.stopped)
    assert f"garuda flow resume {result.flow_session}" in str(result.stopped)
    assert "merge" not in script.prompts  # the lead never ran
    _, group = result.receipts
    assert group["status"] == "stopped" and group["requirements_gate"] == "stopped"
    assert group["stop"]["code"] == "flow.requirements_unmet"
    assert group["outputs"] == [] and all(m["outputs"] for m in group["members"])
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["flow_stop"]["code"] == "flow.requirements_unmet"

    # Resume: the plan (not workspace-bound) is read again, and the group runs again on
    # the workspace as it is; now it passes.
    script = Script({"reviewer": AGREED, "second-reviewer": AGREED})
    resumed = await _runner(repo, script, flow, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed
    assert "plan" not in script.prompts  # completed before: never run again
    groups = [r for r in resumed.receipts if r["step"] == "reviews"]
    assert [(g["attempt"], g["status"]) for g in groups] == [(1, "stopped"), (2, "done")]
    assert groups[1]["requirements_gate"] == "passed"
    assert groups[1]["requirements"]["basis"] == "plan"
    merge = next(r for r in resumed.receipts if r["step"] == "merge")
    # The lead reads the second attempt's findings, never the stopped one's.
    assert [i["digest"] for i in merge["inputs"]] == [o["digest"] for o in groups[1]["outputs"]]
    assert "[garuda] - R2: met (reviewer met, second-reviewer met)" in script.prompts["merge"]


async def test_with_the_gate_on_and_nothing_unmet_the_flow_continues(repo):
    script = Script({"reviewer": AGREED,
                     "second-reviewer": AGREED.replace("R3 met", "R3 unverified")})
    result = await _runner(repo, script, _planned(requirements_gate=True)).run()
    assert result.completed
    assert result.receipts[1]["requirements_gate"] == "passed"
    assert "merge" in script.prompts


async def test_with_the_gate_on_a_plan_without_ids_records_that_the_gate_did_not_run(
        repo, monkeypatch, capsys):
    script = Script({"reviewer": FIRST, "second-reviewer": SECOND},
                    plan="Add the endpoint, then log errors.")
    result = await _runner(repo, script, _planned(requirements_gate=True)).run()
    assert result.completed  # never a stop on ids that are not shared
    group = result.receipts[1]
    assert group["requirements"]["basis"] == "independent"
    assert group["requirements"]["plan"]["ids"] == []
    assert group["requirements_gate"] == "not_run"
    assert "plan numbers no requirements" in group["requirements_gate_reason"]
    out = _show(monkeypatch, capsys, repo, result.flow_session)
    assert "; gate not_run (the plan numbers no requirements" in out
    from garuda.flows import lookup

    attempt = next(a for a in lookup.shown(SessionStore(), result.flow_session)["attempts"]
                   if a["step"] == "reviews")
    assert attempt["requirements"]["gate"] == "not_run"


async def test_with_the_gate_on_and_no_ledger_the_gate_did_not_run(repo, monkeypatch, capsys):
    script = Script({"reviewer": "- [major] bug", "second-reviewer": "fine"})
    result = await _runner(repo, script, _planned(requirements_gate=True)).run()
    assert result.completed
    group = result.receipts[1]
    assert "requirements" not in group and group["requirements_gate"] == "not_run"
    assert group["requirements_gate_reason"] == "no reviewer wrote a requirements ledger"
    out = _show(monkeypatch, capsys, repo, result.flow_session)
    assert "requirements: no ledger; gate not_run (no reviewer wrote a requirements ledger)" in out


async def test_a_group_without_ledgers_is_unchanged(repo):
    script = Script({"reviewer": "- [major] bug in a.txt", "second-reviewer": "looks fine"})
    result = await _runner(repo, script, _dual_review()).run()
    assert result.completed
    group, _ = result.receipts
    assert "requirements" not in group and "requirements_gate" not in group
    assert "Requirements across" not in script.prompts["merge"]
    # The members were asked for a ledger; none wrote one, so nothing was built.
    assert "Start the findings block with `requirements:`" in script.prompts["reviews:reviewer"]
    from garuda.flows import lookup

    shown = lookup.shown(SessionStore(), result.flow_session)
    assert all("requirements" not in a for a in shown["attempts"])


async def test_a_table_that_does_not_match_its_digest_refuses_the_next_step(repo, monkeypatch):
    real = rq.combine

    def forged(members, plan=None):
        table = real(members, plan)
        table["rows"][1]["combined"] = "met"  # R2 was unmet
        return table

    monkeypatch.setattr(rq, "combine", forged)
    script = Script({"reviewer": FIRST, "second-reviewer": SECOND})
    result = await _runner(repo, script, _dual_review()).run()
    assert result.stopped.code == "flow.input_forged"
    assert "merge" not in script.prompts


# --- validation at load ----------------------------------------------------------------


def _load(steps):
    return gy.parse({"version": 1, "roles": {**ROLES, "coder": {"harness": "native"}},
                     "flows": {"f": {"steps": steps}}})


PLAN_STEP = {"id": "plan", "role": "planner", "write_policy": "no-edits", "outputs": ["plan"]}
GROUP = {"id": "reviews", "parallel": ["reviewer", "second-reviewer"], "inputs": ["plan"],
         "outputs": ["findings"]}


@pytest.mark.parametrize("steps, message", [
    ([{"id": "solo", "role": "reviewer", "outputs": ["findings"], "requirements_gate": True}],
     "only a parallel group takes requirements_gate"),
    ([PLAN_STEP, {**GROUP, "outputs": ["notes"], "requirements_gate": True}],
     "only a review or findings output carries"),
    ([PLAN_STEP, {**GROUP, "requirements_gate": "yes"}], "must be true or false"),
    ([{k: v for k, v in GROUP.items() if k != "inputs"} | {"requirements_gate": True}],
     "the gate needs the group to read a plan"),
    ([{"id": "build", "role": "coder", "outputs": ["plan", "patch"]},
      {**GROUP, "inputs": ["plan", "patch"], "requirements_gate": True}], "flow.input_stale"),
])
def test_the_gate_is_refused_where_it_means_nothing(steps, message):
    with pytest.raises(gy.GarudaConfigError, match=message):
        _load(steps)


def test_the_packaged_dual_review_cannot_take_the_gate():
    flow = _dual_review(requirements_gate=True)
    with pytest.raises(gy.GarudaConfigError, match="the gate needs the group to read a plan"):
        gy.parse({"version": 1, "roles": ROLES, "flows": {"dual-review": flow}})


def test_the_gate_is_kept_only_when_written():
    steps = _load([PLAN_STEP, {**GROUP, "requirements_gate": True}])["flows"]["f"]["steps"]
    assert steps[1]["requirements_gate"] is True
    assert "requirements_gate" not in _load([PLAN_STEP, GROUP])["flows"]["f"]["steps"][1]
    assert "requirements_gate" not in packaged.FLOWS["dual-review"]["steps"][0]


# --- the dashboard ---------------------------------------------------------------------


def test_the_dashboard_draws_the_table_escaped():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the shipped session renderer")
    from garuda.interfaces.web.http import STATIC_DIR

    plan = {"sources": [{"step": "plan", "digest": "p"}], "ids": ["R1", "R2"]}
    table = rq.combine([("reviewer", {"type": "findings", "digest": "d1"},
                         [("R1", "met", "a <i>b</i>"), ("R2", "unmet", "c")]),
                        ("<b>x</b>", {"type": "findings", "digest": "d2"},
                         [("R1", "met", "a"), ("R5", "unmet", "extra")])], plan)
    views = {"plan": rq.attempt_view({"requirements": table, "requirements_gate": "stopped"}),
             "independent": rq.attempt_view({"requirements": rq.combine(
                 [("r", None, [("R1", "met", "t")])])}),
             "noledger": rq.attempt_view({"requirements_gate": "not_run",
                                          "requirements_gate_reason": "no ledger <x>"})}
    script = r"""
const fs = require("fs"), vm = require("vm");
const context = vm.createContext({sessionStorage: {getItem: () => ""}, location: {hash: ""}});
for (const name of ["core.js", "views_sessions.js"]) {
  vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), context);
}
const views = JSON.parse(process.argv[2]);
const out = {};
for (const key of Object.keys(views)) out[key] = context.requirementsHtml(views[key]);
out.forged = context.requirementsHtml(Object.assign({}, views.plan, {verified: false}));
out.none = context.requirementsHtml(null);
console.log(JSON.stringify(out));
"""
    result = subprocess.run([node, "-e", script, str(STATIC_DIR), json.dumps(views)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert "1 met, 1 unmet, 0 unverified" in out["plan"] and "ids from the plan" in out["plan"]
    assert 'data-requirement="R2" data-disagree="true"' in out["plan"]
    assert "&lt;b&gt;x&lt;/b&gt;" in out["plan"] and "<b>x</b>" not in out["plan"]
    assert "a &lt;i&gt;b&lt;/i&gt;" in out["plan"]  # a reviewer's requirement text, escaped
    assert "not in the plan, not combined:" in out["plan"] and "R5 unmet (extra)" in out["plan"]
    assert 'data-chip="gate"' in out["plan"]
    assert "the same id may name different requirements" in out["independent"]
    assert "no ledger" in out["noledger"] and "no ledger &lt;x&gt;" in out["noledger"]
    assert "does not match its digest" in out["forged"] and "R1" not in out["forged"]
    assert out["none"] == ""


def test_combine_orders_sub_requirement_ids_after_their_parent():
    table = rq.combine([("a", {"type": "findings", "digest": "d1"},
                         [("R10", "met", "w"), ("R3a", "unmet", "x"), ("R3", "met", "y")]),
                        ("b", {"type": "findings", "digest": "d2"}, [("R3a", "met", "x")])])
    assert [row["id"] for row in table["rows"]] == ["R3", "R3a", "R10"]
    assert rq.verify(table)
