"""``flows.protections`` (#1203) through the engine's wider paths: the infra_wait default
where a process really waits, a reviewed flow's wait continuation, retries counting, and
the watchdog of group members and delegate sessions."""

import asyncio
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows.engine import FlowRunner, StepResult
from tests.test_flow_infra_wait import GROUP, REVIEWED, Script, _broken, _cli, _config, _infra, _ok, _runner
from tests.test_flow_infra_wait import repo as repo  # noqa: F401 - fixture


def _switch(on: bool = True) -> None:
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    path.write_text(text + f"flows:\n  protections: {'true' if on else 'false'}\n",
                    encoding="utf-8")


class Recorder:
    """Records every launch, then answers it with ``inner``."""

    def __init__(self, inner):
        self.inner, self.launches = inner, []

    async def __call__(self, launch):
        self.launches.append(launch)
        return await self.inner(launch)


PLAN_ONLY = [{"id": "plan", "role": "planner", "outputs": ["plan"]}]


# --- where a process waits ----------------------------------------------------------------

async def test_no_waiting_process_means_no_infra_wait_default(repo):
    _switch()
    runner = _runner(repo, Script({"plan": [_infra]}), _config(PLAN_ONLY))
    runner.infra_waiter = False  # a `garuda flow follow` round or quota recovery
    result = await runner.run()
    assert result.stopped.code == "flow.step_failed"
    meta = SessionStore().load_meta(result.flow_session)
    assert "infra_wait" not in meta["flow_protections_applied"]


async def test_a_waiting_process_gets_the_default(repo):
    _switch()
    runner = _runner(repo, Script({"plan": [_infra]}), _config(PLAN_ONLY))
    runner.infra_waiter = True
    result = await runner.run()
    assert result.stopped.code == "flow.infra_wait"
    assert "the process that ran it waits" in str(result.stopped)


async def test_without_a_waiter_an_explicit_infra_wait_says_nothing_waits(repo):
    # The one intended change with the switch off: the old text promised a wait that
    # never came. A runner built directly (infra_waiter None) keeps the old text.
    runner = _runner(repo, Script({"plan": [_infra]}), _config(PLAN_ONLY, infra_wait=True))
    runner.infra_waiter = False
    result = await runner.run()
    assert result.stopped.code == "flow.infra_wait"
    assert "no process is waiting for it" in str(result.stopped)
    assert "the process that ran it waits" not in str(result.stopped)
    old = _runner(repo, Script({"plan": [_infra]}), _config(PLAN_ONLY, infra_wait=True))
    again = await old.run()
    assert "the process that ran it waits" in str(again.stopped)


def test_a_service_run_without_waiting_has_no_default(repo, tmp_path, monkeypatch):
    # As a `garuda flow follow` round runs it: FlowExecutionService.run without
    # wait_for_quota, so nothing waits and the switch adds no infra_wait.
    from garuda.flows.service import FlowExecutionService

    _cli(tmp_path, monkeypatch, "transient-then-done", infra=False)
    _switch()
    outcome = asyncio.run(FlowExecutionService(SessionStore()).run(
        "one", "ship it", str(repo), isolation="shared"))
    assert outcome.flow.stopped.code == "flow.step_failed"


def test_a_service_run_without_waiting_says_so_for_an_explicit_wait(repo, tmp_path,
                                                                     monkeypatch):
    from garuda.flows.service import FlowExecutionService

    _cli(tmp_path, monkeypatch, "transient-then-done", infra=True)
    outcome = asyncio.run(FlowExecutionService(SessionStore()).run(
        "one", "ship it", str(repo), isolation="shared"))
    assert outcome.flow.stopped.code == "flow.infra_wait"
    assert "no process is waiting for it" in str(outcome.flow.stopped)


# --- a reviewed flow's wait continuation, from the default ---------------------------------

async def test_a_reviewer_waits_and_resumes_in_the_same_round_from_the_default(repo):
    _switch()
    approve = _ok("review", "verdict: approve\nfindings:\n- [nit] fine")
    script = Script({"build": [lambda: _ok("patch", "x")],
                     "review": [lambda: StepResult(str(uuid.uuid4()), False, "",
                                                   error="agent error: 503 Service Unavailable",
                                                   error_code="AcpRemoteError")]})
    config = _config(REVIEWED)
    result = await _runner(repo, script, config).run()
    assert result.stopped.code == "flow.infra_wait" and result.stopped.step == "review"

    script = Script({"build": [lambda: _ok("patch", "y")], "review": [approve]})
    result = await _runner(repo, script, config, flow_session=result.flow_session).run(resume=True)
    assert result.completed, result.stopped
    assert script.launches == [("review", 2)]  # the same candidate, not a new round


# --- an infra wait does not use up the automatic retry -------------------------------------

async def test_an_infra_wait_does_not_eat_the_read_only_retry(repo):
    _switch()
    config = _config(PLAN_ONLY)
    first = await _runner(repo, Script({"plan": [_infra]}), config).run()
    assert first.stopped.code == "flow.infra_wait"
    script = Script({"plan": [_broken, lambda: _ok("plan", "p")]})
    result = await _runner(repo, script, config, flow_session=first.flow_session).run(resume=True)
    assert result.completed, result.stopped
    assert script.launches == [("plan", 2), ("plan", 3)]


# --- the watchdog reaches group members and delegate sessions -------------------------------

async def test_group_members_get_the_watchdog(repo):
    _switch()
    script = Recorder(Script({"build": [lambda: _ok("patch", "x")],
                              "check:first": [lambda: _ok("review", "verdict: approve")],
                              "check:second": [lambda: _ok("review", "verdict: approve")]}))
    await _runner(repo, script, _config(GROUP)).run()
    members = [launch for launch in script.launches if launch.step_id.startswith("check")]
    assert members and all(launch.limits is not None and launch.limits.watchdog is not None
                           for launch in members)


async def test_delegate_sessions_get_the_watchdog(repo):
    from tests.test_flow_delegate import Script as DelegateScript
    from tests.test_flow_delegate import _config as delegate_config
    from tests.test_flow_delegate import _tasks

    _switch()
    config = delegate_config(cite=False)
    script = Recorder(DelegateScript({"research:lead-1": _tasks("eu"),
                                      "research:r1-eu": _infra()}))
    resolved = gy.resolve(gy.parse(config), None)
    await FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                     resolved, task="q", launcher=script).run()
    assert script.launches and all(
        launch.limits is not None and launch.limits.watchdog is not None
        for launch in script.launches)


def test_the_record_lists_acp_groups_and_delegate_steps(repo):
    from tests.test_flow_delegate import _config as delegate_config

    _switch()
    config = delegate_config(cite=False)
    resolved = gy.resolve(gy.parse(config), None)
    runner = FlowRunner(SessionStore(), repo, "research", resolved.config["flows"]["research"],
                        resolved, task="q", launcher=None)
    runner.protections = True
    runner._role_plan = lambda role, **kw: SimpleNamespace(kind="acp")
    step = runner.steps[0]["id"]
    assert step in runner._applied_protections()["silence"]["steps"]
    group = _runner(repo, None, _config(GROUP))
    group.protections = True
    group._role_plan = lambda role, **kw: SimpleNamespace(
        kind="acp" if role in {"first", "second"} else "native")
    assert group._applied_protections()["silence"]["steps"] == ["check"]
