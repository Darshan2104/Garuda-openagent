"""Flow notifications: finished, stopped, quarantined, waiting, approval parked (#1048).

Fakes only: the fake ACP shim, a fake notifier script, a monkeypatched webhook
POST. Never a real model or network.
"""

import asyncio
import json
import logging
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, notify
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult

TASK = "add a greeting zebra-quartz-7731"
WEBHOOK = "https://ntfy.example.invalid/secret-topic-9f3e"
CONFIG = ("version: 1\nroles:\n  coder: {harness: fakeacp, permissions: yolo}\n"
          "flows:\n  one:\n    steps:\n      - {id: build, role: coder}\n")
INPROCESS = {"version": 1, "roles": {"coder": {"harness": "native"}},
             "flows": {"one": {"steps": [{"id": "build", "role": "coder"}]}}}


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    (path / "a.txt").write_text("a\n")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, env=env)
    return path


@pytest.fixture
def posts(monkeypatch):
    sent = []

    def fake_post(url, body, timeout):
        sent.append((url, json.loads(body), timeout))

    monkeypatch.setattr(notify, "_post", fake_post)
    return sent


def _notifier(tmp_path, *, script="cat >> \"$OUT\"; echo >> \"$OUT\"") -> tuple[Path, Path]:
    out = tmp_path / "notified.jsonl"
    path = tmp_path / "fake-notifier"
    path.write_text(f"#!/bin/sh\nOUT={out}\n{script}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path, out


def _settings_file() -> Path:
    from garuda.config.agent_home import global_settings_path

    return Path(global_settings_path())


def _configure(tmp_path, *, command=True, webhook=True, timeout=5, script=None) -> Path:
    path, out = _notifier(tmp_path, **({"script": script} if script else {}))
    lines = ["notify:"]
    if command:
        lines.append(f"  command: [{path}]")
    if webhook:
        lines.append(f"  webhook: {WEBHOOK}")
    lines.append(f"  timeout_sec: {timeout}")
    settings = _settings_file()
    previous = settings.read_text() if settings.is_file() else ""
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(previous + "\n".join(lines) + "\n")
    return out


def _commanded(out: Path) -> list[dict]:
    if not out.exists():
        return []
    return [json.loads(line) for line in out.read_text().splitlines() if line.strip()]


def _records(flow_id) -> list[dict]:
    directory = engine.flow_dir(SessionStore(), flow_id) / "notify"
    if not directory.is_dir():
        return []
    return [json.loads(p.read_text()) for p in sorted(directory.glob("*.json"))]


def _runner(repo, launcher, **kw):
    resolved = gy.resolve(gy.parse(INPROCESS), None)
    return FlowRunner(SessionStore(), repo, "one", resolved.config["flows"]["one"], resolved,
                      task=TASK, launcher=launcher, **kw)


# -- off by default ------------------------------------------------------------------


@pytest.mark.parametrize("profile,code", [("success", 0), ("remote-error", 3)])
def test_without_a_notify_setting_nothing_is_sent_or_written(repo, tmp_path, monkeypatch,
                                                              capsys, profile, code):
    from tests.test_runtime_cli import _install_shim, _main, _on_path, _trusted_settings

    def forbidden(*_a, **_k):
        raise AssertionError("notify ran with no notify setting")

    monkeypatch.setattr(notify, "_post", forbidden)
    monkeypatch.setattr(notify, "_run_command", forbidden)
    monkeypatch.setattr(notify, "_claim", forbidden)  # a delivery thread starts only after it
    monkeypatch.setattr(notify, "_deliver_and_record", forbidden)
    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile=profile)
    _trusted_settings(tmp_path, monkeypatch)
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(CONFIG)
    exit_code, out = _main(monkeypatch, capsys, "flow", "run", "one", "-t", TASK,
                           "--workspace", str(repo))
    assert exit_code == code, out
    store = SessionStore()
    (flow_id,) = [p.name for p in store.root.iterdir()
                  if (p / "meta.json").is_file() and store.load_meta(p.name).get("kind") == "flow"]
    assert not (engine.flow_dir(SessionStore(), flow_id) / "notify").exists()
    assert "notify" not in out and not notify._threads


# -- one event per stop code ----------------------------------------------------------


async def _ok(launch):
    return StepResult(str(uuid.uuid4()), True, "done")


async def _failed(launch):
    return StepResult(str(uuid.uuid4()), False, "", error="the agent gave up")


async def _quota(launch):
    return StepResult(str(uuid.uuid4()), False, "", error="limit", quota_wait=True)


async def _quarantine(launch):
    raise FlowStopped("flow.cleanup_unproved", "a worker did not close", step=launch.step_id)


@pytest.mark.parametrize("launcher,event,state,stop_code", [
    (_ok, "flow.finished", "completed", None),
    (_failed, "flow.stopped", "stopped", "flow.step_failed"),
    (_quota, "flow.quota_wait", "stopped", "flow.quota_wait"),
    (_quarantine, "flow.quarantined", "quarantined", "flow.cleanup_unproved"),
], ids=["finished", "step_failed", "quota_wait", "quarantined"])
async def test_one_event_per_stop_code(repo, tmp_path, posts, launcher, event, state, stop_code):
    out = _configure(tmp_path)
    runner = _runner(repo, launcher)
    try:
        await runner.run()
    except FlowStopped:
        pass
    notify.drain(10)
    meta = SessionStore().load_meta(runner.flow_session)
    assert meta["flow_state"] == state
    (sent,) = _commanded(out)
    ((url, posted, timeout),) = posts
    assert url == WEBHOOK and timeout == 5
    assert sent["at"] == posted["at"] and sent == posted
    assert set(sent) == set(notify.PAYLOAD_KEYS)
    assert sent["event"] == event and sent["stop_code"] == stop_code
    assert sent["flow_id"] == runner.flow_session and sent["flow_name"] == "one"
    assert sent["flow_state"] == state
    assert sent["show"] == f"garuda flow show {runner.flow_session}"
    assert sent["step"] == (None if event == "flow.finished" else "build")
    assert sent["attempt"] == (None if event == "flow.finished" else 1)
    (record,) = _records(runner.flow_session)
    assert [(d["sink"], d["ok"]) for d in record["deliveries"]] == [("command", True),
                                                                    ("webhook", True)]


async def test_an_interrupted_flow_is_a_stop(repo, tmp_path, posts):
    _configure(tmp_path, command=False)

    async def interrupted(launch):
        raise asyncio.CancelledError

    runner = _runner(repo, interrupted)
    with pytest.raises(asyncio.CancelledError):
        await runner.run()
    notify.drain(10)
    ((_, sent, _),) = posts
    assert (sent["event"], sent["stop_code"], sent["flow_state"]) == (
        "flow.stopped", "flow.interrupted", "interrupted")


def test_recovery_quarantine_notifies_once(tmp_path, posts):
    _configure(tmp_path, command=False)
    store = SessionStore()
    flow_id = str(uuid.uuid4())
    store.begin(flow_id, task=TASK, model="flow", agent="flow:one", workspace=str(tmp_path))
    store.update_meta(flow_id, {"kind": "flow", "flow": {"name": "one", "steps": ["build"]}})
    directory = engine.flow_dir(store, flow_id)
    directory.mkdir(mode=0o700)
    engine._append(directory / engine.JOURNAL, {"event": "intent", "index": 0, "step": "build",
                                                "attempt": 1, "at": engine._now()})
    assert engine.recover(store, flow_id) == ["build"]
    assert engine.recover(store, flow_id) == []
    notify.drain(10)
    ((_, sent, _),) = posts
    assert (sent["event"], sent["step"], sent["attempt"]) == ("flow.quarantined", "build", 1)


# -- once only ------------------------------------------------------------------------


async def test_a_resume_never_sends_the_same_event_again(repo, tmp_path, posts, monkeypatch):
    out = _configure(tmp_path)
    runner = _runner(repo, _failed)
    await runner.run()
    notify.drain(10)
    assert len(posts) == 1 and len(_commanded(out)) == 1
    (before,) = _records(runner.flow_session)

    # The same stop published again (a resume that ends where it stopped, or a
    # restart from a fresh process) claims the same key and sends nothing.
    monkeypatch.setattr(notify, "_threads", set())
    updates = {"flow_state": "stopped",
               "flow_stop": {"code": "flow.step_failed", "step": "build"}}
    notify.notify_flow_state(SessionStore(), runner.flow_session, updates)
    notify.drain(10)
    assert len(posts) == 1 and len(_commanded(out)) == 1
    assert _records(runner.flow_session) == [before]

    # A resume that runs the step again and stops again is a new stop: one more.
    resumed = _runner(repo, _failed, flow_session=runner.flow_session)
    await resumed.run(resume=True)
    notify.drain(10)
    assert [p["attempt"] for _, p, _ in posts] == [1, 2]
    assert len(_records(runner.flow_session)) == 2


def test_a_quota_pause_is_sent_once_per_pause(repo, tmp_path, posts):
    """A resume that still waits publishes the same pause again: nothing is sent. A
    resume refused while the limit has not reset (``flow.resume_quota_wait``) raises
    before the flow is admitted and publishes nothing at all."""
    _configure(tmp_path, command=False)
    runner = _runner(repo, _quota)
    asyncio.run(runner.run())
    notify.drain(10)
    assert [(p["event"], p["attempt"]) for _, p, _ in posts] == [("flow.quota_wait", 1)]
    pause = {"flow_state": "stopped", "flow_stop": {"code": "flow.quota_wait", "step": "build"}}
    notify.notify_flow_state(SessionStore(), runner.flow_session, pause)
    notify.drain(10)
    assert len(posts) == 1
    # A resume that runs the step and hits the limit again is a new pause.
    asyncio.run(_runner(repo, _quota, flow_session=runner.flow_session).run(resume=True))
    notify.notify_flow_state(SessionStore(), runner.flow_session, pause)
    notify.drain(10)
    assert [(p["event"], p["attempt"]) for _, p, _ in posts] == [("flow.quota_wait", 1),
                                                                ("flow.quota_wait", 2)]


# -- a failing or slow notifier never changes the flow ----------------------------------


@pytest.mark.parametrize("script,expect", [
    ("exit 1", "command exited 1"),
    ("sleep 30", "command timed out after 1s"),
], ids=["exits-1", "slow"])
async def test_a_failing_or_slow_notifier_never_changes_the_flow(repo, tmp_path, monkeypatch,
                                                                 script, expect, caplog):
    def broken_post(url, body, timeout):
        raise OSError(f"connection refused to {url}")

    monkeypatch.setattr(notify, "_post", broken_post)
    plain = _runner(repo, _failed)
    await plain.run()
    baseline = SessionStore().load_meta(plain.flow_session)

    _configure(tmp_path, timeout=1, script=script)
    runner = _runner(repo, _failed)
    with caplog.at_level(logging.WARNING):
        result = await runner.run()
        notify.drain(30)
    meta = SessionStore().load_meta(runner.flow_session)
    assert result.stopped.code == "flow.step_failed"
    assert meta["flow_state"] == baseline["flow_state"] == "stopped"
    assert {k: v for k, v in meta["flow_stop"].items() if k != "message"} == \
        {k: v for k, v in baseline["flow_stop"].items() if k != "message"}
    (record,) = _records(runner.flow_session)
    command, webhook = record["deliveries"]
    assert command == {**command, "sink": "command", "ok": False, "error": expect}
    assert webhook["ok"] is False and "connection refused" in webhook["error"]
    assert WEBHOOK not in json.dumps(record) and "secret-topic" not in json.dumps(record)
    assert WEBHOOK not in caplog.text and "secret-topic" not in caplog.text


def test_an_unreachable_flow_dir_or_store_never_raises(tmp_path):
    settings = notify.parse_notify_settings({"webhook": WEBHOOK})
    assert notify.emit(object(), "nope", "flow.finished", settings=settings) is False
    assert notify.approval_parked(object(), "nope", "a1") is False


# -- payload privacy ------------------------------------------------------------------


@pytest.mark.parametrize("checks", [(), ("--check", "true")], ids=["unchecked", "checked"])
def test_the_payload_has_no_task_or_agent_text_and_the_url_stays_secret(
        repo, tmp_path, monkeypatch, capsys, posts, caplog, checks):
    from tests.test_runtime_cli import _install_shim, _main, _on_path, _trusted_settings

    if checks and sys.platform != "linux":
        pytest.skip("owned flow checks require Linux")

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="success")
    _trusted_settings(tmp_path, monkeypatch)
    out = _configure(tmp_path)
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(CONFIG)
    with caplog.at_level(logging.DEBUG):
        code, printed = _main(monkeypatch, capsys, "flow", "run", "one", "-t", TASK,
                              "--workspace", str(repo), *checks)
        notify.drain(10)
    assert code == 0, printed
    (sent,) = _commanded(out)
    assert [p for _, p, _ in posts] == [sent]
    assert sent["event"] == "flow.finished" and set(sent) == set(notify.PAYLOAD_KEYS)
    text = json.dumps(sent)
    assert "zebra-quartz" not in text and "done:" not in text and "greeting" not in text
    flow_id = sent["flow_id"]
    assert SessionStore().load_meta(flow_id)["task"] == TASK  # the flow did have the text
    exported = tmp_path / "flow.jsonl"
    code, shown = _main(monkeypatch, capsys, "flow", "export", flow_id, "--out", str(exported))
    assert code == 0, shown
    for haystack in (json.dumps(_records(flow_id)), caplog.text, printed, exported.read_text(),
                     json.dumps(SessionStore().load_meta(flow_id))):
        assert WEBHOOK not in haystack and "secret-topic" not in haystack


# -- approvals -------------------------------------------------------------------------


async def test_a_parked_approval_in_a_flow_step_notifies_its_flow(tmp_path, posts):
    from garuda.acp.broker import ApprovalBroker
    from garuda.core.permissions import PermissionEngine

    _configure(tmp_path, command=False)
    store = SessionStore()
    flow_id, step_id, plain_id = (str(uuid.uuid4()) for _ in range(3))
    store.begin(flow_id, task=TASK, model="flow", agent="flow:one", workspace=str(tmp_path))
    store.update_meta(flow_id, {"kind": "flow", "flow": {"name": "one", "steps": ["build"]}})
    engine.flow_dir(store, flow_id).mkdir(mode=0o700)
    store.begin(step_id, task=TASK, model="m", agent="coder", workspace=str(tmp_path))
    store.update_meta(step_id, {"flow_step": {"flow_session": flow_id, "step": "build",
                                              "attempt": 2}})
    store.begin(plain_id, task=TASK, model="m", agent="coder", workspace=str(tmp_path))

    for session in (step_id, step_id, plain_id):
        broker = ApprovalBroker(engine=PermissionEngine(), store=store, timeout_sec=0.05)
        await broker.handler(session_id=session)("bash(make deploy)")
    notify.drain(10)
    sent = [p for _, p, _ in posts]
    # One per parked approval of the step; a plain session (no flow_step) sends nothing.
    assert [(p["event"], p["flow_id"], p["step"], p["attempt"]) for p in sent] == [
        ("flow.approval_parked", flow_id, "build", 2)] * 2
    assert all("make deploy" not in json.dumps(p) for p in sent)


# -- settings, doctor and the test command -----------------------------------------------


@pytest.mark.parametrize("raw,message", [
    ({}, "set command, webhook or both"),
    ({"webhook": "file:///etc/passwd"}, "http(s)"),
    ({"command": "notify-send hi"}, "list of strings"),
    ({"command": ["x"], "timeout_sec": 0}, "timeout_sec"),
    ({"command": ["x"], "title": "t"}, "unknown key"),
])
def test_invalid_settings_are_refused(raw, message):
    with pytest.raises(ValueError, match=message.replace("(", r"\(").replace(")", r"\)")):
        notify.parse_notify_settings(raw)


def test_notify_in_a_garuda_yaml_is_refused():
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse({"version": 1, "notify": {"webhook": WEBHOOK}})
    assert refused.value.code == "config.conflict"


def test_doctor_reports_notify_without_the_url(tmp_path, monkeypatch):
    from garuda.interfaces import onboarding

    assert [d.code for d in onboarding._notify_diagnostics()] == ["notify.off"]
    _configure(tmp_path)
    (line,) = onboarding._notify_diagnostics()
    assert line.code == "notify.configured" and "command and webhook" in line.message
    assert WEBHOOK not in line.render() and "secret-topic" not in line.render()
    _settings_file().write_text("notify: {webhook: ftp://x}\n")
    (invalid,) = onboarding._global_settings_diagnostics()
    assert invalid.code == "settings.invalid" and " notify: " in invalid.message


def test_notify_test_command(tmp_path, monkeypatch, capsys, posts):
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "notify", "test")
    assert code == 2 and "not configured" in out
    sent_to = _configure(tmp_path)
    code, out = _main(monkeypatch, capsys, "notify", "test")
    assert code == 0 and out.splitlines() == ["command: ok", "webhook: ok"], out
    assert [p["event"] for p in _commanded(sent_to)] == ["notify.test"]
    assert posts[0][1]["event"] == "notify.test"

    def broken(url, body, timeout):
        raise OSError(f"refused by {url}")

    monkeypatch.setattr(notify, "_post", broken)
    code, out = _main(monkeypatch, capsys, "notify", "test")
    assert code == 1 and "webhook: failed: refused by <webhook>" in out, out
    assert WEBHOOK not in out


# -- every flow entry point builds the same runner ----------------------------------------


async def test_an_owned_dashboard_runner_notifies_through_the_same_hook(repo, tmp_path, posts):
    """``_run_owned`` builds a ``FlowRunner`` with ``launch_kind="flow"``; its
    publications go through the same hook as ``flow run``. A run parent does not."""
    _configure(tmp_path, command=False)
    published = []
    runner = _runner(repo, _ok)
    runner.store = type("Store", (), {
        "update_meta": lambda self, sid, updates: published.append(sid),
        "load_meta": lambda self, sid: {"flow": {"name": "one"}},
        "session_dir": lambda self, sid: tmp_path / "sessions" / sid})()
    (tmp_path / "sessions" / runner.flow_session / "flow").mkdir(parents=True)
    await runner._publish(runner.flow_session, {"flow_state": "completed"})
    runner.launch_kind = "run"
    await runner._publish(runner.flow_session, {"flow_state": "stopped",
                                                "flow_stop": {"code": "x", "step": "build"}})
    await runner._publish("a-step-session", {"flow_state": "completed"})
    notify.drain(10)
    assert published == [runner.flow_session, runner.flow_session, "a-step-session"]
    assert [p["event"] for _, p, _ in posts] == ["flow.finished"]

