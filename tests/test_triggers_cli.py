"""``garuda triggers`` with real processes: the installed wrapper, a tick, a flow (#1279).

The flow is one check step, so no model runs. Only the crontab and launchctl are fakes.
"""

import json
import os
import plistlib
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.config.agent_home import global_settings_path
from garuda.core.sessions import SessionStore
from garuda.interfaces.main import build_parser
from garuda.interfaces.triggers_cli import run_triggers
from garuda.runtime import user_timer
from garuda.triggers import timer, view
from garuda.triggers.store import TriggerStore, default_root


class Cron:
    """The user's crontab, in memory. Every other command really runs."""

    def __init__(self, content="MAILTO=me\n5 4 * * * /bin/other\n"):
        self.content, self._run = content, subprocess.run

    def run(self, argv, **options):
        if argv == ["crontab", "-l"]:
            return subprocess.CompletedProcess(argv, 0, self.content, "")
        if argv == ["crontab", "-"]:
            self.content = options["input"]
            return subprocess.CompletedProcess(argv, 0, "", "")
        return self._run(argv, **options)


@pytest.fixture
def cron(monkeypatch):
    found = Cron()
    monkeypatch.setattr(user_timer.subprocess, "run", found.run)
    monkeypatch.setattr(timer, "default_backend", lambda: "cron")
    return found


@pytest.fixture
def home(tmp_path, monkeypatch, cron):
    """A user with one trigger; the flow's command is ``step.sh`` in the workspace."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(mode=0o700)
    work = tmp_path / "work"
    work.mkdir()
    (work / "step.sh").write_text("echo ran >> ran.txt\n")
    monkeypatch.chdir(tmp_path)
    write_settings(work)
    gy.user_path().write_text("version: 1\nflows:\n  probe:\n    steps:\n"
                              "      - {id: look, check: {run: 'sh step.sh'}}\n")
    return work


def write_settings(work: Path, *, flow="probe", extra="", trigger="") -> None:
    now = time.strftime("%H:%M")
    global_settings_path().write_text(
        "flows: {branching: true, check_steps: true}\n" + extra +
        f"triggers:\n  audit:\n    on: {{schedule: {{at: '{now}'}}}}\n    flow: {flow}\n"
        f"    task: Look at it.\n    workspace: {work}\n{trigger}")


def cli(*argv) -> int:
    return run_triggers(build_parser().parse_args(["triggers", *argv]))


def make_due() -> None:
    """The schedule was last looked at five minutes ago, so this minute is due."""
    with TriggerStore().edit("audit") as document:
        document["source_state"] = {"after": time.time() - 300}


def wrapper() -> subprocess.CompletedProcess:
    """What cron runs, in cron's empty environment."""
    return subprocess.run([str(default_root() / "triggers.sh")], env={}, cwd="/", check=False,
                          timeout=120)


def rows() -> list[dict]:
    return view.history(TriggerStore(), "audit", time.time())


def wait_for(*states, seconds=60) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (found := rows()) and found[0]["state"] in states:
            return found[0]
        time.sleep(0.1)
    log = "".join(p.read_text() for p in TriggerStore().directory("audit").glob("*.log"))
    pytest.fail(f"no {states}: {rows()}\n{log}")


def test_the_timer_runs_a_due_trigger_once(home, cron, capsys, monkeypatch):
    assert cli("enable") == 0
    block = f"# BEGIN garuda-triggers\n* * * * * {default_root() / 'triggers.sh'}\n# END garuda-triggers\n"
    assert cron.content == "MAILTO=me\n5 4 * * * /bin/other\n" + block
    assert wrapper().returncode == 0 and rows() == []  # what is past at `enable` does not run
    make_due()
    for _ in range(3):
        assert wrapper().returncode == 0
    row = wait_for("completed")
    assert (home / "ran.txt").read_text() == "ran\n" and len(rows()) == 1
    meta = SessionStore().load_meta(row["flow_session"])
    assert meta["trigger"] == {"name": "audit", "event": row["id"], "key": row["key"],
                               "source": "schedule", "summary": row["summary"]}
    assert meta["task"] == "Look at it." and meta["workspace"] == str(home.resolve())
    log = (default_root() / "triggers.log").read_text()
    assert f"audit: started {row['id']}" in log and len(log.splitlines()) == 2

    # The flow says what started it, and the lists show it.
    from garuda.interfaces.main import run_flow

    capsys.readouterr()
    run_flow(build_parser().parse_args(["flow", "show", row["flow_session"]]))
    assert "started by trigger audit: scheduled for" in capsys.readouterr().out
    run_flow(build_parser().parse_args(["flow", "show", row["flow_session"], "--json"]))
    assert json.loads(capsys.readouterr().out)["trigger"]["event"] == row["id"]
    assert cli("list") == 0
    listed = capsys.readouterr().out
    assert "triggers: on (cron)" in listed and "next run: 20" in listed and "completed" in listed
    assert cli("history", "audit", "--json") == 0
    assert json.loads(capsys.readouterr().out) == rows()

    assert cli("disable") == 0
    assert cron.content == "MAILTO=me\n5 4 * * * /bin/other\n"
    make_due()
    assert wrapper().returncode == 0 and len(rows()) == 1


def test_two_real_ticks_at_the_same_moment_start_one_flow(home):
    cli("enable")
    make_due()
    script = str(default_root() / "triggers.sh")
    ticks = [subprocess.Popen([script], env={}, cwd="/") for _ in range(6)]
    assert [t.wait(60) for t in ticks] == [0] * 6
    wait_for("completed")
    assert (home / "ran.txt").read_text() == "ran\n" and len(rows()) == 1


def test_a_killed_flow_process_is_uncertain_and_never_started_again(home, capsys):
    (home / "step.sh").write_text("echo ran >> ran.txt; sleep 3\n")
    cli("enable")
    assert cli("run", "audit") == 0
    deadline = time.monotonic() + 60
    while not (home / "ran.txt").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    (row,) = TriggerStore().read("audit")["events"]
    assert row["state"] == "running" and row["flow_session"]
    assert cli("run", "audit") == 2  # one run at a time
    assert "triggers.busy" in capsys.readouterr().err
    os.kill(row["owner"]["pid"], signal.SIGKILL)
    assert wait_for("uncertain")["id"] == row["id"]  # seen at once, before any tick
    wrapper()
    assert TriggerStore().read("audit")["events"][0]["state"] == "uncertain"
    assert (home / "ran.txt").read_text() == "ran\n"
    from garuda.interfaces.onboarding import _trigger_diagnostics

    assert [d.message for d in _trigger_diagnostics(home) if d.code == "triggers.attention"] == [
        f"trigger audit: it cannot be told how run {row['id']} ended"]


def test_a_flow_that_is_refused_is_recorded_and_told(home, tmp_path):
    out = tmp_path / "told.jsonl"
    write_settings(home, flow="nothere",
                   extra=f"notify: {{command: [sh, -c, 'cat >> {out}; echo >> {out}']}}\n")
    cli("enable")
    make_due()
    wrapper()
    row = wait_for("start_failed")
    assert row["code"] == "triggers.flow_refused" and "no flow named 'nothere'" in row["reason"]
    deadline = time.monotonic() + 30
    # The shell makes the file before `cat` fills it; the last newline says it is whole.
    while not (out.exists() and out.read_text().endswith("\n")) and time.monotonic() < deadline:
        time.sleep(0.1)
    (told,) = [json.loads(line) for line in out.read_text().splitlines() if line]
    assert (told["event"], told["trigger"], told["trigger_event"], told["flow_id"]) == (
        "trigger.start_failed", "audit", row["id"], None)
    assert told["show"] == "garuda triggers history audit" and "Look at it" not in json.dumps(told)


def test_a_flow_that_stops_is_a_failure_with_its_stop_code(home):
    (home / "step.sh").write_text("exit 3\n")
    cli("enable")
    cli("run", "audit")
    row = wait_for("stopped")
    assert row["code"].startswith("flow.") and row["flow_session"]
    assert TriggerStore().read("audit")["failures"] == 1


def test_test_shows_what_would_run_and_starts_nothing(home, capsys):
    assert cli("test", "audit") == 0
    said = capsys.readouterr().out
    assert f"garuda flow run probe --workspace {home} -t 'Look at it.'" in said
    assert "nothing was started" in said
    write_settings(home, flow="nothere")
    assert cli("test", "audit") == 2
    assert "flow.unknown" in capsys.readouterr().err
    assert not default_root().exists() and not (home / "ran.txt").exists()


def test_nothing_runs_before_enable(home, capsys):
    assert cli("run", "audit") == 2
    assert "triggers.disabled" in capsys.readouterr().err
    assert not (home / "ran.txt").exists()


def test_pause_and_resume(home, capsys):
    cli("enable")
    assert cli("pause", "audit") == 0
    make_due()
    wrapper()
    assert rows() == [] and cli("run", "audit") == 2
    assert "triggers.paused" in capsys.readouterr().err
    assert cli("resume", "audit") == 0
    wrapper()
    assert rows() == []  # what came up during the pause is not run
    make_due()
    wrapper()
    wait_for("completed")
    assert cli("pause", "nope") == 2
    assert "triggers.unknown" in capsys.readouterr().err


def test_enable_again_repairs_the_timer_and_keeps_what_is_due(home, cron):
    cli("enable")
    make_due()
    before = TriggerStore().read("audit")["source_state"]
    cron.content = ""
    assert view.timer_view(default_root(), time.time())["installed"] is False
    assert cli("enable") == 0
    assert view.timer_view(default_root(), time.time())["installed"] is True
    assert TriggerStore().read("audit")["source_state"] == before


def test_doctor_reports_the_timer(home, cron):
    from garuda.interfaces.onboarding import _trigger_diagnostics

    def codes():
        return [(d.code, d.level) for d in _trigger_diagnostics(home)]

    assert codes() == [("triggers.off", "info")] and not default_root().exists()
    cli("enable")
    assert codes() == [("triggers.tick_stale", "warning")]
    wrapper()
    assert codes() == [("triggers.ok", "info")]
    kept, cron.content = cron.content, ""
    assert codes() == [("triggers.timer_broken", "error")]
    cron.content = kept
    global_settings_path().write_text("triggers: []\n")
    assert wrapper().returncode == 3
    assert ("triggers.tick_problem", "warning") in codes()
    (TriggerStore().directory("audit") / "state.json").write_text("{")
    assert ("triggers.attention", "warning") in codes()


def test_the_wrapper_keeps_garudas_folders_and_no_other_setting(home, monkeypatch):
    monkeypatch.setenv("GARUDA_TRIGGERS_ROOT", str(home.parent / "a b%"))
    monkeypatch.setenv("SOME_API_KEY", "secret")
    cli("enable")
    text = (home.parent / "a b%" / "triggers.sh").read_text()
    lines = dict(line.split("=", 1) for line in text.splitlines() if "=" in line.split(" ")[0])
    assert shlex.split(lines["GARUDA_TRIGGERS_ROOT"]) == [str(home.parent / "a b%")]
    assert {"PATH", "HOME", "GARUDA_GLOBAL_SETTINGS", "GARUDA_SESSIONS_DIR"} <= set(lines)
    assert "secret" not in text and f"exec {sys.executable} -P -m garuda.interfaces.main" in text


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_the_launch_agent_runs_every_minute_and_is_its_own(home):
    label, path, _ = timer.TIMER._launchd_paths(default_root())
    assert label.startswith("com.garuda.triggers.") and path.name == f"{label}.plist"
    plist = plistlib.loads(timer.TIMER._plist(default_root()).encode())
    assert plist["StartInterval"] == 60
    assert plist["ProgramArguments"] == [str(default_root() / "triggers.sh")]
