"""Branch on a step result, with a required loop limit (#1054)."""

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import branching, engine
from garuda.flows.engine import FlowRunner, StepResult
from garuda.workspace.lease import LeaseStore
from tests.planted_bugs import Fault, assert_catches
from tests.test_flows import CONFIG, Fake, _block, _plan, _runner
from tests.test_flows import repo as repo  # noqa: F401 - fixture

ROLES = {"planner": {"harness": "native", "model_id": "p/1", "write_policy": "no-edits"},
         "coder": {"harness": "native", "model_id": "c/1"},
         "tester": {"harness": "native", "model_id": "t/1", "write_policy": "no-edits"},
         "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}


def _config(*steps):
    return {"version": 1, "roles": ROLES, "flows": {"pbr": {"steps": list(steps)}}}


BUILD = {"id": "build", "role": "coder", "outputs": ["patch"]}


def _check(**extra):
    return {"id": "check", "role": "tester", "inputs": ["patch"], "outputs": ["notes"],
            "on_result": {"flow.step_failed": "fix"}, **extra}


FIX = {"id": "fix", "role": "coder", "outputs": ["patch"], "on_result": {"done": "check"}}
LOOP = _config(BUILD, _check(max_hops=2), FIX)


@pytest.fixture
def branching_on():
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  branching: true\n")


async def _patch(launch):
    return StepResult(str(uuid.uuid4()), True, _block("patch", f"{launch.step_id} {launch.attempt}"))


def _checks(*passes):
    """A check step that fails or passes per attempt, as listed."""
    results = list(passes)

    async def check(launch):
        if results.pop(0):
            return StepResult(str(uuid.uuid4()), True, _block("notes", "all green"))
        return StepResult(str(uuid.uuid4()), False, "")

    return check


def _launched(fake):
    return [(launch.step_id, launch.attempt) for launch in fake.launches]


def _branch(session):
    return SessionStore().load_meta(session).get("flow_branch")


# --- a. check fails, fix, check passes ----------------------------------------------


async def test_a_failed_check_routes_to_fix_and_back_until_it_passes(repo, branching_on):
    fake = Fake(repo, {"build": _patch, "check": _checks(False, True), "fix": _patch})
    result = await _runner(repo, fake, config=LOOP).run()

    assert result.completed, result.stopped
    assert _launched(fake) == [("build", 1), ("check", 1), ("fix", 1), ("check", 2)]
    assert [(r["step"], r["attempt"], r["status"], (r.get("stop") or {}).get("code"))
            for r in result.receipts] == [
        ("build", 1, "done", None), ("check", 1, "stopped", "flow.step_failed"),
        ("check", 2, "done", None), ("fix", 1, "done", None)]
    # Every visit is its own attempt with the usual two journal entries.
    entries = engine.journal(SessionStore(), result.flow_session)
    assert [(e["event"], e["step"], e["attempt"]) for e in entries] == [
        (event, step, attempt) for step, attempt in _launched(fake)
        for event in ("intent", "receipt")]
    state = _branch(result.flow_session)
    assert state["hops"] == {"check": 1, "fix": 1}
    assert state["next"] == {"step": None, "attempt": 1}
    assert [(row["step"], row["attempt"], row["result"], row["to"]) for row in state["path"]] == [
        ("build", 1, "done", "check"), ("check", 1, "flow.step_failed", "fix"),
        ("fix", 1, "done", "check"), ("check", 2, "done", None)]
    # The second check is handed fix's patch, the latest one.
    assert "| fix 1" in fake.launches[-1].prompt
    # fix is told, from Garuda's own record, why it runs; the other visits are not.
    note = ("[garuda] This step runs because step check (attempt 1) stopped with "
            "flow.step_failed")
    assert [note in launch.prompt for launch in fake.launches] == [False, False, True, False]
    assert SessionStore().load_meta(result.flow_session)["flow_state"] == "completed"


def test_flow_show_prints_the_path_taken(repo, branching_on, monkeypatch, capsys):
    from garuda.flows import lookup
    from tests.test_runtime_cli import _main

    fake = Fake(repo, {"build": _patch, "check": _checks(False, True), "fix": _patch})
    result = asyncio.run(_runner(repo, fake, config=LOOP).run())
    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session)
    assert code == 0, out
    assert ("  path: build#1 -done-> check#1 -flow.step_failed-> fix#1 -done-> check#2 -done-> "
            "end (hops: check 1, fix 1)") in out
    assert "check (attempt 2): done" in out
    shown = lookup.shown(SessionStore(), result.flow_session)
    assert shown["branch"]["hops"] == {"check": 1, "fix": 1}
    json.dumps(shown, default=str)


# --- b. max_hops reached stops as resumable -------------------------------------------


async def test_max_hops_reached_stops_resumably_and_resume_runs_the_check_again(
        repo, branching_on):
    config = _config(BUILD, _check(max_hops=1), FIX)
    fake = Fake(repo, {"build": _patch, "check": _checks(False, False), "fix": _patch})
    result = await _runner(repo, fake, config=config).run()

    assert result.stopped.code == branching.MAX_HOPS_STOP
    assert result.stopped.step == "check"
    assert _launched(fake) == [("build", 1), ("check", 1), ("fix", 1), ("check", 2)]
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == branching.MAX_HOPS_STOP
    assert meta["flow_branch"]["next"] == {"step": "check", "attempt": 3}
    # The path keeps the attempt that stopped the flow and names what a resume runs.
    assert branching.path_line(meta["flow_branch"]).endswith(
        "fix#1 -done-> check#2 -flow.step_failed-> stopped (flow.max_hops_reached); "
        "next: check#3 (hops: check 1, fix 1)")
    assert LeaseStore().holders_of(repo) == []

    fake = Fake(repo, {"check": _checks(True)})
    resumed = await _runner(repo, fake, config=config,
                            flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert _launched(fake) == [("check", 3)]
    assert _branch(result.flow_session)["hops"] == {"check": 1, "fix": 1}


async def test_an_exhausted_route_fails_again_on_resume_without_running_fix(repo, branching_on):
    config = _config(BUILD, _check(max_hops=1), FIX)
    fake = Fake(repo, {"build": _patch, "check": _checks(False, False), "fix": _patch})
    first = await _runner(repo, fake, config=config).run()
    fake = Fake(repo, {"check": _checks(False)})
    again = await _runner(repo, fake, config=config,
                          flow_session=first.flow_session).run(resume=True)
    assert again.stopped.code == branching.MAX_HOPS_STOP
    assert _launched(fake) == [("check", 3)]


# --- c. load-time refusals ------------------------------------------------------------


@pytest.mark.parametrize("steps, match", [
    ((BUILD, _check(), FIX), "undeclared loop"),
    ((BUILD, _check(max_hops=1, on_result={"flow.step_failed": "nope"}), FIX), "no step 'nope'"),
    ((BUILD, _check(max_hops=1, on_result={"check_failed": "fix"}), FIX), "unknown result"),
    ((BUILD, {**BUILD, "id": "other", "max_hops": 2}), "applies only to a step with on_result"),
    ((BUILD, _check(max_hops=1, on_result={"flow.step_failed": "check"}), FIX),
     "cannot route to itself"),
    (({**BUILD, "on_result": {"done": "check"}},
      _check(max_hops=1, on_result={"done": "build", "flow.step_failed": "fix"}),
      {**FIX, "on_result": {"done": "build"}}),
     "can never finish"),
    ((BUILD, _check(max_hops=1), FIX, {"id": "rev", "parallel": ["tester", "reviewer"]}),
     "parallel or delegate"),
    ((BUILD, _check(max_hops=1, retries=1), FIX), "both on_result and retries"),
    (({**BUILD, "review": {"by": "reviewer"}, "on_result": {"done": "fix"}},
      {**FIX, "on_result": {"done": "rev"}},
      {"id": "rev", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]}),
     "reviewed step cannot route"),
    (({**BUILD, "on_result": {"flow.step_failed": "fix"}}, {**FIX, "on_result": {"done": "build"}},
      {"id": "never", "role": "tester", "inputs": ["patch"], "outputs": ["notes"],
       "on_result": {"flow.step_failed": "fix"}}), "undeclared loop"),
    ((BUILD, _check(max_hops=11), FIX), r"max_hops"),
    ((BUILD, _check(max_hops=1), {**FIX, "outputs": ["patch", "findings"]},
      {"id": "report", "role": "tester", "inputs": ["findings"], "outputs": ["notes"]}),
     "cannot be the only producer"),
    ((BUILD, _check(max_hops=1), FIX,
      {"id": "report", "role": "tester", "inputs": [{"type": "patch", "from": "fix"}],
       "outputs": ["notes"]}),
     "cannot be the only producer"),
])
def test_a_branch_graph_that_cannot_run_is_refused_at_load(steps, match):
    with pytest.raises(gy.GarudaConfigError, match=match):
        gy.parse(_config(*steps))


def test_an_input_a_settled_step_always_produces_is_accepted():
    """A later step may read ``patch``: build always produces it, fix only sometimes."""
    gy.parse(_config(BUILD, _check(max_hops=1), FIX,
                     {"id": "report", "role": "tester", "inputs": ["patch", "notes"],
                      "outputs": ["review"]}))


def test_a_branching_flow_with_a_signoff_step_is_refused_at_load():
    """#1053 x #1054: a route could skip a sign-off or re-run the step it approved,
    and a rejection reruns the producer outside the branch path; refused, not merged."""
    plan = {"id": "plan", "role": "planner", "outputs": ["plan"]}
    gate = {"id": "approve", "signoff": {"artifact": "plan"}}
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(_config(plan, gate, BUILD, _check(max_hops=1), FIX))
    assert refused.value.code == branching.SIGNOFF_UNSUPPORTED_CODE
    assert refused.value.path == "flows.pbr.steps[1].signoff"
    # A sign-off step itself never routes; without on_result the flow loads as before.
    with pytest.raises(gy.GarudaConfigError, match="cannot set on_result"):
        gy.parse(_config(plan, {**gate, "on_result": {"done": "build"}}, BUILD))
    gy.parse(_config(plan, gate, BUILD))


def test_an_unreachable_step_is_refused():
    with pytest.raises(gy.GarudaConfigError, match="can never run"):
        gy.parse(_config({**BUILD, "on_result": {"done": "check"}},
                         {"id": "orphan", "role": "tester"},
                         {**_check(max_hops=1), "on_result": {"done": "fix"}},
                         {**FIX, "on_result": {"flow.step_failed": "check"}, "max_hops": 1}))


# --- d. resume mid-loop keeps the hop count -------------------------------------------


async def test_resume_mid_loop_keeps_the_hop_count(repo, branching_on):
    config = _config(BUILD, _check(max_hops=1), FIX)

    async def fix_fails(launch):
        return StepResult(str(uuid.uuid4()), False, "")

    fake = Fake(repo, {"build": _patch, "check": _checks(False), "fix": fix_fails})
    first = await _runner(repo, fake, config=config).run()
    assert first.stopped.code == "flow.step_failed" and first.stopped.step == "fix"
    assert _branch(first.flow_session)["hops"] == {"check": 1}
    assert branching.path_line(_branch(first.flow_session)).endswith(
        "check#1 -flow.step_failed-> fix#1 -flow.step_failed-> stopped; next: fix#2 "
        "(hops: check 1)")

    # The resume runs fix again (a new attempt), then check; its failure finds the
    # hop already taken before the stop, so it is not a second fix round.
    fake = Fake(repo, {"check": _checks(False), "fix": _patch})
    resumed = await _runner(repo, fake, config=config,
                            flow_session=first.flow_session).run(resume=True)
    assert resumed.stopped.code == branching.MAX_HOPS_STOP
    assert _launched(fake) == [("fix", 2), ("check", 2)]
    assert _branch(first.flow_session)["hops"] == {"check": 1, "fix": 1}
    # fix's new attempt is still told which check attempt sent the flow there.
    assert "step check (attempt 1) stopped with flow.step_failed" in fake.launches[0].prompt


class _DiesAfterReceipt(FlowRunner):
    """The flow's process dies after an attempt's receipt, before its route is recorded."""

    async def _publish(self, session_id, updates, **kw):
        state = updates.get("flow_branch")
        if state and len(state["path"]) == self.die_at and not getattr(self, "died", False):
            self.died = True
            raise RuntimeError("the flow's process died")
        return await super()._publish(session_id, updates, **kw)


@pytest.mark.parametrize("die_at, resumed_launches", [
    (1, [("check", 1), ("fix", 1), ("check", 2)]),   # build#1 done, never run again
    (2, [("fix", 1), ("check", 2)]),                 # check#1 failed: its route is taken now
])
async def test_resume_decides_a_settled_attempt_instead_of_running_it_again(
        repo, branching_on, die_at, resumed_launches):
    resolved = gy.resolve(gy.parse(LOOP), None)
    fake = Fake(repo, {"build": _patch, "check": _checks(False), "fix": _patch})
    runner = _DiesAfterReceipt(SessionStore(), repo, "pbr", resolved.config["flows"]["pbr"],
                               resolved, task="ship it", launcher=fake)
    runner.die_at = die_at
    with pytest.raises(RuntimeError):
        await runner.run()

    checks = [False, True] if die_at == 1 else [True]
    fake = Fake(repo, {"build": _patch, "check": _checks(*checks), "fix": _patch})
    resumed = await _runner(repo, fake, config=LOOP,
                            flow_session=runner.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert _launched(fake) == resumed_launches
    assert _branch(runner.flow_session)["hops"] == {"check": 1, "fix": 1}


async def test_a_missing_branch_record_fails_closed_on_resume(repo, branching_on):
    fake = Fake(repo, {"build": _patch, "check": _checks(False), "fix": _patch})
    config = _config(BUILD, _check(max_hops=1), {**FIX, "on_result": {"done": "check"}})

    async def fix_fails(launch):
        return StepResult(str(uuid.uuid4()), False, "")

    fake = Fake(repo, {"build": _patch, "check": _checks(False), "fix": fix_fails})
    first = await _runner(repo, fake, config=config).run()
    SessionStore().update_meta(first.flow_session, {"flow_branch": None})
    fake = Fake(repo, {})
    resumed = await _runner(repo, fake, config=config,
                            flow_session=first.flow_session).run(resume=True)
    assert resumed.stopped.code == branching.STATE_INVALID_STOP
    assert fake.launches == []


# --- e. a review after a fix step binds to the new candidate --------------------------

REVIEWED = _config(
    {**BUILD, "review": {"by": "reviewer", "max_rounds": 0}},
    _check(max_hops=1),
    {**FIX, "on_result": {"done": "build"}},
    {"id": "review", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]})


async def _review_after_fix(root):
    work = root / "work"
    work.mkdir()
    from tests.test_planted_bugs import _git

    _git(work, "init", "-q")
    (work / "a.txt").write_text("a\n")
    _git(work, "add", ".")
    _git(work, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")

    async def edit(launch):
        (work / "a.txt").write_text(f"{launch.step_id} {launch.attempt}\n")
        return await _patch(launch)

    async def approve(launch):
        return StepResult(str(uuid.uuid4()), True, _block("review", "verdict: approve"))

    fake = Fake(work, {"build": edit, "check": _checks(False, True), "fix": edit,
                       "review": approve})
    result = await _runner(work, fake, config=REVIEWED).run()
    assert result.completed, f"stopped with {result.stopped}"
    approval = SessionStore().load_meta(result.flow_session)["review_approvals"]["build"]
    candidate = approval["candidate"]
    assert candidate["attempt"] == 2, f"the approval names build attempt {candidate['attempt']}"
    assert _launched(fake) == [("build", 1), ("review", 1), ("check", 1), ("fix", 1),
                               ("build", 2), ("review", 2), ("check", 2)], _launched(fake)
    rows = {(r["step"], r["attempt"]): r for r in result.receipts}
    assert candidate["workspace_version"] == rows[("build", 2)]["workspace_version_after"]
    assert candidate["workspace_version"] != rows[("build", 1)]["workspace_version_after"]
    assert approval["reviewer"]["attempt"] == 2
    assert approval["reviewer"]["session_id"] == rows[("review", 2)]["session_id"]


def _revisit_skips_review(mp):
    original = FlowRunner._review_loop

    async def keep_old_approval(self, step, terminal, done, lease, tried, **kw):
        if step["id"] in self._review_approvals:
            return  # a revisit that trusts the earlier approval
        return await original(self, step, terminal, done, lease, tried, **kw)

    mp.setattr(FlowRunner, "_review_loop", keep_old_approval)


def test_a_review_after_a_fix_step_binds_to_the_new_candidate(tmp_path, monkeypatch):
    settings = tmp_path / "settings.yaml"
    settings.write_text("flows:\n  branching: true\n")
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    assert_catches(_review_after_fix,
                   Fault("revisit-keeps-old-approval", _revisit_skips_review,
                         r"approval names build attempt 1"),
                   tmp_path / "runs")


# --- f. the flag is off by default ----------------------------------------------------


def test_with_the_flag_off_a_branching_flow_is_refused_before_any_session(repo):
    store = SessionStore()
    before = store.list_sessions(limit=None)
    with pytest.raises(gy.GarudaConfigError) as caught:
        _runner(repo, Fake(repo, {}), config=LOOP)
    assert caught.value.code == branching.DISABLED_STOP
    assert caught.value.path == "flows.pbr.steps[1].on_result"
    assert "flows: {branching: true}" in str(caught.value)
    assert store.list_sessions(limit=None) == before
    assert LeaseStore().holders_of(repo) == []
    assert branching.enabled() is False


@pytest.mark.parametrize("flag", ["off", "on"])
async def test_a_flow_without_on_result_runs_exactly_as_before(repo, monkeypatch, flag):
    if flag == "on":
        Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows: {branching: true}\n")
    flow = gy.parse(CONFIG)["flows"]["pbr"]
    assert flow == {"steps": [{"id": "plan", "role": "planner", "outputs": ["plan"]},
                              {"id": "build", "role": "coder", "inputs": ["plan"],
                               "outputs": ["patch"]}]}

    async def never(*args, **kwargs):
        raise AssertionError("a linear flow ran the branching loop")

    monkeypatch.setattr(FlowRunner, "_run_branching", never)
    fake = Fake(repo, {"plan": _plan, "build": _patch})
    result = await _runner(repo, fake).run()
    assert result.completed
    assert "flow_branch" not in SessionStore().load_meta(result.flow_session)
    assert [e["event"] for e in engine.journal(SessionStore(), result.flow_session)] == [
        "intent", "receipt", "intent", "receipt"]


# --- g. the checked-flow digest covers the branch graph -------------------------------


def test_the_flow_digest_covers_targets_and_max_hops():
    from garuda.core.acceptance_records import digest

    base = gy.parse(LOOP)["flows"]["pbr"]
    hops = gy.parse(_config(BUILD, _check(max_hops=3), FIX))["flows"]["pbr"]
    other = gy.parse(_config(BUILD, _check(max_hops=2), {**FIX, "on_result": {"done": "build"}}))
    assert len({digest(base), digest(hops), digest(other["flows"]["pbr"])}) == 3
    linear = gy.parse(CONFIG)["flows"]["pbr"]
    assert all("on_result" not in s and "max_hops" not in s for s in linear["steps"])


# --- h. modes the first version refuses -----------------------------------------------


@pytest.mark.parametrize("owner", ["verification_request", "operation_binding", "quota_recovery"])
async def test_checked_owned_and_quota_recovered_runs_refuse_branching(repo, branching_on, owner):
    fake = Fake(repo, {})
    runner = _runner(repo, fake, config=LOOP)
    setattr(runner, owner, {} if owner == "operation_binding" else object())
    with pytest.raises(engine.FlowStopped) as caught:
        await runner.run()
    assert caught.value.code == branching.UNSUPPORTED_STOP
    assert fake.launches == [] and LeaseStore().holders_of(repo) == []


def test_a_dashboard_start_blocks_a_branching_flow():
    from garuda.scenarios.authority import _owned_shape_blockers

    blockers = []
    _owned_shape_blockers("pbr", gy.parse(LOOP)["flows"]["pbr"],
                          lambda code, message, fix: blockers.append(code), checked=False)
    assert blockers == [branching.UNSUPPORTED_STOP]



def test_a_read_only_dashboard_shows_the_branching_blocker(monkeypatch):
    from types import SimpleNamespace

    from garuda.interfaces.web import flows as web_flows

    def authority(plan, context, **_):
        blockers = []
        from garuda.scenarios.authority import _owned_shape_blockers

        _owned_shape_blockers("pbr", gy.parse(LOOP)["flows"]["pbr"],
                              lambda code, message, fix: blockers.append(
                                  {"code": code, "message": message, "fix": fix}),
                              checked=False)
        return {"diagnostics": blockers}

    monkeypatch.setattr(web_flows, "flow_authority", authority)
    monkeypatch.setattr(web_flows, "_probe", lambda *a: None)
    ctx = SimpleNamespace(allow_run=False, flow_starts=None)
    start = web_flows._start(ctx, "pbr", Path("."), object(), None)
    assert {r["code"] for r in start["reasons"]} == {"dashboard.read_only",
                                                     branching.UNSUPPORTED_STOP}, start

# --- i. the setting ----------------------------------------------------------------------


@pytest.mark.parametrize("text, on", [
    ("flows:\n  branching: true\n", True), ("flows:\n  branching: false\n", False),
    ("flows:\n  branching: 'yes'\n", False), ("flows:\n  other: 1\n", False),
    ("flows: [1]\n", False), ("other: 1\n", False), (": : :\n", False),
])
def test_only_a_true_bool_turns_branching_on(text, on):
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(text)
    assert branching.enabled() is on


def test_doctor_reports_a_malformed_flows_setting():
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  branching: 'yes'\n")
    found = [d for d in _global_settings_diagnostics() if d.code == "settings.invalid"]
    assert any(" flows: branching must be true or false" in d.message for d in found), found
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  branching: true\n")
    assert not [d for d in _global_settings_diagnostics() if d.code == "settings.invalid"]


def test_branching_and_keep_awake_share_the_flows_setting():
    """``flows.branching`` (#1054) and ``flows.keep_awake`` (#1050) live in one entry."""
    from garuda.interfaces.onboarding import _global_settings_diagnostics
    from garuda.runtime import keep_awake

    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "flows:\n  branching: true\n  keep_awake: true\n")
    assert branching.enabled() is True and keep_awake.enabled() is True
    assert not [d for d in _global_settings_diagnostics() if d.code == "settings.invalid"]
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "flows:\n  branching: true\n  keep_awake: 'yes'\n")
    assert branching.enabled() is True and keep_awake.enabled() is False
    found = [d for d in _global_settings_diagnostics() if d.code == "settings.invalid"]
    assert any("keep_awake must be true or false" in d.message for d in found), found
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  sleepy: true\n")
    found = [d for d in _global_settings_diagnostics() if d.code == "settings.invalid"]
    assert len(found) == 1 and "unknown key(s) sleepy" in found[0].message, found


async def test_an_infrastructure_failure_in_a_routed_step_waits_and_never_routes(
        repo, branching_on):
    """With ``infra_wait: true`` (#1051) a routed step's network, provider or harness
    failure stops with the resumable ``flow.infra_wait`` like any step: it is never a
    route result, takes no hop, and a resume runs the same step as its next attempt."""
    config = _config(BUILD, _check(max_hops=2), FIX)
    config["flows"]["pbr"]["infra_wait"] = True

    async def overloaded(launch):
        return StepResult(str(uuid.uuid4()), False, "", error="agent error: 529 overloaded",
                          error_code="AcpRemoteError")

    fake = Fake(repo, {"build": _patch, "check": overloaded, "fix": _patch})
    result = await _runner(repo, fake, config=config).run()
    assert result.stopped.code == engine.INFRA_WAIT_STOP
    assert result.stopped.step == "check"
    assert _launched(fake) == [("build", 1), ("check", 1)]
    state = _branch(result.flow_session)
    assert state["hops"] == {}
    assert state["path"][-1] == {"step": "check", "attempt": 1, "result": engine.INFRA_WAIT_STOP,
                                 "to": None, "stop": engine.INFRA_WAIT_STOP}
    assert state["next"] == {"step": "check", "attempt": 2}

    fake = Fake(repo, {"check": _checks(True)})
    resumed = await _runner(repo, fake, config=config,
                            flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert _launched(fake) == [("check", 2)]
    assert _branch(result.flow_session)["hops"] == {}


def test_routable_results_are_the_retryable_stops():
    assert branching.ROUTABLE_STOPS == engine.RETRYABLE_STOPS


# --- j. CLI and the main line ----------------------------------------------------------


async def test_a_check_that_passes_first_time_never_runs_the_branch_step(repo, branching_on):
    fake = Fake(repo, {"build": _patch, "check": _checks(True), "fix": _patch})
    result = await _runner(repo, fake, config=LOOP).run()
    assert result.completed, result.stopped
    assert _launched(fake) == [("build", 1), ("check", 1)]
    state = _branch(result.flow_session)
    assert state["hops"] == {} and state["next"] == {"step": None, "attempt": 1}


def test_cli_flag_off_refuses_a_branching_flow_before_any_session(repo, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    gy.user_path().write_text(gy.dump(LOOP))
    fake = Fake(repo, {"build": _patch, "check": _checks(False, True), "fix": _patch})
    monkeypatch.setattr("garuda.flows.launch.launch_step", fake)
    before = SessionStore().list_sessions(limit=None)
    code, out = _main(monkeypatch, capsys, "flow", "run", "pbr", "-t", "ship it",
                      "--workspace", str(repo))
    assert code != 0 and branching.DISABLED_STOP in out, out
    assert fake.launches == [] and SessionStore().list_sessions(limit=None) == before
    assert LeaseStore().holders_of(repo) == []


def test_cli_runs_a_branching_flow_end_to_end(repo, branching_on, monkeypatch, capsys):
    from garuda.flows.quota_recovery import RecoveryStore
    from tests.test_runtime_cli import _main

    monkeypatch.setattr(RecoveryStore, "settings", lambda self: {"enabled": True})

    gy.user_path().write_text(gy.dump(LOOP))
    fake = Fake(repo, {"build": _patch, "check": _checks(False, True), "fix": _patch})
    monkeypatch.setattr("garuda.flows.launch.launch_step", fake)
    code, out = _main(monkeypatch, capsys, "flow", "run", "pbr", "-t", "ship it",
                      "--workspace", str(repo))
    assert code == 0, out
    assert _launched(fake) == [("build", 1), ("check", 1), ("fix", 1), ("check", 2)]
    # The step lines list attempts by step; the path line gives the order they ran in.
    assert ("[garuda] path: build#1 -done-> check#1 -flow.step_failed-> fix#1 -done-> "
            "check#2 -done-> end (hops: check 1, fix 1)") in out, out
    # Quota recovery, when enabled, names branching flows as unsupported.
    flow_id = json.loads([line for line in out.splitlines() if line.startswith("{")][-1])[
        "flow_session"]
    assert SessionStore().load_meta(flow_id)["quota_recovery"] == {
        "state": "unsupported", "reason": "quota recovery does not support protected/"
        "check-enabled, parallel, delegate, retrying or branching flows"}


def test_cli_resumes_a_flow_stopped_on_max_hops(repo, branching_on, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    gy.user_path().write_text(gy.dump(_config(BUILD, _check(max_hops=1), FIX)))
    fake = Fake(repo, {"build": _patch, "check": _checks(False, False), "fix": _patch})
    monkeypatch.setattr("garuda.flows.launch.launch_step", fake)
    code, out = _main(monkeypatch, capsys, "flow", "run", "pbr", "-t", "ship it",
                      "--workspace", str(repo))
    assert code == 3 and branching.MAX_HOPS_STOP in out, out
    flow_id = json.loads([line for line in out.splitlines() if line.startswith("{")][-1])[
        "flow_session"]
    fake = Fake(repo, {"check": _checks(True)})
    monkeypatch.setattr("garuda.flows.launch.launch_step", fake)
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out
    assert _launched(fake) == [("check", 3)]
    assert ("[garuda] path: build#1 -done-> check#1 -flow.step_failed-> fix#1 -done-> check#2 "
            "-flow.step_failed-> stopped (flow.max_hops_reached); check#3 -done-> end "
            "(hops: check 1, fix 1)") in out, out
