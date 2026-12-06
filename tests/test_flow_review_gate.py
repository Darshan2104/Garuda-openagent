"""Derived-severity review gate and the requirements ledger (#FRR).

Terminal-Bench evidence: in 13 failed trials the reviewer wrote the failing
defect down, tagged it minor or nit, and approved, because only a blocker or
major finding requested changes.
"""

import json

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import artifacts as art
from garuda.flows import review as rv
from tests.test_flow_review import Script, _config, _run, repo  # noqa: F401

LEDGER = ("verdict: approve\nrequirements:\n- R1 met: writes out.csv; ran ./check.sh, exit 0\n"
          "- R2 unmet: orders past their due date are kept\nfindings:\n- [nit] long function")


def test_the_ledger_parses_before_or_after_the_findings():
    first = rv.parse(LEDGER)
    assert first.requirements == [("R1", "met", "writes out.csv; ran ./check.sh, exit 0"),
                                  ("R2", "unmet", "orders past their due date are kept")]
    assert first.findings == [("nit", "long function")]
    after = rv.parse("verdict: approve\nfindings:\n- [nit] long function\nrequirements:\n"
                     "- r1 [met] ok\n- R2 (unverified) - no fixture to run")
    assert after.requirements == [("R1", "met", "ok"), ("R2", "unverified", "no fixture to run")]
    assert after.findings == [("nit", "long function")]
    assert rv.parse("verdict: approve\nrequirements:\nfindings:").requirements == []


@pytest.mark.parametrize("text", [
    "verdict: approve\nrequirements:\n- R1 done: ok",
    "verdict: approve\nrequirements: all fine",
    "verdict: approve\nfindings:\nrequirements:\n- R1 met: ok\n- [nit] x",
])
def test_an_unreadable_ledger_is_invalid(text):
    with pytest.raises(rv.ReviewInvalid):
        rv.parse(text)


def test_the_strict_gate_raises_a_minor_finding_about_a_failing_check():
    review = rv.gate(rv.parse("verdict: approve\nfindings:\n"
                              "- [minor] the speed test fails: 1632x against the 5000x gate\n"
                              "- [nit] typo in a comment"))
    assert not review.approved and review.verdict == "changes"
    assert review.findings[0][0] == "major" and review.findings[1][0] == "nit"
    assert review.gated == {"mode": "strict", "stated_verdict": "approve", "added": [],
                            "raised": [{"finding": 1, "from": "minor",
                                        "reason": "describes a failing check"}]}


def test_an_unmet_requirement_blocks_and_reaches_the_coder_as_a_finding():
    review = rv.gate(rv.parse(LEDGER))
    assert not review.approved
    assert ("major", "R2 unmet: orders past their due date are kept") in review.findings
    assert review.gated["added"] == ["R2"]
    # A finding that already cites R2 carries it; nothing is added twice.
    cited = rv.gate(rv.parse(LEDGER.replace("[nit] long function", "[minor] R2: late orders")))
    assert cited.gated["added"] == [] and cited.findings == [("major", "R2: late orders")]
    assert cited.gated["raised"][0]["reason"] == "cites unmet requirement R2"


@pytest.mark.parametrize("text", [
    "a docstring typo", "no test fails any more", "all checks pass", "R1: could be shorter",
    "the requirement is met, but the name is odd",
])
def test_the_strict_gate_leaves_harmless_findings_alone(text):
    review = rv.gate(rv.parse(f"verdict: approve\nrequirements:\n- R1 met: ok\nfindings:\n"
                              f"- [minor] {text}"))
    assert review.approved and review.gated is None


@pytest.mark.parametrize("text", [
    "would fail any hidden test that expects date-dependent resolution",
    "violates the requirement that every order completes by its due date",
    "the build fails on a clean checkout",
])
def test_the_strict_gate_reads_unmet_requirements_and_failing_checks(text):
    assert rv.blocking_reason(text)


def test_labels_keeps_the_stated_severity_and_strict_never_weakens():
    labels = rv.gate(rv.parse(LEDGER), "labels")
    assert labels.approved and labels.gated is None
    changes = rv.parse("verdict: changes\nfindings:\n- [major] the loop never ends")
    assert rv.gate(changes) is changes


def test_a_structured_review_carries_its_ledger():
    text = json.dumps({"version": 2, "verdict": "approve",
                       "requirements": [{"id": "R1", "status": "unmet", "evidence": "no csv"}],
                       "findings": [{"severity": "minor", "path": "a.py", "lines": None,
                                     "message": "header row", "evidence": "x", "verification": "y",
                                     "requirement": "r1"}]})
    review = rv.gate(rv.parse(text))
    assert review.requirements == [("R1", "unmet", "no csv")]
    assert review.findings[0][0] == "major" and review.findings[0][1].startswith("R1: a.py")
    assert review.gated["added"] == []
    with pytest.raises(rv.ReviewInvalid, match="requirement 1"):
        rv.parse(json.dumps({"version": 2, "verdict": "approve", "findings": [],
                             "requirements": [{"id": "1", "status": "met", "evidence": "x"}]}))


def test_the_gate_is_configured_on_the_review():
    flows = gy.parse(_config(gate="labels"))["flows"]["pbr"]["steps"]
    assert flows[1]["review"]["gate"] == "labels"
    # Unset stays unset, so an approval recorded before #FRR still matches its policy.
    assert "gate" not in gy.parse(_config())["flows"]["pbr"]["steps"][1]["review"]
    with pytest.raises(gy.GarudaConfigError, match="strict or labels"):
        gy.parse(_config(gate="lenient"))


MINOR_FAILING = "verdict: approve\nfindings:\n- [minor] the speed test fails at 1632x"
APPROVE = "verdict: approve\nfindings:"


async def test_by_default_an_approval_with_a_failing_check_gets_another_round(repo):  # noqa: F811
    script = Script([MINOR_FAILING, APPROVE])
    result = await _run(repo, script, _config(max_rounds=1)).run()

    assert result.completed
    assert [s for s, _ in script.sequence] == ["plan", "build", "review", "build", "review"]
    assert "[major] the speed test fails at 1632x" in script.prompts[("build", 2)]
    history = SessionStore().load_meta(result.flow_session)["review"]["history"]
    assert history[0]["verdict"] == "changes" and history[0]["approved"] is False
    assert history[0]["gate"]["stated_verdict"] == "approve"
    assert "gate" not in history[1]


async def test_labels_approves_it_as_before(repo):  # noqa: F811
    script = Script([MINOR_FAILING])
    result = await _run(repo, script, _config(max_rounds=1, gate="labels")).run()
    assert result.completed
    assert [s for s, _ in script.sequence] == ["plan", "build", "review"]


async def test_an_unmet_requirement_is_recorded_and_sent_back(repo):  # noqa: F811
    script = Script([LEDGER, APPROVE])
    result = await _run(repo, script, _config(max_rounds=1)).run()
    assert result.completed
    assert "R2 unmet: orders past their due date are kept" in script.prompts[("build", 2)]
    history = SessionStore().load_meta(result.flow_session)["review"]["history"]
    assert history[0]["requirements"][1] == ["R2", "unmet", "orders past their due date are kept"]


async def test_a_derived_change_still_counts_against_max_rounds(repo):  # noqa: F811
    """``max_rounds`` counts reruns: 0 means one pair, 2 means three (lake-temp-glm)."""
    script = Script([MINOR_FAILING])
    result = await _run(repo, script, _config(max_rounds=0)).run()
    assert result.stopped.code == "flow.review_changes_requested"
    assert [s for s, _ in script.sequence] == ["plan", "build", "review"]


async def test_each_role_is_told_its_part_of_the_ledger(repo):  # noqa: F811
    script = Script([APPROVE])
    await _run(repo, script, _config(max_rounds=0)).run()
    assert art.PLAN_RULES in script.prompts[("plan", 1)]
    assert art.PATCH_REPORT in script.prompts[("build", 1)]
    assert art.PLAN_RULES not in script.prompts[("build", 1)]
    review = script.prompts[("review", 1)]
    assert rv.FORMAT in review and "requirements:" in rv.FORMAT
    assert art.PATCH_REPORT not in review
