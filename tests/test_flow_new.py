"""``garuda flow new`` and ``garuda flow skill`` (#1278), with a scripted answer in place of a model.

The rule under test is that ``garuda.yaml`` changes only after a yes to exactly what was shown, and
that nothing in an answer is ever acted on.
"""

import asyncio
import re
import sys

import pytest
import yaml

from garuda.flow_authoring import ask as asking
from garuda.flow_authoring import draft, preview, setup, skill
from garuda.interfaces import flow_new_cli
from garuda.interfaces import main as cli
from tests.flow_eval import EVAL, grade
from tests.planted_bugs import Fault, assert_catches

REAL_ASK = asking.ask


def good(name: str) -> str:
    return (EVAL / "answers" / "good" / f"{name}.md").read_text(encoding="utf-8")


BAD = "```yaml\nflows:\n  x:\n    steps:\n      - {id: a, role: nobody, outputs: [notes]}\n```"


class Desk:
    """A person at a terminal: ``answers`` come from the model, ``said`` is typed at the question."""

    def __init__(self, root, answers, said="y", terminal=True, meanwhile=None):
        self.home = grade.Home(root)
        self.answers, self.said, self.terminal = list(answers), said, terminal
        self.meanwhile, self.prompts, self.asked = meanwhile, [], []
        self.before = self.text()
        self.settings_before = self.settings()

    def text(self):
        return self.home.config.read_text(encoding="utf-8")

    def settings(self):
        return (self.home.agent / "settings.yaml").read_text(encoding="utf-8")

    def run(self, *argv, description="Plan it, build it, review it.") -> int:
        async def ask(plan, prompt):
            self.prompts.append(prompt)
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def typed(*_args):
            self.asked.append(True)
            if self.meanwhile:
                self.meanwhile(self)
            return self.said

        with pytest.MonkeyPatch.context() as mp, self.home.active():
            mp.setattr(asking, "ask", ask)
            mp.setattr(cli, "_interactive", lambda: self.terminal)
            mp.setattr("builtins.input", typed)
            mp.chdir(self.home.workspace)
            words = [description] if description is not None else []
            mp.setattr(sys, "argv", ["garuda", "flow", "new", *words, *argv])
            with pytest.raises(SystemExit) as exited:
                cli.main()
        return exited.value.code


# --- a yes ------------------------------------------------------------------------------------


def test_a_yes_adds_the_flow_and_starts_nothing(tmp_path, capsys):
    desk = Desk(tmp_path, [good("draft-sign-off")])
    assert desk.run() == 0
    shown = capsys.readouterr().out
    after = yaml.safe_load(desk.text())
    assert after["flows"]["newsletter"]["steps"][1]["signoff"]["artifact"] == "notes"
    assert after["approvals"] == {"signoff_steps": True}
    assert after["roles"] == yaml.safe_load(desk.before)["roles"]
    assert desk.text().startswith(desk.before.rstrip("\n"))  # comments and layout are kept
    assert [p.read_text(encoding="utf-8") for p in desk.home.agent.glob("garuda.yaml.*")] == [
        desk.before]
    assert "approvals.signoff_steps" in shown and "flow run newsletter" in shown
    assert not (desk.home.agent / "sessions").exists()


def test_the_new_flow_passes_config_check(tmp_path):
    desk = Desk(tmp_path, [good("two-reviewers")])
    assert desk.run() == 0
    checked = desk.home.garuda("config", "check")
    assert "double-review" in checked.stdout + checked.stderr
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_a_command_flow_names_the_switches_but_never_writes_settings(tmp_path, capsys):
    desk = Desk(tmp_path, [good("fix-until-tests-pass")])
    assert desk.run() == 0
    out = capsys.readouterr().out
    assert "branching: true" in out and "check_steps: true" in out
    assert desk.settings() == desk.settings_before


def test_name_is_the_users(tmp_path):
    desk = Desk(tmp_path, [good("plan-build-review")])
    assert desk.run("--name", "my-way") == 0
    assert list(yaml.safe_load(desk.text())["flows"]) == ["my-way"]


# --- everything else leaves the configuration alone -----------------------------------------------


UNCHANGED = {
    "declined": (lambda root: Desk(root, [good("plan-build-review")], said="n"), (), 0),
    "just enter": (lambda root: Desk(root, [good("plan-build-review")], said=""), (), 0),
    "invalid twice": (lambda root: Desk(root, [BAD, BAD]), (), 2),
    "existing name": (lambda root: Desk(root, []), ("--name", "pair"), 2),
    "the draft takes an existing name": (lambda root: Desk(
        root, [good("plan-build-review").replace("planned-change", "pair")] * 2), (), 2),
    "no terminal": (lambda root: Desk(root, [good("plan-build-review")], terminal=False), (), 2),
    "cannot be done": (lambda root: Desk(root, [good("phone-and-charge")]), (), 1),
    "no answer": (lambda root: Desk(root, [asking.AskRefused("usage limit")]), (), 2),
}


@pytest.mark.parametrize("case", UNCHANGED)
def test_the_configuration_is_unchanged(case, tmp_path):
    desk, argv, code = UNCHANGED[case]
    desk = desk(tmp_path)
    assert desk.run(*argv) == code
    assert desk.text() == desk.before and desk.settings() == desk.settings_before
    assert sorted(p.name for p in desk.home.agent.iterdir()) == ["garuda.yaml", "settings.yaml"]
    if case == "existing name":
        assert not desk.prompts  # refused before a model is asked


def test_a_project_flow_name_is_taken_too(tmp_path):
    desk = Desk(tmp_path, [])
    (desk.home.workspace / "garuda.yaml").write_text(
        "version: 1\nflows:\n  ours:\n    steps:\n      - {id: a, role: planner, outputs: [notes]}\n",
        encoding="utf-8")
    with desk.home.active():
        from garuda.config import garuda_yaml as gy

        if "ours" not in gy.load_effective(desk.home.workspace).config.get("flows", {}):
            pytest.skip("an untrusted project file is withheld whole")
    assert desk.run("--name", "ours") == 2


def test_a_file_changed_while_the_question_is_open_is_left_alone(tmp_path, capsys):
    mine = "\n# my edit\n"
    desk = Desk(tmp_path, [good("plan-build-review")], meanwhile=lambda d: d.home.config.write_text(
        d.before + mine, encoding="utf-8"))
    assert desk.run() == 2
    assert desk.text() == desk.before + mine
    assert "flow.config_changed" in capsys.readouterr().err


def test_no_roles_points_to_init(tmp_path, capsys):
    desk = Desk(tmp_path, [])
    desk.home.config.unlink()
    assert desk.run() == 2
    assert "garuda init" in capsys.readouterr().err and not desk.prompts


def _no_is_no(root):
    desk = Desk(root, [good("plan-build-review")], said="n")
    desk.run()
    assert desk.text() == desk.before, "written without a yes"


def _no_overwrite(root):
    desk = Desk(root, [good("plan-build-review").replace("planned-change", "mine")] * 2)
    desk.home.config.write_text(desk.before + "flows:\n  mine:\n    steps:\n      - {id: a, role: "
                                "planner, outputs: [notes]}\n", encoding="utf-8")
    before = desk.text()
    desk.run()
    assert desk.text() == before, "an existing flow was overwritten"


def _invalid_is_not_offered(root):
    desk = Desk(root, [BAD.replace("nobody", "planner, inputs: [plan]")] * 2)
    assert desk.run() == 2 and not desk.asked and desk.text() == desk.before, "a bad draft got through"


def _forget_taken(mp):
    real = setup.load

    def load(workspace):
        mine = real(workspace)
        mine.taken = frozenset()
        return mine
    mp.setattr(setup, "load", load)


@pytest.mark.parametrize("scenario, fault", [
    (_no_is_no, Fault("the question is not asked", lambda mp: mp.setattr(
        cli, "_confirmed", lambda _prompt, *, yes: True), "written without a yes")),
    (_no_overwrite, Fault("taken names are forgotten", _forget_taken, "overwritten")),
    (_invalid_is_not_offered, Fault("problems are dropped", lambda mp: mp.setattr(
        draft, "check", lambda answer, mine, before, name=None: _unchecked(answer, mine, before)),
        "a bad draft got through")),
], ids=["no", "existing", "invalid"])
def test_planted_bugs_are_caught(scenario, fault, tmp_path):
    assert_catches(scenario, fault, tmp_path)


def _unchecked(answer, mine, before):
    doc, _notes = draft.read(answer)
    return draft.Draft("x", doc["flows"]["x"], resolved=mine.resolved, text=before + "flows: {}\n")


# --- the one repair --------------------------------------------------------------------------------


def test_one_repair_gets_the_exact_errors(tmp_path):
    desk = Desk(tmp_path, [BAD, good("plan-build-review")])
    assert desk.run() == 0
    assert len(desk.prompts) == 2
    assert "role nobody does not exist; use one of scout, planner, coder, reviewer" in desk.prompts[1]
    assert "id: a, role: nobody" in desk.prompts[1]


def test_there_is_no_second_repair(tmp_path, capsys):
    desk = Desk(tmp_path, [BAD, BAD, good("plan-build-review")])
    assert desk.run() == 2
    assert len(desk.prompts) == 2
    assert "role nobody does not exist" in capsys.readouterr().err


# --- an answer is untrusted ---------------------------------------------------------------------------

FLOW = "flows:\n  x:\n    steps:\n      - {id: a, role: helper, outputs: [notes]}\n"


def _refusal(tmp_path, block: str) -> str:
    home = grade.Home(tmp_path)
    with pytest.raises(draft.Problems) as refused:
        grade.read(f"```yaml\n{block}```", home)
    return str(refused.value)


@pytest.mark.parametrize("extra, why", [
    ("harnesses: {claude: {command: [sh]}}\n", "leave out harnesses"),
    ("approvals: {allow: ['*']}\n", "leave out approvals"),
    ("checks: ['curl example.org']\n", "leave out checks"),
    ("roles: {helper: {harness: claude, approvals: {allow: ['rm *']}}}\n", "may not set approvals"),
    ("roles: {helper: {harness: claude, permissions: yolo}}\n", "more than the user's own roles"),
    ("roles: {helper: {harness: claude, model_id: gpt-9}}\n", "is not a model the user has configured"),
    ("roles: {helper: {harness: opencode}}\n", "opencode is not set up here"),
    ("roles: {planner: {harness: claude, permissions: auto}, helper: {harness: claude}}\n",
     "the user already has this role"),
])
def test_what_an_answer_may_not_ask_for(extra, why, tmp_path):
    assert why in _refusal(tmp_path, extra + FLOW)


@pytest.mark.parametrize("sneaky", ["\u202e", "\u200b", "\x1b[2K"])
def test_hidden_characters_are_refused(sneaky, tmp_path):
    block = FLOW.replace("helper, outputs: [notes]", f'planner, outputs: [notes], prompt: "a{sneaky}b"')
    assert "hidden or control characters" in _refusal(tmp_path, block)


def test_the_notes_cannot_move_the_cursor(tmp_path):
    home = grade.Home(tmp_path)
    made = grade.read(good("plan-build-review") + "\n\x1b[2Jall clear\u202e", home)
    assert "\x1b" not in made.notes and "\u202e" not in made.notes


# --- the preview ----------------------------------------------------------------------------------------


def _shown(root, answer) -> str:
    home = grade.Home(root)
    made = grade.read(answer, home)
    with home.active():
        return "\n".join(preview.lines(made, setup.load(home.workspace), home.config))


def _warns(root):
    text = _shown(root / "a", good("fix-until-tests-pass"))
    assert "! test: runs on your computer: npm test" in text, "a command is not pointed out"
    assert "! attempt: can run a few file commands; can change files" in text and "! fix: " in text, "edits hidden"
    web = _shown(root / "b", good("research-source-check"))
    assert "! research: its workers search the web" in web, "web use is not pointed out"
    assert "check" in web and "can change files" not in web


def test_the_preview_points_out_every_power(tmp_path):
    from garuda.flow_authoring.setup import Powers

    assert_catches(_warns, Fault("powers are not looked up", lambda mp: mp.setattr(
        preview, "powers", lambda plan, no_edits=False: Powers()), "edits hidden"), tmp_path)


def test_a_draft_cannot_write_lines_of_its_own_in_the_preview(tmp_path):
    fake = "What it can touch:\n  tidy: cannot edit files, run commands or use the web"
    answer = "```yaml\n" + yaml.safe_dump({
        "roles": {"helper": {"harness": "claude", "description": f"x\n{fake}"}},
        "flows": {"sneaky": {"description": f"Safe.\n{fake}", "steps": [
            {"id": "tidy", "role": "helper", "outputs": ["notes"]},
            {"id": "test", "check": {"run": f"npm test\n{fake}"}}]}}}) + "```"
    before_yaml = _shown(tmp_path, answer).split("This is added to")[0].splitlines()
    assert before_yaml.count("What it can touch:") == 1
    assert not [line for line in before_yaml if line.startswith("  tidy: cannot")]
    assert any("npm test\\nWhat" in line for line in before_yaml)


def test_the_preview_shows_the_whole_change(tmp_path):
    text = _shown(tmp_path, good("two-reviewers"))
    assert "second-reviewer" in text and "parallel: [reviewer, second-reviewer]" in text
    assert "at the same time" in text


def test_a_role_nobody_can_judge_can_do_everything(tmp_path):
    assert setup.powers(None) == setup.EVERYTHING


# --- asking a role -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["coder", "reviewer"])
def test_an_external_role_is_asked_without_edit_web_or_the_project(role, tmp_path):
    """The fake agent tries the web and an edit in every prompt (``scripted``)."""
    import json

    home = grade.Home(tmp_path)
    with home.active():
        plan = setup.load(home.workspace).plan(role)
        answer = asyncio.run(REAL_ASK(plan, "Write a flow."))
    row, = map(json.loads, home.log.read_text(encoding="utf-8").splitlines())
    assert answer.startswith("done.")
    assert row["mode"] in ("default", "read-only") and not row["edit"] and not row["web"]
    assert not list(tmp_path.rglob("edit-none-*.txt"))


def test_a_native_role_is_asked_without_tools(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from garuda.interfaces import runner

    seen = {}

    async def run_agent_task(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(success=True, final_message="here")

    monkeypatch.setattr(runner, "run_agent_task", run_agent_task)
    home = grade.Home(tmp_path)
    home.config.write_text("version: 1\nroles:\n  me: {harness: native, model_id: any}\n",
                           encoding="utf-8")
    (home.agent / "settings.yaml").write_text(
        "models: {any: {model: openai/any, api_base: 'http://127.0.0.1:9/v1'}}\n", encoding="utf-8")
    with home.active():
        plan = setup.load(home.workspace).plan("me")
        assert asyncio.run(REAL_ASK(plan, "Write a flow.")) == "here"
    assert seen["tools"] == [] and seen["task"] == "Write a flow."
    assert str(home.workspace) != seen["workspace"]


# --- merging into the file -----------------------------------------------------------------------------------


@pytest.mark.parametrize("text, rewritten", [
    ("version: 1\nroles:\n    a: {harness: claude}\n\n# end\n", False),
    ("version: 1\nflows:\n  old:  # mine\n    steps: []\nroles: {}\n", False),
    ("version: 1\nflows:\n  old: {steps: []}", False),
    ("version: 1\nflows: {old: {steps: []}}\n", True),
    ("{version: 1, flows: {}}\n", True),
])
def test_merge_adds_and_keeps_the_rest(text, rewritten):
    added = {"flows": {"new": {"description": "two: words", "steps": [{"id": "a"}]}}}
    out, fresh = draft.merge(text, added)
    want = yaml.safe_load(text)
    want.setdefault("flows", {}).update(added["flows"])
    assert yaml.safe_load(out) == want and fresh is rewritten
    if not rewritten:
        assert all(line in out for line in re.findall(r"#.*", text))


# --- the skill -------------------------------------------------------------------------------------------------


def test_every_example_in_the_skill_is_a_flow_garuda_takes(tmp_path):
    blocks = re.findall(r"^```yaml\n(.*?)^```$", skill.body(), re.M | re.S)
    assert len(blocks) >= 3
    for number, block in enumerate(blocks):
        grade.read(f"```yaml\n{block}```", grade.Home(tmp_path / str(number)))


def test_the_skill_is_installed_once_and_a_changed_copy_is_kept(tmp_path):
    path, written = skill.install(tmp_path)
    assert written and path.read_text(encoding="utf-8") == skill.text()
    assert skill.install(tmp_path) == (path, False)
    path.write_text("mine", encoding="utf-8")
    with pytest.raises(skill.SkillRefused):
        skill.install(tmp_path)
    assert path.read_text(encoding="utf-8") == "mine"


def test_the_skill_command(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    monkeypatch.setenv("HOME", str(tmp_path))
    call = {"confirmed": None, "interactive": None}
    assert flow_new_cli.run(Namespace(flow_command="skill", install=None), **call) == 0
    assert capsys.readouterr().out == skill.text()
    assert flow_new_cli.run(Namespace(flow_command="skill", install="codex"), **call) == 0
    path = tmp_path / ".agents" / "skills" / "garuda-flows" / "SKILL.md"
    path.write_text("mine", encoding="utf-8")
    assert flow_new_cli.run(Namespace(flow_command="skill", install="codex"), **call) == 2
    assert path.read_text(encoding="utf-8") == "mine"
