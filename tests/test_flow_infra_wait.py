"""A flow waits out a network, provider or harness-crash failure (#1051).

With ``infra_wait: true`` a step whose session failed on an infrastructure error
stops with the resumable ``flow.infra_wait``; the process that ran it waits a
bounded backoff and runs the step again, without using up ``retries``. Without
the key every failure is ``flow.step_failed`` as before.

Scripted launchers drive the engine; the CLI tests run the fake ACP agent
(``garuda.acp.fake_agent``) on PATH. No model or network runs.
"""

import asyncio
import json
import os
import subprocess
import sys
import uuid

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core import read_model
from garuda.core.sessions import SessionStore
from garuda.flows import engine, infra_wait, notify
from garuda.flows.engine import FlowRunner, StepResult

OVERLOADED = 'agent error -32603: Internal error: API Error: 529 {"error":{"type":"overloaded_error"}}'


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


@pytest.fixture
def clock(monkeypatch):
    """The wait's clock and sleep: every sleep is recorded and advances the clock."""
    now = [1_000_000.0]
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(infra_wait, "_clock", lambda: now[0])
    monkeypatch.setattr(infra_wait, "_sleep", sleep)
    return sleeps


def _block(kind, text):
    return f'notes\n<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _ok(kind="plan", text="p"):
    return StepResult(str(uuid.uuid4()), True, _block(kind, text))


def _infra():
    return StepResult(str(uuid.uuid4()), False, "", error=OVERLOADED, error_code="AcpRemoteError")


def _broken():
    return StepResult(str(uuid.uuid4()), False, "",
                      error="agent error -32603: synthetic internal failure",
                      error_code="AcpRemoteError")


def _config(steps, roles=None, **flow):
    return {"version": 1,
            "roles": roles or {"planner": {"harness": "native", "write_policy": "no-edits"},
                               "coder": {"harness": "native"},
                               "reviewer": {"harness": "native", "write_policy": "no-edits"},
                               "first": {"harness": "native"}, "second": {"harness": "native"}},
            "flows": {"f": {"steps": steps, **flow}}}


def _runner(repo, launcher, config, **kw):
    resolved = gy.resolve(gy.parse(config), None)
    return FlowRunner(SessionStore(), repo, "f", resolved.config["flows"]["f"], resolved,
                      task="ship it", launcher=launcher, **kw)


class Script:
    """Answers each launch of a step from its queue (the last answer repeats)."""

    def __init__(self, answers):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.launches = []

    async def __call__(self, launch):
        self.launches.append((launch.step_id, launch.attempt))
        queue = self.answers[launch.step_id]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        return answer() if callable(answer) else answer


def _codes(rows):
    return [(r["step"], r["attempt"], (r.get("stop") or {}).get("code")) for r in rows]


# --- classification -----------------------------------------------------------------------

@pytest.mark.parametrize("cause, transient", [
    ({"code": "AcpExitError", "detail": "agent exited (code=3)"}, True),
    ({"code": "AcpRemoteError", "detail": OVERLOADED}, True),
    ({"code": "AcpRemoteError", "detail": "agent error: 503 Service Unavailable"}, True),
    ({"code": "AcpRemoteError", "detail": "agent error: connection reset by peer"}, True),
    ({"code": "AcpRemoteError", "detail": "agent error -32603: synthetic internal failure"}, False),
    ({"code": "AcpUsageLimitError", "detail": "overloaded"}, False),
    ({"code": "AcpTimeoutError", "detail": "agent exited"}, False),
    ({"code": "harness.limit_reached", "detail": "529"}, False),
    ({"code": None, "detail": "connection reset"}, False),
    (None, False),
])
def test_only_an_exit_or_a_transient_agent_error_is_infrastructure(cause, transient):
    assert infra_wait.transient_cause(cause) is transient


def _row(step, attempt, delay=None, *, capped=False, code=infra_wait.STOP):
    wait = {"capped": True} if capped else {"delay_sec": delay}
    return {"step": step, "attempt": attempt, "status": "stopped",
            "stop": {"code": code, **({"wait": wait} if code == infra_wait.STOP else {})}}


def test_the_backoff_grows_and_the_total_wait_is_capped():
    rows, delays = [], []
    while True:
        wait = infra_wait.plan(rows, "build", now=0)
        if wait.get("capped"):
            break
        delays.append(wait["delay_sec"])
        rows.append(_row("build", len(rows) + 1, wait["delay_sec"]))
    assert delays[:5] == list(infra_wait.BACKOFF_SEC)
    assert all(d == infra_wait.BACKOFF_SEC[-1] for d in delays[5:])
    assert sum(delays) <= infra_wait.MAX_WAIT_SEC
    assert wait == {"n": len(delays) + 1, "waited_sec": sum(delays), "capped": True}
    # Any other outcome of the step, or a capped stop (a person resumed), starts afresh.
    assert infra_wait.plan(rows + [_row("build", 99, capped=True)], "build", now=0)["n"] == 1
    assert infra_wait.plan(rows + [_row("build", 99, code="flow.step_failed")], "build",
                           now=0)["n"] == 1
    assert infra_wait.plan(rows, "other", now=0)["n"] == 1


# --- plain steps ----------------------------------------------------------------------------

PLAN = [{"id": "plan", "role": "planner", "outputs": ["plan"], "retries": 1}]


async def test_a_transient_failure_waits_and_does_not_use_up_retries(repo):
    script = Script({"plan": [_infra]})
    result = await _runner(repo, script, _config(PLAN, infra_wait=True)).run()
    assert result.stopped.code == "flow.infra_wait"
    assert script.launches == [("plan", 1)]  # never retried in-process
    (receipt,) = result.receipts
    wait = receipt["stop"]["wait"]
    assert wait["n"] == 1 and wait["delay_sec"] == 30 and wait["waited_sec"] == 0
    assert receipt["stop"]["cause"]["code"] == "AcpRemoteError"
    assert "infrastructure failure" in str(result.stopped) and "waits 30s" in str(result.stopped)
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["flow_stop"]["code"] == "flow.infra_wait"
    assert engine.journal(SessionStore(), result.flow_session)[-1]["event"] == "receipt"

    # The resume: a plain failure is retried once (retries: 1), as if the wait never ran.
    script = Script({"plan": [_broken, _ok]})
    result = await _runner(repo, script, _config(PLAN, infra_wait=True),
                           flow_session=result.flow_session).run(resume=True)
    assert result.completed, result.stopped
    assert script.launches == [("plan", 2), ("plan", 3)]
    assert _codes(result.receipts) == [("plan", 1, "flow.infra_wait"),
                                       ("plan", 2, "flow.step_failed"), ("plan", 3, None)]
    # Two journal entries per attempt.
    assert [e["event"] for e in engine.journal(SessionStore(), result.flow_session)] == [
        "intent", "receipt"] * 3


async def test_a_non_transient_failure_still_fails(repo):
    script = Script({"plan": [_broken]})
    result = await _runner(repo, script, _config(PLAN, infra_wait=True)).run()
    assert result.stopped.code == "flow.step_failed"
    assert script.launches == [("plan", 1), ("plan", 2)]  # retried, as today
    assert all("wait" not in r["stop"] for r in result.receipts)


@pytest.mark.parametrize("failure", [_infra, lambda: StepResult(
    str(uuid.uuid4()), False, "", error="agent exited (code=3)", error_code="AcpExitError")])
async def test_with_the_setting_off_nothing_changes(repo, failure):
    config = _config(PLAN)
    assert "infra_wait" not in gy.parse(config)["flows"]["f"]  # the definition is as before
    script = Script({"plan": [failure]})
    result = await _runner(repo, script, config).run()
    assert result.stopped.code == "flow.step_failed"
    assert script.launches == [("plan", 1), ("plan", 2)]
    assert all("wait" not in r["stop"] for r in result.receipts)
    assert "flow_infra_wait" not in SessionStore().load_meta(result.flow_session)


def test_the_setting_must_be_a_boolean():
    with pytest.raises(gy.GarudaConfigError, match="infra_wait"):
        gy.parse(_config(PLAN, infra_wait="yes"))
    assert gy.parse(_config(PLAN, infra_wait=False))["flows"]["f"]["infra_wait"] is False


# --- a reviewer -----------------------------------------------------------------------------

REVIEWED = [{"id": "build", "role": "coder", "outputs": ["patch"],
             "review": {"by": "reviewer", "independent": False}},
            {"id": "review", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]}]


async def test_a_5xx_in_a_reviewer_waits_and_reruns_the_reviewer_in_the_same_round(repo):
    approve = _ok("review", "verdict: approve\nfindings:\n- [nit] fine")
    script = Script({"build": [lambda: _ok("patch", "x")],
                     "review": [lambda: StepResult(str(uuid.uuid4()), False, "",
                                                   error="agent error: 503 Service Unavailable",
                                                   error_code="AcpRemoteError")]})
    config = _config(REVIEWED, infra_wait=True)
    result = await _runner(repo, script, config).run()
    assert result.stopped.code == "flow.infra_wait" and result.stopped.step == "review"

    script = Script({"build": [lambda: _ok("patch", "y")], "review": [approve]})
    result = await _runner(repo, script, config, flow_session=result.flow_session).run(resume=True)
    assert result.completed, result.stopped
    assert script.launches == [("review", 2)]  # the same candidate, not a new round
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_approved" and meta["review"]["rounds"] == 1


# --- a parallel group ------------------------------------------------------------------------

GROUP = [{"id": "build", "role": "coder", "outputs": ["patch"]},
         {"id": "check", "parallel": ["first", "second"], "inputs": ["patch"],
          "outputs": ["review"]}]


@pytest.mark.parametrize("second, code", [(_infra, "flow.infra_wait"),
                                          (_broken, "flow.step_failed")])
async def test_a_group_whose_members_all_fail_transiently_waits_once(repo, second, code):
    script = Script({"build": [lambda: _ok("patch", "x")], "check:first": [_infra],
                     "check:second": [second]})
    result = await _runner(repo, script, _config(GROUP, infra_wait=True)).run()
    assert result.stopped.code == code
    (receipt,) = [r for r in result.receipts if r["step"] == "check"]  # one receipt, one wait
    assert ("wait" in receipt["stop"]) is (code == "flow.infra_wait")
    if code == "flow.infra_wait":
        assert receipt["stop"]["wait"]["n"] == 1
        assert "reviewer first" in receipt["stop"]["message"]
        assert "reviewer second" in receipt["stop"]["message"]


# --- a delegate round ------------------------------------------------------------------------

async def test_a_delegate_round_whose_workers_all_fail_transiently_waits_once(repo):
    from tests.test_flow_delegate import Script as DelegateScript
    from tests.test_flow_delegate import _config as delegate_config
    from tests.test_flow_delegate import _tasks

    config = delegate_config(cite=False)
    config["flows"]["research"]["infra_wait"] = True
    script = DelegateScript({"research:lead-1": _tasks("eu", "us"),
                             "research:r1-eu": _infra(), "research:r1-us": _infra()})
    resolved = gy.resolve(gy.parse(config), None)
    result = await FlowRunner(SessionStore(), repo, "research",
                              resolved.config["flows"]["research"], resolved, task="q",
                              launcher=script).run()
    assert result.stopped.code == "flow.infra_wait"
    assert "every worker of round 1" in str(result.stopped)
    (receipt,) = result.receipts
    assert receipt["stop"]["wait"]["n"] == 1
    assert receipt["stop"]["cause"]["code"] == "AcpRemoteError"


# --- the CLI: wait, resume, cap, checked ------------------------------------------------------

def _cli(tmp_path, monkeypatch, profile, *, infra=True, retries=None):
    from tests.test_runtime_cli import _install_shim, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile=profile, state_file=tmp_path / "state.json")
    _trusted_settings(tmp_path, monkeypatch)
    step = "{id: build, role: coder" + (f", retries: {retries}" if retries else "") + "}"
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(
        "version: 1\nroles:\n  coder: {harness: fakeacp, permissions: yolo}\n"
        "flows:\n  one:\n" + ("    infra_wait: true\n" if infra else "")
        + f"    steps:\n      - {step}\n")


def _flow_run(monkeypatch, capsys, repo, *checks):
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "flow", "run", "one", "-t", "add a greeting",
                      "--workspace", str(repo), *checks)
    last = json.loads(next(line for line in reversed(out.splitlines()) if line.startswith("{")))
    return code, out, last


def test_a_dropped_connection_waits_in_process_then_completes(repo, tmp_path, monkeypatch,
                                                               capsys, clock):
    _cli(tmp_path, monkeypatch, "transient-then-done", retries=1)
    code, out, last = _flow_run(monkeypatch, capsys, repo)
    assert code == 0, out
    assert sum(clock) == 30
    rows = engine.receipts(SessionStore(), last["flow_session"])
    assert _codes(rows) == [("build", 1, "flow.infra_wait"), ("build", 2, None)]
    meta = SessionStore().load_meta(last["flow_session"])
    assert meta["flow_state"] == "completed" and "flow_infra_wait" not in {
        k for k, v in meta.items() if v is not None}


@pytest.mark.parametrize("profile", ["exit-early", "transient-then-done"])
def test_the_cli_without_the_setting_fails_as_before(repo, tmp_path, monkeypatch, capsys, clock,
                                                     profile):
    _cli(tmp_path, monkeypatch, profile, infra=False)
    code, out, last = _flow_run(monkeypatch, capsys, repo)
    assert code == 3 and last["code"] == "flow.step_failed", out
    assert clock == []
    (row,) = engine.receipts(SessionStore(), last["flow_session"])
    assert "wait" not in row["stop"]
    assert "flow_infra_wait" not in SessionStore().load_meta(last["flow_session"])


def test_a_non_transient_cli_failure_does_not_wait(repo, tmp_path, monkeypatch, capsys, clock):
    _cli(tmp_path, monkeypatch, "remote-error")
    code, out, last = _flow_run(monkeypatch, capsys, repo)
    assert code == 3 and last["code"] == "flow.step_failed", out
    assert clock == []


def test_the_wait_cap_stops_the_flow_with_a_resumable_message(repo, tmp_path, monkeypatch,
                                                               capsys, clock):
    from tests.test_runtime_cli import _main

    _cli(tmp_path, monkeypatch, "exit-early")
    code, out, last = _flow_run(monkeypatch, capsys, repo)
    assert code == 3 and last["code"] == "flow.infra_wait", out
    rows = engine.receipts(SessionStore(), last["flow_session"])
    assert rows[-1]["stop"]["wait"]["capped"] is True
    delays = [r["stop"]["wait"]["delay_sec"] for r in rows[:-1]]
    assert delays[:5] == [30, 120, 300, 600, 900]
    assert sum(clock) == sum(delays) <= infra_wait.MAX_WAIT_SEC  # it waited exactly those
    meta = SessionStore().load_meta(last["flow_session"])
    assert "wait budget is used" in meta["flow_stop"]["message"]
    assert "`garuda flow resume` runs the step again" in meta["flow_stop"]["message"]

    # Visible: flow show, the read model's pause and the notify event.
    code, shown = _main(monkeypatch, capsys, "flow", "show", last["flow_session"])
    assert code == 0 and "flow.infra_wait" in shown, shown
    pause = read_model.flow_pause({**meta, "kind": "flow"})
    assert pause["kind"] == "infra" and pause["resume"] == "manual"
    assert "flow.infra_wait" in notify.WAITING_STOPS
    assert "flow.infra_wait" in engine.RESUMABLE_CHECKED_STOPS
    assert "flow.infra_wait" not in engine.RETRYABLE_STOPS


def test_a_checked_flow_waits_and_resumes_under_its_checks(repo, tmp_path, monkeypatch, capsys,
                                                            clock):
    if sys.platform != "linux":
        pytest.skip("owned flow checks require Linux")
    _cli(tmp_path, monkeypatch, "transient-then-done")
    code, out, last = _flow_run(monkeypatch, capsys, repo, "--check", "true")
    assert code == 0, out
    assert clock == [30]
    flow_id = last["flow_session"]
    rows = engine.receipts(SessionStore(), flow_id)
    assert _codes(rows) == [("build", 1, "flow.infra_wait"), ("build", 2, None)]
    assert rows[0]["closure"]["process"]["cleanup"] == {"backend": "linux-subreaper",
                                                        "echild": True}
    meta = SessionStore().load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["state"]["verification"]["status"] == "passed"


def test_a_killed_wait_leaves_a_resumable_checked_stop(repo, tmp_path, monkeypatch, capsys,
                                                        clock):
    from tests.test_runtime_cli import _main

    if sys.platform != "linux":
        pytest.skip("owned flow checks require Linux")

    async def killed(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(infra_wait, "_sleep", killed)
    _cli(tmp_path, monkeypatch, "transient-then-done")
    code, out, last = _flow_run(monkeypatch, capsys, repo, "--check", "true")
    assert code == 3 and last["code"] == "flow.infra_wait", out
    flow_id = last["flow_session"]
    meta = SessionStore().load_meta(flow_id)
    assert meta["flow_state"] == "stopped" and meta.get("flow_resume_checkpoint")
    assert not meta.get("flow_infra_wait")  # the waiter cleared its own record
    pause = infra_wait.pending(SessionStore(), flow_id)
    assert pause is not None and pause.checkpoint == meta["flow_resume_checkpoint"]["id"]

    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out
    rows = engine.receipts(SessionStore(), flow_id)
    assert _codes(rows) == [("build", 1, "flow.infra_wait"), ("build", 2, None)]
    assert SessionStore().load_meta(flow_id)["state"]["verification"]["status"] == "passed"
