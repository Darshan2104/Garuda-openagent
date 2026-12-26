"""The ``triggers:`` block: strict, and the user's own file only (#1279)."""

import json
from pathlib import Path

import pytest

from garuda.config.agent_home import global_settings_path
from garuda.interfaces.main import build_parser
from garuda.interfaces.triggers_cli import run_triggers
from garuda.triggers import settings

GOOD = """
triggers:
  nightly-audit:
    on: {schedule: {at: "09:00", days: [mon, tue]}}
    flow: dual-review
    task: "Review yesterday's commits."
    workspace: ~/code/my-app
    isolation: worktree
"""


def _user(text: str) -> None:
    global_settings_path().write_text(text)


def _cli(*argv) -> int:
    return run_triggers(build_parser().parse_args(["triggers", *argv]))


def test_the_documented_block_is_read_and_a_plain_on_key_works():
    _user(GOOD)  # YAML 1.1 reads that plain `on` as true
    ((name, trigger),) = settings.load().items()
    assert (name, trigger.flow, trigger.isolation) == ("nightly-audit", "dual-review", "worktree")
    assert trigger.workspace == str(Path.home() / "code/my-app")
    assert (trigger.overlap, trigger.daily_limit) == ("skip", 24)
    assert trigger.source.describe(trigger.spec) == "at 09:00 mon, tue"


def test_no_file_or_no_block_is_no_triggers():
    assert settings.load() == {}
    _user("notify: null\n")
    assert settings.load() == {}


@pytest.mark.parametrize("change,message", [
    (("at: \"09:00\"", "at: 10:30"), "in quotes"),
    (("schedule:", "cron:"), "unknown source 'cron'"),
    (("flow: dual-review", "flow: ''"), "flow is required"),
    (("workspace: ~/code/my-app", "workspace: code/my-app"), "absolute path"),
    (("isolation: worktree", "isolation: docker"), "isolation must be one of"),
    (("isolation: worktree", "overlap: parallel"), "overlap must be one of"),
    (("isolation: worktree", "daily_limit: 0"), "daily_limit must be"),
    (("isolation: worktree", "daily_limit: true"), "daily_limit must be"),
    (("isolation: worktree", "missed: run_once"), "missed goes inside on.schedule"),
    (("isolation: worktree", "permissions: yolo"), "unknown key(s) permissions"),
    (("isolation: worktree", "flow: other"), "nightly-audit.flow is written twice"),
    (("nightly-audit:", "Nightly:"), "is not a trigger name"),
    (("nightly-audit:", "../x:"), "is not a trigger name"),
    (("on: {schedule", "on: {github: {}, schedule"), "must name one source"),
])
def test_anything_unclear_refuses_the_whole_block(change, message):
    assert change[0] in GOOD
    _user(GOOD.replace(*change))
    with pytest.raises(settings.TriggerSettingsError) as refused:
        settings.load()
    assert message in str(refused.value)


def test_two_triggers_of_one_name_and_two_blocks_are_refused():
    _user(GOOD + GOOD.replace("\ntriggers:\n", ""))
    with pytest.raises(settings.TriggerSettingsError, match="nightly-audit is written twice"):
        settings.load()
    _user(GOOD + GOOD)
    with pytest.raises(settings.TriggerSettingsError, match="two triggers blocks"):
        settings.load()


@pytest.mark.parametrize("folder", [".agent", ".garuda"])
@pytest.mark.parametrize("command", [["list"], ["enable"], ["test", "nightly-audit"],
                                     ["run", "nightly-audit"]])
def test_a_project_file_cannot_create_a_trigger(tmp_path, monkeypatch, capsys, folder, command):
    from garuda.runtime import user_timer

    monkeypatch.setattr(user_timer.subprocess, "run",
                        lambda *a, **k: pytest.fail("touched the timer"))
    (tmp_path / folder).mkdir()
    project = tmp_path / folder / "settings.yaml"
    project.write_text(GOOD)
    monkeypatch.chdir(tmp_path)
    assert settings.load() == {}
    assert _cli(*command) == 2
    said = capsys.readouterr().err
    assert "triggers.project_file" in said and str(project) in said
    assert "A project file cannot create a trigger" in said


def test_the_users_own_file_is_not_taken_for_a_project_file(tmp_path, monkeypatch):
    (tmp_path / ".agent").mkdir()
    own = tmp_path / ".agent" / "settings.yaml"
    own.write_text(GOOD)
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(own))
    assert settings.project_block(tmp_path) is None


def test_garuda_yaml_refuses_a_triggers_block():
    from garuda.config import garuda_yaml as gy

    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse({"version": 1, "triggers": {}})
    assert refused.value.code == "config.conflict"


def test_doctor_reports_a_bad_block_and_a_project_block(tmp_path):
    from garuda.interfaces.onboarding import doctor_report

    _user(GOOD.replace("flow: dual-review", ""))
    (found,) = [d for d in doctor_report(tmp_path) if d.code == "settings.invalid"]
    assert " triggers: " in found.message and "flow is required" in found.message
    _user("")
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "settings.yaml").write_text(json.dumps({"triggers": {}}))
    assert ("triggers.project_file", "error") in [
        (d.code, d.level) for d in doctor_report(tmp_path)]
