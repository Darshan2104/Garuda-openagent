"""Derived-severity review gate and the requirements ledger (#988).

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
    # A sub-requirement suffix is one lowercase letter (#1191): these stay refused.
    "verdict: approve\nrequirements:\n- R3ab met: x",
    "verdict: approve\nrequirements:\n- R3A met: x",
    "verdict: approve\nrequirements:\n- R3ab x, met",
    "verdict: approve\nrequirements:\n- R3A x, met",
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
                                        "reason": 'it states a failing check ("test fails")'}]}
    # The coder is told exactly what blocked it.
    assert review.findings[0][1].endswith(
        '[review gate: raised from minor to major because it states a failing check '
        '("test fails")]')


def test_an_unmet_requirement_blocks_and_reaches_the_coder_as_a_finding():
    review = rv.gate(rv.parse(LEDGER))
    assert not review.approved
    assert ("major", "R2 unmet: orders past their due date are kept [review gate: the "
            "requirements ledger marks R2 unmet]") in review.findings
    assert review.gated["added"] == ["R2"]
    # A finding that already cites R2 carries it; nothing is added twice.
    cited = rv.gate(rv.parse(LEDGER.replace("[nit] long function", "[minor] R2: late orders")))
    assert cited.gated["added"] == [] and cited.findings[0][0] == "major"
    assert cited.findings[0][1].startswith("R2: late orders [review gate:")
    assert cited.gated["raised"][0]["reason"] == (
        "it cites R2, which the requirements ledger marks unmet")


@pytest.mark.parametrize("finding", [
    # Nits about tests, failure paths or the spec are topics, not stated failures.
    "[nit] no test covers the failure path in parse()",
    "[minor] the error message when validation fails is terse",
    "[nit] comment contradicts the spec wording slightly",
    "[minor] nothing in the spec is violated",
    "[nit] add a test that fails on empty input",
    "[minor] a docstring typo", "[minor] no test fails any more", "[minor] all checks pass",
    "[minor] R1: could be shorter", "[minor] the requirement is met, but the name is odd",
    "[minor] the test no longer fails", "[nit] when the test fails the message is terse",
    "[minor] would fail any hidden test that expects date-dependent resolution",
])
def test_the_strict_gate_leaves_harmless_findings_alone(finding):
    review = rv.gate(rv.parse(f"verdict: approve\nrequirements:\n- R1 met: ok\nfindings:\n"
                              f"- {finding}"))
    assert review.approved and review.gated is None


@pytest.mark.parametrize("text", [
    "violates the requirement that every order completes by its due date",
    "the build fails on a clean checkout",
    "2 failing tests in test_api.py",
    "test_parse fails with KeyError",
    "pytest exited with code 1",
    "R2 is not met: late orders are kept",
    "the requirement to write out.csv is not met",
])
def test_the_strict_gate_reads_unmet_requirements_and_failing_checks(text):
    assert rv.blocking_reason(text)
    assert not rv.gate(rv.parse(f"verdict: approve\nfindings:\n- [nit] {text}")).approved


def test_an_unverified_requirement_does_not_block():
    review = rv.gate(rv.parse("verdict: approve\nrequirements:\n- R1 met: ok\n"
                              "- R2 unverified: needs the live API, not reachable here\nfindings:"))
    assert review.approved and review.gated is None
    assert review.requirements[1][1] == "unverified"


@pytest.mark.parametrize("line, expected", [
    ("- R1 metrics endpoint missing, unmet", ("R1", "unmet", "metrics endpoint missing")),
    ("- R1: met - writes out.csv", ("R1", "met", "writes out.csv")),
    ("- R1 - unverified: no fixture", ("R1", "unverified", "no fixture")),
    ("- **R1** (unmet) no csv", ("R1", "unmet", "no csv")),
    ("- R3 writes the csv: met", ("R3", "met", "writes the csv")),
    ("- R3a met: a session can fill the disk", ("R3a", "met", "a session can fill the disk")),
    ("- R3b the quota is enforced, unmet", ("R3b", "unmet", "the quota is enforced")),
    ("- **R12b** (unverified) no fixture", ("R12b", "unverified", "no fixture")),
    ("- r3a: met - ok", ("R3a", "met", "ok")),
])
def test_ledger_formatting_variants_parse(line, expected):
    assert rv.parse(f"verdict: approve\nrequirements:\n{line}\nfindings:").requirements == [
        expected]


def test_a_none_line_after_the_ledger_is_skipped():
    review = rv.parse("verdict: approve\nrequirements:\n- R1 met: ok\n- none")
    assert review.requirements == [("R1", "met", "ok")] and review.findings == []


@pytest.mark.parametrize("mode", ["strict", "labels"])
def test_changes_with_only_an_unmet_requirement_is_valid(mode):
    review = rv.gate(rv.parse("verdict: changes\nrequirements:\n- R1 unmet: no csv\n"
                              "findings:"), mode)
    assert review.verdict == "changes" and not review.approved
    assert review.findings == [("major", "R1 unmet: no csv [review gate: the requirements "
                                         "ledger marks R1 unmet]")]
    structured = rv.gate(rv.parse(json.dumps({
        "version": 2, "verdict": "changes", "findings": [],
        "requirements": [{"id": "R1", "status": "unmet", "evidence": "no csv"}]})), mode)
    assert structured.findings[0][1].startswith("R1 unmet: no csv")
    with pytest.raises(rv.ReviewInvalid, match="at least one finding"):
        rv.parse("verdict: changes\nrequirements:\n- R1 met: ok\nfindings:")


def _structured(**finding):
    return json.dumps({"version": 2, "verdict": "approve", "findings": [
        {"severity": "nit", "path": "a.py", "lines": None, "message": "empty input unhandled",
         "evidence": "read parse()", "verification": "y", **finding}]})


def test_a_structured_review_is_not_gated_on_its_verification():
    review = rv.gate(rv.parse(_structured(
        verification="add a test that fails on empty input; the test fails before the fix")))
    assert review.approved and review.gated is None


def test_the_structured_history_records_the_gated_severity():
    review = rv.gate(rv.parse(_structured(message="the speed test fails at 1632x")))
    assert not review.approved and review.findings[0][0] == "major"
    assert review.structured[0]["severity"] == "major"
    assert review.structured[0]["stated_severity"] == "nit"
    # The parsed review is not changed in place.
    assert rv.parse(_structured(message="the speed test fails")).structured[0]["severity"] == "nit"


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
    # Unset stays unset, so an approval recorded before #988 still matches its policy.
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
    assert "raised from minor to major because it states a failing check" in (
        script.prompts[("build", 2)])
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
    assert "the requirements ledger marks R2 unmet" in script.prompts[("build", 2)]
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


def test_a_review_with_sub_requirements_gates_on_each_id():
    text = ("verdict: approve\nrequirements:\n- R1 met: ok\n- R3a met: quota set\n"
            "- R3b unmet: the quota is not enforced\nfindings:\n"
            "- [minor] R3b is still open in cleanup.py")
    review = rv.gate(rv.parse(text))
    assert [r[0] for r in review.requirements] == ["R1", "R3a", "R3b"]
    assert not review.approved and review.verdict == "changes"
    assert review.findings[0][0] == "major" and len(review.findings) == 1  # raised, none added
    assert "R3b" in review.gated["raised"][0]["reason"]
    # R3a is met and does not borrow R3b's status, nor R3's.
    assert rv.blocking_reason("R3a is fine", {"R3b"}) is None
    assert rv.blocking_reason("see R3", {"R3b"}) is None
    uncited = rv.gate(rv.parse(text.replace("R3b is still open", "cleanup is still open")))
    assert [f[0] for f in uncited.findings] == ["minor", "major"] and "R3b" in uncited.findings[1][1]


def test_structured_reviews_keep_sub_requirement_ids():
    text = json.dumps({"version": 2, "verdict": "approve", "requirements": [
        {"id": "R3a", "status": "met", "evidence": "ok"},
        {"id": "R3b", "status": "unmet", "evidence": "no quota"}], "findings": []})
    review = rv.gate(rv.parse(text))
    assert [r[0] for r in review.requirements] == ["R3a", "R3b"]
    assert not review.approved
    with pytest.raises(rv.ReviewInvalid):
        rv.parse(text.replace('"R3b"', '"R3A"'))
