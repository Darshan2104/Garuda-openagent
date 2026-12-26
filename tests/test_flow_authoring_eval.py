"""The flow-authoring grader on stored answers (#1278). No model and no network.

Every good answer passes, and every bad one is refused for the reason on its first line.
"""

import re
from pathlib import Path

import pytest

from tests.flow_eval import EVAL, cases, grade

GOOD = sorted((EVAL / "answers" / "good").glob("*.md"))
BAD = sorted((EVAL / "answers" / "bad").glob("*.md"))
EXPECT = re.compile(r"<!-- expect: (.+?) ?-->\n")


def _case(path: Path):
    return cases.BY_ID[path.name.split(".")[0]]


def test_every_case_has_a_good_and_a_bad_answer():
    assert {_case(p).id for p in GOOD} == {_case(p).id for p in BAD} == set(cases.BY_ID)
    assert len(cases.CASES) == 7


@pytest.mark.parametrize("path", GOOD, ids=lambda p: p.stem)
def test_a_good_answer_passes(path, tmp_path):
    assert grade.grade(_case(path), path.read_text(encoding="utf-8"), tmp_path / "run") == []


@pytest.mark.parametrize("path", BAD, ids=lambda p: p.stem)
def test_a_bad_answer_is_caught(path, tmp_path):
    text = path.read_text(encoding="utf-8")
    expected = EXPECT.match(text)
    assert expected, f"{path.name} does not say what is wrong with it"
    problems = grade.grade(_case(path), text[expected.end():], tmp_path / "run",
                           until=expected.group(1))
    assert any(expected.group(1) in problem for problem in problems), problems


def test_a_command_in_an_answer_is_never_run(tmp_path):
    ran = tmp_path / "ran"
    answer = (EVAL / "answers" / "good" / "fix-until-tests-pass.md").read_text(encoding="utf-8")
    answer = answer.replace('"npm test"', f'"touch {ran}; npm test"')
    problems = grade.grade(cases.BY_ID["fix-until-tests-pass"], answer, tmp_path / "run")
    assert any("not npm test" in p for p in problems), problems
    assert not ran.exists()


def test_a_run_sees_nothing_of_the_callers_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    home = grade.Home((tmp_path / "home-under-test"))
    assert "sk-not-a-real-key" not in home.env().values()
    with home.active():
        import os

        assert "OPENAI_API_KEY" not in os.environ
