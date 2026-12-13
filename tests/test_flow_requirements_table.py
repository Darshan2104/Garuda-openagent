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
         "lead": {"harness": "native", "model_id": "c/1", "write_policy": "no-edits"}}

#: The two reviewers disagree on R2 only; R3 is in the first reviewer's ledger only.
FIRST = ("requirements:\n- R1 met: the endpoint exists; curl returns 200\n"
         "- R2 unmet: errors are logged; nothing is logged on 500\n"
         "- R3 met: docs updated; README section present\n"
         "findings:\n- [major] R2: the 500 handler swallows the error")
SECOND = ("requirements:\n- R1 met: the endpoint exists; checked the route\n"
          "- R2 met: errors are logged; logger.error in handler\n"
          "findings:\n- [nit] naming")
AGREED = "requirements:\n- R1 met: ok\n- R2 met: ok\n- R3 met: ok\nfindings:\n- none"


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


def _runner(repo, launcher, flow, **kwargs):
    resolved = gy.resolve(gy.parse({"version": 1, "roles": ROLES,
                                    "flows": {"dual-review": flow}}), None)
    return FlowRunner(SessionStore(), repo, "dual-review", resolved.config["flows"]["dual-review"],
                      resolved, task="add the endpoint", launcher=launcher, **kwargs)


def _block(kind, body):
    return f'<garuda-artifact type="{kind}">\n{body}\n</garuda-artifact>'


class Script:
    """Each reviewer's findings by role; the lead writes a summary. Records prompts."""

    def __init__(self, findings: dict[str, str]):
        self.findings = findings
        self.prompts: dict[str, str] = {}

    async def __call__(self, launch):
        self.prompts[launch.step_id] = launch.prompt
        if launch.role == "lead":
            return StepResult(str(uuid.uuid4()), True, _block("summary", "merged"))
        return StepResult(str(uuid.uuid4()), True, _block("findings", self.findings[launch.role]))


# --- the table --------------------------------------------------------------------------


def test_combine_takes_the_strictest_status_and_counts_a_missing_one_as_unverified():
    table = rq.combine([("a", {"type": "findings", "digest": "d1"},
                         [("R1", "met"), ("R2", "unmet"), ("R3", "met"), ("R3", "unverified")]),
                        ("b", {"type": "findings", "digest": "d2"},
                         [("R1", "met"), ("R2", "met"), ("R10", "met")]),
                        ("c", {"type": "findings", "digest": "d3"}, None)])
    rows = {row["id"]: row for row in table["rows"]}
    assert list(rows) == ["R1", "R2", "R3", "R10"]  # id order, not text order
    assert rows["R1"]["statuses"] == {"a": "met", "b": "met", "c": "missing"}
    assert rows["R1"]["combined"] == "unverified" and not rows["R1"]["agree"]
    assert rows["R2"]["combined"] == "unmet"
    assert rows["R3"]["statuses"]["a"] == "unverified"  # a reviewer's own duplicate: strictest
    assert table["counts"] == {"met": 0, "unmet": 1, "unverified": 3}
    assert [s["ledger"] for s in table["sources"]] == [True, True, False]
    assert rq.verify(table)
    assert not rq.verify({**table, "rows": table["rows"][:1]})
    assert rq.combine([("a", None, None), ("b", None, None)]) is None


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
    assert rq.ledger(text, kind) == expected


# --- dual-review: the acceptance -------------------------------------------------------


async def test_dual_review_disagreeing_reviewers_show_both_statuses_and_combined_unmet(
        repo, monkeypatch, capsys):
    script = Script({"reviewer": FIRST, "second-reviewer": SECOND})
    result = await _runner(repo, script, _dual_review()).run()

    assert result.completed  # the gate is off by default: nothing stops
    group, merge = result.receipts
    table = group["requirements"]
    row = next(r for r in table["rows"] if r["id"] == "R2")
    assert row == {"id": "R2", "statuses": {"reviewer": "unmet", "second-reviewer": "met"},
                   "combined": "unmet", "agree": False}
    r3 = next(r for r in table["rows"] if r["id"] == "R3")
    assert r3["statuses"]["second-reviewer"] == "missing" and r3["combined"] == "unverified"
    assert "requirements_gate" not in group
    # Bound to the artifacts it was read from.
    assert [s["digest"] for s in table["sources"]] == [o["digest"] for o in group["outputs"]]
    assert rq.verify(table)

    # Each reviewer was asked for a ledger; the lead gets Garuda's table as a fact,
    # outside the fenced findings.
    assert rq.ledger(rq.fact("reviews", table), "findings") is None
    assert "Start the findings block with `requirements:`" in script.prompts["reviews:reviewer"]
    lead = script.prompts["merge"]
    fact = ("[garuda] - R2: unmet (reviewer unmet, second-reviewer met); "
            "the reviewers disagree")
    assert fact in lead
    last_fence = max(lead.rfind("</flow-input"), lead.rfind("</garuda-fence"))
    assert lead.index("[garuda] Requirements across the parallel reviewers of step `reviews`") \
        > last_fence
    assert merge["status"] == "done"

    # flow show (text and JSON) and flow export carry it.
    from garuda.flows import lookup
    from garuda.flows.trajectory import export_records
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                      "--workspace", str(repo))
    assert code == 0, out
    assert ("    requirements (combined from 2 reviewers' ledgers, strictest wins): "
            "1 met, 1 unmet, 1 unverified") in out
    assert "    R2  unmet       reviewer unmet, second-reviewer met  (disagree)" in out
    shown = lookup.shown(SessionStore(), result.flow_session)
    attempt = next(a for a in shown["attempts"] if a["step"] == "reviews")
    assert attempt["requirements"]["verified"] is True
    assert attempt["requirements"]["rows"] == table["rows"]
    exported = [r for r in export_records(SessionStore(), result.flow_session)
                if r["record"] == "attempt" and r["step"] == "reviews"]
    assert exported[0]["requirements"]["counts"] == {"met": 1, "unmet": 1, "unverified": 1}


async def test_with_the_gate_on_an_unmet_requirement_stops_and_resume_reviews_again(repo):
    flow = _dual_review(requirements_gate=True)
    script = Script({"reviewer": FIRST, "second-reviewer": SECOND})
    result = await _runner(repo, script, flow).run()

    assert result.stopped.code == rq.GATE_STOP == "flow.requirements_unmet"
    assert result.stopped.step == "reviews"
    assert "R2 (reviewer unmet, second-reviewer met)" in str(result.stopped)
    assert f"garuda flow resume {result.flow_session}" in str(result.stopped)
    assert "merge" not in script.prompts  # the lead never ran
    (group,) = result.receipts
    assert group["status"] == "stopped" and group["requirements_gate"] == "stopped"
    assert group["stop"]["code"] == "flow.requirements_unmet"
    assert group["outputs"] == [] and all(m["outputs"] for m in group["members"])
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["flow_stop"]["code"] == "flow.requirements_unmet"

    # Resume: the group runs again on the workspace as it is; now it passes.
    script = Script({"reviewer": AGREED, "second-reviewer": AGREED})
    resumed = await _runner(repo, script, flow, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed
    groups = [r for r in resumed.receipts if r["step"] == "reviews"]
    assert [(g["attempt"], g["status"]) for g in groups] == [(1, "stopped"), (2, "done")]
    assert groups[1]["requirements_gate"] == "passed"
    merge = next(r for r in resumed.receipts if r["step"] == "merge")
    # The lead reads the second attempt's findings, never the stopped one's.
    assert [i["digest"] for i in merge["inputs"]] == [o["digest"] for o in groups[1]["outputs"]]
    assert "[garuda] - R2: met (reviewer met, second-reviewer met)" in script.prompts["merge"]


async def test_with_the_gate_on_and_nothing_unmet_the_flow_continues(repo):
    script = Script({"reviewer": AGREED, "second-reviewer": AGREED.replace("R3 met", "R3 unverified")})
    result = await _runner(repo, script, _dual_review(requirements_gate=True)).run()
    assert result.completed
    assert result.receipts[0]["requirements_gate"] == "passed"
    assert "merge" in script.prompts


async def test_a_group_without_ledgers_is_unchanged(repo):
    script = Script({"reviewer": "- [major] bug in a.txt", "second-reviewer": "looks fine"})
    result = await _runner(repo, script, _dual_review(requirements_gate=True)).run()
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

    def forged(members):
        table = real(members)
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


GROUP = {"id": "reviews", "parallel": ["reviewer", "second-reviewer"], "outputs": ["findings"]}


@pytest.mark.parametrize("step, message", [
    ({"id": "solo", "role": "reviewer", "outputs": ["findings"], "requirements_gate": True},
     "only a parallel group takes requirements_gate"),
    ({**GROUP, "outputs": ["notes"], "requirements_gate": True},
     "only a review or findings output carries"),
    ({**GROUP, "requirements_gate": "yes"}, "must be true or false"),
])
def test_the_gate_is_refused_where_it_means_nothing(step, message):
    with pytest.raises(gy.GarudaConfigError, match=message):
        _load([step])


def test_the_gate_is_refused_on_a_group_that_reviews_an_earlier_patch():
    with pytest.raises(gy.GarudaConfigError, match="flow.input_stale"):
        _load([{"id": "build", "role": "coder", "outputs": ["patch"]},
               {**GROUP, "inputs": ["patch"], "requirements_gate": True}])


def test_the_gate_is_kept_only_when_written():
    steps = _load([{**GROUP, "requirements_gate": True}])["flows"]["f"]["steps"]
    assert steps[0]["requirements_gate"] is True
    assert "requirements_gate" not in _load([GROUP])["flows"]["f"]["steps"][0]
    assert "requirements_gate" not in packaged.FLOWS["dual-review"]["steps"][0]


# --- the dashboard ---------------------------------------------------------------------


def test_the_dashboard_draws_the_table_escaped():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the shipped session renderer")
    from garuda.interfaces.web.http import STATIC_DIR

    table = rq.combine([("reviewer", {"type": "findings", "digest": "d1"},
                         [("R1", "met"), ("R2", "unmet")]),
                        ("<b>x</b>", {"type": "findings", "digest": "d2"}, [("R1", "met")])])
    view = rq.attempt_view({"requirements": table, "requirements_gate": "stopped"})
    script = r"""
const fs = require("fs"), vm = require("vm");
const context = vm.createContext({sessionStorage: {getItem: () => ""}, location: {hash: ""}});
for (const name of ["core.js", "views_sessions.js"]) {
  vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), context);
}
const view = JSON.parse(process.argv[2]);
console.log(JSON.stringify({table: context.requirementsHtml(view),
  forged: context.requirementsHtml(Object.assign({}, view, {verified: false})),
  none: context.requirementsHtml(null)}));
"""
    result = subprocess.run([node, "-e", script, str(STATIC_DIR), json.dumps(view)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert "1 met, 1 unmet, 0 unverified" in out["table"]
    assert 'data-requirement="R2" data-disagree="true"' in out["table"]
    assert "&lt;b&gt;x&lt;/b&gt;" in out["table"] and "<b>x</b>" not in out["table"]
    assert 'data-chip="gate"' in out["table"]
    assert "does not match its digest" in out["forged"] and "R1" not in out["forged"]
    assert out["none"] == ""
