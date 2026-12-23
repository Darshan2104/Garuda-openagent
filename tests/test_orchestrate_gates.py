"""Every path that gates a ``delegate`` step also gates an ``orchestrate`` step (#1235).

A flow with an orchestrate step runs from ``garuda flow run`` and, as owned workers
(#1242), in checked CLI flows and dashboard flows, with ``flows.orchestrate`` on, where
the step's loop (#1236) runs. Every other run kind refuses it before anything starts. A
scripted launcher stands in for harnesses; no model runs.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, orchestrate
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult

ROLES = {"boss": {"harness": "claude", "permissions": "smart"},
         "coder": {"harness": "codex", "permissions": "auto"},
         "planner": {"harness": "claude", "permissions": "smart"}}
SOLVE = {"id": "solve", "orchestrate": {"lead": "boss",
                                        "agents": {"coder": "Writes code.",
                                                   "helper": {"role": "boss", "prompt": "p"}}}}
PLAN = {"id": "plan", "role": "planner", "outputs": ["plan"]}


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
    _git(path, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    return path


def _switch(on: bool):
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        f"flows:\n  orchestrate: {'true' if on else 'false'}\n")


@pytest.fixture(autouse=True)
def switched_on():
    _switch(True)


def _config(steps=None, roles=None, approvals=None):
    config = {"version": 1, "roles": roles or ROLES,
              "flows": {"solve": {"steps": steps or [SOLVE]}}}
    if approvals:
        config["approvals"] = approvals
    return config


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


class Script:
    def __init__(self):
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        return StepResult(str(uuid.uuid4()), True, _block("plan", "the plan"))


def _runner(repo, steps=None, launcher=None, roles=None, approvals=None, **fields):
    resolved = gy.resolve(gy.parse(_config(steps, roles, approvals)), None)
    runner = FlowRunner(SessionStore(), repo, "solve", resolved.config["flows"]["solve"],
                        resolved, task="Add rate limiting",
                        launcher=launcher if launcher is not None else Script())
    for key, value in fields.items():
        setattr(runner, key, value)
    return runner


def _journal(flow_id):
    return [(e["event"], e["step"]) for e in engine.journal(SessionStore(), flow_id)]


# --- the dispatch -----------------------------------------------------------------------
# (#1235's stub stopped here with flow.orchestrate_unavailable; #1236 runs the loop.)


async def test_a_plain_run_reaches_the_orchestrate_loop(repo):
    script = Script()  # every reply is a plan block only: the lead gives no tasks or summary
    result = await _runner(repo, steps=[PLAN, SOLVE], launcher=script).run()
    assert result.stopped.code == "flow.output_missing"
    assert result.stopped.step == "solve"
    # The step before it ran and kept its receipt; the lead ran once and once again.
    assert [launch.step_id for launch in script.launches] == [
        "plan", "solve:lead-1", "solve:lead-1-retry"]
    assert _journal(result.flow_session) == [("intent", "plan"), ("receipt", "plan"),
                                             ("intent", "solve"), ("receipt", "solve")]
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["flow_stop"]["code"] == "flow.output_missing"
    assert meta["flow_state"] == "stopped"
    assert (repo / "a.txt").read_text() == "a\n"


async def test_a_first_orchestrate_step_launches_its_lead(repo):
    script = Script()
    result = await _runner(repo, launcher=script).run()
    assert result.stopped.code == "flow.output_missing"
    assert [launch.step_id for launch in script.launches] == ["solve:lead-1",
                                                               "solve:lead-1-retry"]


# --- the switch at run time -----------------------------------------------------------------


@pytest.mark.parametrize("how", ["off", "invalid", "absent"])
async def test_with_the_switch_off_at_run_time_nothing_starts(repo, how):
    runner = _runner(repo)  # loaded while the switch was on
    if how == "off":
        _switch(False)
    elif how == "invalid":
        Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  orchestrate: yes-ish\n")
    else:
        os.unlink(os.environ["GARUDA_GLOBAL_SETTINGS"])
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == orchestrate.DISABLED_STOP
    assert "flows: {orchestrate: true}" in str(stopped.value) and stopped.value.step == "solve"
    assert runner.launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


# --- refused run kinds: other owned runs, queued, quota recovery ------------------------------


@pytest.mark.parametrize("kind,fields,needle", [
    ("checked-request", {"require_owned": True, "verification_request": object()},
     "a checked flow (--check)"),
    ("owned", {"require_owned": True}, "an owned, queued or background run"),
    ("queued", {"background_admission": {"queued": True}}, "an owned, queued or background run"),
    ("quota", {"quota_recovery": object()}, "quota recovery cannot continue"),
])
async def test_run_kinds_that_cannot_hold_the_step_refuse_it_before_anything(
        repo, kind, fields, needle):
    runner = _runner(repo, **fields)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP, kind
    assert needle in str(stopped.value) and stopped.value.step == "solve"
    assert "garuda flow run solve" in str(stopped.value)
    assert runner.launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


@pytest.mark.parametrize("fields", [
    {"require_owned": True, "verification_cli_checks": ("true",)},
    {"require_owned": True, "owned_flow": True,
     "operation_binding": {"workspace_identity": [0, 0]}},
    {"require_owned": True, "owned_flow": True, "verification_request": object(),
     "operation_binding": {"workspace_identity": [0, 0]}},
])
def test_checked_and_dashboard_flows_are_admitted_with_the_switch_on(repo, fields):
    runner = _runner(repo, **fields)
    runner._orchestrate_gate()  # their sessions are owned workers (#1242)
    refused = _runner(repo, approvals={"confined_copies": True}, **fields)
    with pytest.raises(FlowStopped) as stopped:
        refused._orchestrate_gate()
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP
    assert "approvals.confined_copies" in str(stopped.value)
    _switch(False)
    with pytest.raises(FlowStopped) as stopped:
        runner._orchestrate_gate()
    assert stopped.value.code == orchestrate.DISABLED_STOP


async def test_an_unsupported_run_kind_wins_over_the_switch(repo):
    runner = _runner(repo, background_admission={"queued": True})
    _switch(False)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP


# --- every delegate gate asks the orchestrate gate first --------------------------------------


DELEGATE = {"id": "research", "delegate": {"lead": "boss", "worker": "planner",
                                           "max_workers": 2, "max_rounds": 1}}
EDIT = {"id": "split", "delegate": {"mode": "edit", "lead": "boss", "worker": "coder"}}


def test_the_owned_delegate_gate_refuses_an_orchestrate_step(repo):
    runner = _runner(repo, steps=[DELEGATE, SOLVE], approvals={"owned_delegate": True},
                     require_owned=True, background_admission={"queued": True})
    with pytest.raises(FlowStopped) as stopped:
        runner._owned_delegate_gate()
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP
    assert runner.owned_delegate is False


def test_the_confined_copies_gate_refuses_an_orchestrate_step(repo):
    runner = _runner(repo, steps=[EDIT, SOLVE], require_owned=True,
                     approvals={"parallel_edits": True, "owned_delegate": True,
                                "confined_copies": True},
                     verification_cli_checks=("true",))
    with pytest.raises(FlowStopped) as stopped:
        runner._confined_copies_gate()
    assert stopped.value.code == orchestrate.UNSUPPORTED_STOP
    assert getattr(runner, "confined_copies", False) is False


@pytest.mark.parametrize("on", [True, False])
async def test_the_parallel_edits_gate_refuses_an_orchestrate_step_while_the_switch_is_off(
        repo, on):
    runner = _runner(repo, steps=[EDIT, SOLVE], approvals={"parallel_edits": True})
    _switch(on)
    if on:
        await runner._parallel_edits_gate()  # admitted: the loop runs it later
        return
    with pytest.raises(FlowStopped) as stopped:
        await runner._parallel_edits_gate()
    assert stopped.value.code == orchestrate.DISABLED_STOP


def test_the_gate_is_a_no_op_without_an_orchestrate_step(repo):
    runner = _runner(repo, steps=[PLAN], require_owned=True, verification_cli_checks=("true",))
    _switch(False)
    runner._orchestrate_gate()


async def test_crash_reconciliation_never_settles_an_orchestrate_attempt(repo):
    runner = _runner(repo, require_owned=True, verification_cli_checks=("true",))
    with pytest.raises(FlowStopped) as stopped:
        await runner._settle_crashed({"step": "solve", "attempt": 1}, {}, None)
    assert stopped.value.code == "flow.verification_reconciliation_required"
    assert "not a plain step" in str(stopped.value)


# --- the role rule before anything launches --------------------------------------------------


def test_a_role_that_resolves_to_the_native_loop_is_refused_before_launch(repo, monkeypatch):
    runner = _runner(repo)
    real = runner._role_plan

    def plan(role, **kwargs):
        found = real(role, **kwargs)
        return None if role == "coder" else found  # as a native-loop runtime resolves

    monkeypatch.setattr(runner, "_role_plan", plan)
    with pytest.raises(FlowStopped) as stopped:
        runner._check_orchestrate_roles()
    assert stopped.value.code == orchestrate.ROLE_STOP
    assert "the agent coder role coder runs on the native loop" in str(stopped.value)


def test_acp_roles_of_any_harness_pass_the_role_rule(repo):
    plans = orchestrate.session_plans(_runner(repo), _runner(repo).steps[0])
    assert {role: plan.runtime_id for role, plan in plans.items()} == {
        "boss": "claude", "coder": "codex"}


# --- quota auto-recovery ---------------------------------------------------------------------


async def test_quota_auto_recovery_does_not_enrol_an_orchestrate_flow(repo, monkeypatch):
    from garuda.flows.quota_recovery import RecoveryStore
    from garuda.flows.service import FlowExecutionService
    from garuda.runtime import strict_store as ss

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(_config([PLAN, SOLVE]))))
    ss.write_document(RecoveryStore().root / "settings.json", {
        "version": 1, "enabled": True, "codex_executable": "/usr/bin/codex"})
    script = Script()
    monkeypatch.setattr("garuda.flows.launch.launch_step", script)
    outcome = await FlowExecutionService().run("solve", "Add rate limiting", str(repo))
    assert outcome.flow.stopped.code == "flow.output_missing"  # the loop ran; no summary
    meta = SessionStore().load_meta(outcome.flow.flow_session)
    assert meta["quota_recovery"] == {"state": "unsupported", "reason":
                                      "quota recovery does not support orchestrate steps yet"}
    assert RecoveryStore().get(outcome.flow.flow_session) is None


# --- the dashboard preview -------------------------------------------------------------------


@pytest.mark.parametrize("how", ["admitted", "confined", "off"])
def test_the_dashboard_preview_decides_as_the_engine_does(how):
    from types import SimpleNamespace

    from garuda.interfaces.web.flows import SHAPE_CODES
    from garuda.scenarios.authority import flow_authority

    assert orchestrate.UNSUPPORTED_STOP in SHAPE_CODES
    approvals = {"confined_copies": True} if how == "confined" else None
    resolved = gy.resolve(gy.parse(_config([PLAN, SOLVE], approvals=approvals)), None)
    _switch(how != "off")
    flow = resolved.config["flows"]["solve"]
    plan = SimpleNamespace(kind="flow", target="solve", workspace="/w", provenance={},
                           checks=[], options={})
    context = SimpleNamespace(kind="flow", flow=flow, resolved=resolved, role_plans={})
    authority = flow_authority(plan, context, max_permission="yolo", server_epoch="",
                               backend_available=True, approval_available=True)
    assert authority["can_start"] is (how == "admitted")
    assert authority["envelope"]["flow"].get("orchestrate") is (True if how == "admitted" else None)
    codes = [row["code"] for row in authority["diagnostics"]]
    assert codes == {"admitted": [], "confined": [orchestrate.UNSUPPORTED_STOP],
                     "off": [orchestrate.DISABLED_STOP]}[how]
