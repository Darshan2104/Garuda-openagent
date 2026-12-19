"""The shared ``flows.protections`` switch and its per-flow record (#1203)."""

import logging
import os
import uuid
from pathlib import Path

import pytest

from garuda.core.acceptance_records import digest
from garuda.core.sessions import SessionStore
from garuda.flows import branching, protections
from garuda.flows.engine import StepResult
from tests.test_flows import CONFIG, Fake, _block, _plan, _runner
from tests.test_flows import repo as repo  # noqa: F401 - fixture


def _settings() -> Path:
    return Path(os.environ["GARUDA_GLOBAL_SETTINGS"])


def _write(text: str) -> None:
    _settings().write_text(text)


async def _patch(launch):
    return StepResult(str(uuid.uuid4()), True, _block("patch", "x"))


async def _failed(launch):
    return StepResult(str(uuid.uuid4()), False, "")


def _meta(session):
    return SessionStore().load_meta(session)


def _ok(repo):
    return Fake(repo, {"plan": _plan, "build": _patch})


# --- enabled() ------------------------------------------------------------------------


def test_absent_file_is_off():
    assert not _settings().exists()
    assert protections.enabled() is False


@pytest.mark.parametrize("text, expected", [
    ("flows:\n  protections: true\n", True),
    ("flows:\n  protections: false\n", False),
    ("flows:\n  branching: true\n", False),
    ("other: 1\n", False),
])
def test_enabled_reads_the_flows_mapping(text, expected, caplog):
    _write(text)
    with caplog.at_level(logging.WARNING):
        assert protections.enabled() is expected
    assert not caplog.records


@pytest.mark.parametrize("text", [
    'flows:\n  protections: "yes"\n',
    "flows:\n  protections: 1\n",
    "flows:\n  bogus: true\n",
    "flows: [1]\n",
    "flows: [\n",
])
def test_invalid_settings_are_off_with_one_warning(text, caplog):
    _write(text)
    with caplog.at_level(logging.WARNING):
        assert protections.enabled() is False
    assert [r.name for r in caplog.records] == ["garuda.flows.protections"]
    assert len(caplog.records[0].getMessage()) < 400


def test_works_alongside_branching():
    _write("flows:\n  branching: true\n  protections: true\n")
    assert protections.enabled() is True
    assert branching.enabled() is True


def test_flows_parser_knows_the_key():
    assert branching.parse_flows_settings({"protections": True})["branching"] is False


# --- record / recorded / applies --------------------------------------------------------


def test_record_round_trip_and_malformed_values():
    assert protections.record(True) == {"version": 1, "on": True}
    assert protections.recorded({protections.META_KEY: protections.record(True)}) is True
    assert protections.recorded({protections.META_KEY: protections.record(False)}) is False
    for bad in ({"version": 2, "on": True}, {"version": 1, "on": "true"}, {"version": 1, "on": 1},
                {"version": 1.0, "on": True}, {"version": 1, "on": True, "x": 1},
                {"on": True}, "x", [], None):
        assert protections.recorded({protections.META_KEY: bad}) is False
    for meta in (None, [], "x", {}):
        assert protections.recorded(meta) is False


def test_applies_only_to_a_plain_flow():
    assert protections.applies(launch_kind="flow", background=False) is True
    assert protections.applies(launch_kind="run", background=False) is False
    assert protections.applies(launch_kind="flow", background=True) is False


# --- the engine -------------------------------------------------------------------------


async def test_a_flow_started_on_records_it(repo):
    _write("flows:\n  protections: true\n")
    runner = _runner(repo, _ok(repo))
    result = await runner.run()
    assert result.completed, result.stopped
    assert runner.protections is True
    assert _meta(result.flow_session)["flow_protections"] == {"version": 1, "on": True}


async def test_a_flow_started_off_has_no_key(repo):
    runner = _runner(repo, _ok(repo))
    result = await runner.run()
    assert runner.protections is False
    assert "flow_protections" not in _meta(result.flow_session)


@pytest.mark.parametrize("change", ["off", "deleted"])
async def test_a_resume_keeps_the_recorded_on_value(repo, change):
    _write("flows:\n  protections: true\n")
    first = await _runner(repo, Fake(repo, {"plan": _plan, "build": _failed})).run()
    assert first.stopped is not None
    assert _meta(first.flow_session)["flow_protections"] == {"version": 1, "on": True}
    if change == "off":
        _write("flows:\n  protections: false\n")
    else:
        _settings().unlink()
    runner = _runner(repo, Fake(repo, {"build": _patch}), flow_session=first.flow_session)
    result = await runner.run(resume=True)
    assert result.completed, result.stopped
    assert runner.protections is True


async def test_a_resume_keeps_the_recorded_off_value(repo):
    first = await _runner(repo, Fake(repo, {"plan": _plan, "build": _failed})).run()
    assert first.stopped is not None
    _write("flows:\n  protections: true\n")
    runner = _runner(repo, Fake(repo, {"build": _patch}), flow_session=first.flow_session)
    result = await runner.run(resume=True)
    assert result.completed, result.stopped
    assert runner.protections is False
    assert "flow_protections" not in _meta(first.flow_session)


async def test_the_definition_digest_does_not_depend_on_the_switch(repo):
    off = _runner(repo, _ok(repo))
    await off.run()
    _write("flows:\n  protections: true\n")
    on = _runner(repo, _ok(repo))
    assert digest(on.flow) == digest(off.flow)
    await on.run()
    assert on.protections is True
    assert digest(on.flow) == digest(off.flow)


# --- the silence watchdog and infra_wait defaults ------------------------------------------

OVERLOADED = 'agent error -32603: Internal error: API Error: 529 {"error":{"type":"overloaded_error"}}'


async def _infra(launch):
    return StepResult(str(uuid.uuid4()), False, "", error=OVERLOADED, error_code="AcpRemoteError")


async def _silent(launch):
    return StepResult(str(uuid.uuid4()), False, "", liveness="silence")


def test_default_limits_follow_the_switch_and_explicit_keys():
    assert protections.default_limits({}, {}, True) == {"silence_min": 30, "tool_silence_min": 120}
    assert protections.default_limits({}, {}, False) == {}
    for flow, step in [({"limits": {"silence_min": 5}}, {}), ({}, {"limits": {"silence_min": 5}}),
                       ({"limits": {"tool_silence_min": 9}}, {}),
                       ({}, {"limits": {"tool_silence_min": 9}})]:
        assert protections.default_limits(flow, step, True) == {}
    assert protections.default_limits({"limits": {"deadline_min": 5}}, {}, True) == {
        "silence_min": 30, "tool_silence_min": 120}


def test_infra_wait_on_prefers_an_explicit_key():
    assert protections.infra_wait_on({}, True) is True
    assert protections.infra_wait_on({}, False) is False
    assert protections.infra_wait_on({"infra_wait": False}, True) is False
    assert protections.infra_wait_on({"infra_wait": True}, False) is True


def test_step_limits_with_the_switch():
    from garuda.flows.engine import DEFAULT_TOOL_SILENCE_MIN, step_limits

    on = step_limits({}, {}, protections=True)
    assert (on.silence_sec, on.tool_silence_sec, on.deadline_sec) == (1800, 7200, None)
    assert step_limits({}, {}) is None
    assert step_limits({}, {}, protections=False) is None
    explicit = step_limits({"limits": {"silence_min": 5}}, {}, protections=True)
    assert explicit.silence_sec == 300
    assert explicit.tool_silence_sec == max(300, DEFAULT_TOOL_SILENCE_MIN * 60)


async def _stop_code(repo, build, flow_extra=None, on=True):
    from tests.test_flows import CONFIG
    if on:
        _write("flows:\n  protections: true\n")
    config = CONFIG
    if flow_extra:
        import copy
        config = copy.deepcopy(CONFIG)
        config["flows"]["pbr"].update(flow_extra)
    fake = Fake(repo, {"plan": _plan, "build": build})
    result = await _runner(repo, fake, config=config).run()
    return result, fake


async def test_infra_failure_waits_only_with_the_switch(repo):
    result, _ = await _stop_code(repo, _infra, on=True)
    assert result.stopped.code == "flow.infra_wait"


async def test_infra_failure_is_a_step_failure_with_the_switch_off(repo):
    result, _ = await _stop_code(repo, _infra, on=False)
    assert result.stopped.code == "flow.step_failed"


async def test_an_explicit_infra_wait_false_wins(repo):
    result, _ = await _stop_code(repo, _infra, {"infra_wait": False}, on=True)
    assert result.stopped.code == "flow.step_failed"


async def test_silence_stops_a_flow_started_on(repo):
    result, fake = await _stop_code(repo, _silent, on=True)
    assert result.stopped.code == "flow.step_silent"
    build = [launch for launch in fake.launches if launch.step_id == "build"][0]
    assert build.limits is not None and build.limits.watchdog is not None


@pytest.mark.parametrize("first_on", [False, True])
async def test_a_resume_uses_the_recorded_infra_wait_value(repo, first_on):
    if first_on:
        _write("flows:\n  protections: true\n")
    first = await _runner(repo, Fake(repo, {"plan": _plan, "build": _infra})).run()
    assert first.stopped.code == ("flow.infra_wait" if first_on else "flow.step_failed")
    _write("flows:\n  protections: %s\n" % ("false" if first_on else "true"))
    runner = _runner(repo, Fake(repo, {"build": _infra}), flow_session=first.flow_session)
    again = await runner.run(resume=True)
    assert again.stopped.code == ("flow.infra_wait" if first_on else "flow.step_failed")


# --- one automatic retry of a failed read-only step ---------------------------------------


def _config(steps=None, roles=None, **flow):
    import copy

    from tests.test_flows import CONFIG
    config = copy.deepcopy(CONFIG)
    if roles:
        config["roles"].update(roles)
    if steps:
        config["flows"]["pbr"]["steps"] = steps
    config["flows"]["pbr"].update(flow)
    return config


def _flaky(fails=1):
    state = {"n": 0}

    async def behave(launch):
        state["n"] += 1
        if state["n"] <= fails:
            return await _failed(launch)
        return await _plan(launch)
    return behave


@pytest.mark.parametrize("step, expected", [
    ({"id": "a", "retries": 0}, 0),
    ({"id": "a", "retries": 2}, 2),
])
@pytest.mark.parametrize("on, read_only, refused", [
    (True, True, False), (True, False, False), (False, True, False), (True, True, True)])
def test_default_retries_explicit_wins(step, expected, on, read_only, refused):
    assert protections.default_retries(step, on=on, read_only=read_only, refused=refused) == expected


@pytest.mark.parametrize("step, on, read_only, refused, expected", [
    ({"id": "a"}, True, True, False, 1),
    ({"id": "a"}, True, False, False, 0),
    ({"id": "a"}, True, True, True, 0),
    ({"id": "a", "on_result": {}}, True, True, False, 0),
    ({"id": "a"}, False, True, False, 0),
])
def test_default_retries_table(step, on, read_only, refused, expected):
    assert protections.default_retries(step, on=on, read_only=read_only, refused=refused) == expected


async def test_a_read_only_step_is_retried_once_with_the_switch(repo):
    from garuda.flows.engine import RETRY_NOTE
    _write("flows:\n  protections: true\n")
    fake = Fake(repo, {"plan": _flaky(), "build": _patch})
    result = await _runner(repo, fake).run()
    assert result.completed, result.stopped
    plans = [launch for launch in fake.launches if launch.step_id == "plan"]
    assert [launch.attempt for launch in plans] == [1, 2]
    assert RETRY_NOTE not in plans[0].prompt and RETRY_NOTE in plans[1].prompt


async def test_a_readonly_role_step_is_retried_once_with_the_switch(repo):
    _write("flows:\n  protections: true\n")
    config = _config(
        roles={"scout": {"harness": "native", "permissions": "readonly"}},
        steps=[{"id": "plan", "role": "scout", "outputs": ["plan"]},
               {"id": "build", "role": "coder", "inputs": ["plan"], "outputs": ["patch"]}])
    fake = Fake(repo, {"plan": _flaky(), "build": _patch})
    result = await _runner(repo, fake, config=config).run()
    assert result.completed, result.stopped
    assert [launch.attempt for launch in fake.launches if launch.step_id == "plan"] == [1, 2]


async def test_an_editing_step_is_never_retried_automatically(repo):
    _write("flows:\n  protections: true\n")
    fake = Fake(repo, {"plan": _plan, "build": _failed})
    result = await _runner(repo, fake).run()
    assert result.stopped.code == "flow.step_failed"
    assert [launch.attempt for launch in fake.launches if launch.step_id == "build"] == [1]


async def test_explicit_retries_zero_wins_with_the_switch(repo):
    _write("flows:\n  protections: true\n")
    config = _config(steps=[{"id": "plan", "role": "planner", "outputs": ["plan"], "retries": 0},
                            {"id": "build", "role": "coder", "inputs": ["plan"],
                             "outputs": ["patch"]}])
    fake = Fake(repo, {"plan": _flaky(), "build": _patch})
    result = await _runner(repo, fake, config=config).run()
    assert result.stopped.code == "flow.step_failed"
    assert len(fake.launches) == 1


async def test_the_default_retry_is_off_with_the_switch_off(repo):
    fake = Fake(repo, {"plan": _flaky(), "build": _patch})
    result = await _runner(repo, fake).run()
    assert result.stopped.code == "flow.step_failed"
    assert len(fake.launches) == 1
    assert "flow_protections_applied" not in _meta(result.flow_session)


@pytest.mark.parametrize("owner", ["verification_request", "quota_recovery", "require_owned"])
async def test_a_mode_that_refuses_retries_gets_no_default(repo, owner):
    """The flow is not refused (no explicit ``retries``); the step just has no automatic retry."""
    _write("flows:\n  protections: true\n")
    runner = _runner(repo, Fake(repo, {"plan": _flaky(), "build": _patch}))
    runner.protections = True
    setattr(runner, owner, True if owner == "require_owned" else object())
    plan = runner.steps[0]
    assert runner._retries(plan) == 0
    assert "read_only_retry" not in runner._applied_protections()
    runner.verification_request = runner.quota_recovery = None
    runner.require_owned = False
    assert runner._retries(plan) == 1
    # Only an explicit `retries` is refused at the start of a run.
    setattr(runner, owner, True if owner == "require_owned" else object())
    try:
        await runner.run()
    except Exception as exc:  # noqa: BLE001 - the stub owner fails later, never on the default
        assert getattr(exc, "code", None) != "flow.retries_unsupported"


async def test_a_resume_with_the_switch_now_on_does_not_retry(repo):
    first = await _runner(repo, Fake(repo, {"plan": _flaky(), "build": _patch})).run()
    assert first.stopped.code == "flow.step_failed"
    _write("flows:\n  protections: true\n")
    fake = Fake(repo, {"plan": _flaky(fails=5), "build": _patch})
    runner = _runner(repo, fake, flow_session=first.flow_session)
    result = await runner.run(resume=True)
    assert runner.protections is False
    assert result.stopped.code == "flow.step_failed"
    assert [launch.attempt for launch in fake.launches] == [2]


# --- what the switch added: record and `flow show` ------------------------------------------

# The test config's roles are native: no ACP step, so no silence watchdog is recorded.
APPLIED = {"infra_wait": True, "read_only_retry": ["plan"]}


async def test_an_on_flow_records_what_it_got(repo):
    _write("flows:\n  protections: true\n")
    result = await _runner(repo, _ok(repo)).run()
    assert _meta(result.flow_session)["flow_protections_applied"] == APPLIED


def test_applied_leaves_out_what_the_flow_said_itself():
    flow = {"infra_wait": False, "limits": {"silence_min": 5}}
    steps = [{"id": "a", "role": "r", "retries": 1}, {"id": "b", "role": "r"},
             {"id": "c", "role": "r", "on_result": {}}]
    acp = {"a", "b", "c"}
    assert protections.applied(flow, steps, read_only_ids={"a", "b", "c"}, refused=False,
                               acp_ids=acp) == {"read_only_retry": ["b"]}
    assert protections.applied({}, steps, read_only_ids={"b"}, refused=True, acp_ids=acp) \
        == {"silence": {"silence_min": 30, "tool_silence_min": 120, "steps": ["a", "b", "c"]},
            "infra_wait": True}
    assert flow == {"infra_wait": False, "limits": {"silence_min": 5}}


def _on(rec):
    return {"flow_protections": {"version": 1, "on": True}, "flow_protections_applied": rec}


def test_show_line():
    rec = {"silence": {"silence_min": 30, "tool_silence_min": 120, "steps": ["plan", "build"]},
           **APPLIED}
    assert protections.show_line(_on(rec)) == (
        "  protections: on when started (flows.protections): silence watchdog 30/120 min on "
        "ACP steps plan, build; infra_wait; one retry of a failed read-only step on plan")
    assert protections.show_line({}) is None
    assert protections.show_line({"flow_protections_applied": APPLIED}) is None
    for bad in ("x", {"other": 1}, {"infra_wait": False}, {"read_only_retry": "plan"},
                {"read_only_retry": ["bad id\nx"]}, {"read_only_retry": ["a" * 65]},
                {"read_only_retry": [f"s{i}" for i in range(51)]},
                {"silence": {"silence_min": 31, "tool_silence_min": 120, "steps": ["a"]}},
                {"silence": {"silence_min": 30, "tool_silence_min": 120, "steps": []}}):
        assert protections.show_line(_on(bad)) is None


async def test_flow_show_prints_the_line_for_an_on_flow_only(repo, monkeypatch, capsys):
    import json

    from tests.test_runtime_cli import _main
    _write("flows:\n  protections: true\n")
    on = await _runner(repo, _ok(repo)).run()
    _settings().unlink()
    off = await _runner(repo, _ok(repo)).run()
    code, out = _main(monkeypatch, capsys, "flow", "show", on.flow_session)
    assert code == 0 and "  protections: on when started (flows.protections): " in out
    code, out = _main(monkeypatch, capsys, "flow", "show", off.flow_session)
    assert code == 0 and "protections:" not in out
    code, out = _main(monkeypatch, capsys, "flow", "show", on.flow_session, "--json")
    assert json.loads(out)["protections"]["flow_protections_applied"] == APPLIED
    code, out = _main(monkeypatch, capsys, "flow", "show", off.flow_session, "--json")
    assert "protections" not in json.loads(out)


async def test_a_reviewed_flows_terminal_reviewer_is_not_listed_for_a_retry(repo):
    # The terminal reviewer runs once per review round, never through the retry loop.
    _write("flows:\n  protections: true\n")
    config = {**CONFIG, "flows": {"pbr": {"steps": [
        {"id": "plan", "role": "planner", "outputs": ["plan"]},
        {"id": "build", "role": "coder", "inputs": ["plan"], "outputs": ["patch"],
         "review": {"by": "reviewer", "max_rounds": 1, "independent": False}},
        {"id": "review", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]}]}}}
    runner = _runner(repo, _ok(repo), config=config)
    runner.protections = True
    assert runner._applied_protections()["read_only_retry"] == ["plan"]


def test_a_native_step_is_not_listed_for_the_watchdog():
    steps = [{"id": "a", "role": "r"}, {"id": "b", "role": "n"}]
    out = protections.applied({}, steps, read_only_ids=set(), refused=False, acp_ids={"a"})
    assert out["silence"]["steps"] == ["a"]
    assert "silence" not in protections.applied({}, steps, read_only_ids=set(), refused=False,
                                                acp_ids=set())


def test_applied_without_the_infra_wait_default():
    assert "infra_wait" not in protections.applied(
        {}, [], read_only_ids=set(), refused=False, acp_ids=set(), infra_wait=False)


def test_doctor_reports_an_invalid_protections_value():
    from garuda.interfaces.onboarding import _global_settings_diagnostics
    _write('flows:\n  protections: "yes"\n')
    assert any("protections" in str(d) for d in _global_settings_diagnostics())


def test_doctor_accepts_a_valid_protections_value():
    from garuda.interfaces.onboarding import _global_settings_diagnostics
    _write("flows:\n  protections: true\n")
    assert not any("flows" in str(d) for d in _global_settings_diagnostics())


async def test_a_dashboard_owned_flow_gets_no_infra_wait_default(repo):
    import copy
    runner = _runner(repo, _ok(repo))
    runner.protections = True
    assert runner._infra_wait_on() is True
    runner.operation_binding = {"operation_id": "x"}
    assert not runner._infra_wait_on()
    assert "infra_wait" not in runner._applied_protections()
    runner.flow = {**copy.deepcopy(runner.flow), "infra_wait": True}
    assert runner._infra_wait_on() is True


def test_infra_wait_message_without_a_waiting_process():
    from garuda.flows import infra_wait
    wait = {"n": 1, "delay_sec": 30, "waited_sec": 0, "resume_at": 0}
    msg = infra_wait.message("f", wait, "R", waits=False)
    assert "waits" not in msg and "R runs the step again" in msg
    assert infra_wait.message("f", wait, "R", waits=True) == infra_wait.message("f", wait, "R")


# --- the repeat_watch key (#1206 part 4) ---------------------------------------------------

def _watch_config(flow):
    return {"version": 1, "roles": {"r": {"harness": "native"}}, "flows": {"f": flow}}


def test_repeat_watch_is_stored_only_when_written():
    from garuda.config import garuda_yaml as gy

    plain = gy.parse(_watch_config({"steps": [{"id": "a", "role": "r"}]}))["flows"]["f"]
    assert "repeat_watch" not in plain and "repeat_watch" not in plain["steps"][0]
    # The digest of a flow without the key is today's: the parsed definition is unchanged.
    assert plain == {"steps": [{"id": "a", "role": "r"}]}
    assert digest(plain) == digest({"steps": [{"id": "a", "role": "r"}]})
    keyed = gy.parse(_watch_config({"repeat_watch": False, "steps": [
        {"id": "a", "role": "r", "repeat_watch": True}]}))["flows"]["f"]
    assert keyed["repeat_watch"] is False and keyed["steps"][0]["repeat_watch"] is True
    assert digest(keyed) != digest(plain)


@pytest.mark.parametrize("value", ["yes", 1, 0, None, [True]])
def test_repeat_watch_must_be_true_or_false(value):
    from garuda.config import garuda_yaml as gy

    with pytest.raises(gy.GarudaConfigError, match=r"flows\.f\.repeat_watch.*true or false"):
        gy.parse(_watch_config({"repeat_watch": value, "steps": [{"role": "r"}]}))
    with pytest.raises(gy.GarudaConfigError,
                       match=r"flows\.f\.steps\[0\]\.repeat_watch.*true or false"):
        gy.parse(_watch_config({"steps": [{"role": "r", "repeat_watch": value}]}))


@pytest.mark.parametrize("step, expect", [
    ({"parallel": ["r", "r2"]}, "a parallel group cannot set repeat_watch"),
    ({"delegate": {"lead": "r", "worker": "r"}}, "a delegate step cannot set repeat_watch"),
    ({"delegate": {"mode": "edit", "lead": "r", "worker": "r"}},
     "a delegate step cannot set repeat_watch"),
    ({"signoff": {"artifact": "plan"}}, "a signoff step cannot set repeat_watch"),
    ({"check": "true"}, "a check step cannot set repeat_watch"),
])
def test_repeat_watch_is_refused_on_every_step_but_a_role_step(step, expect):
    from garuda.config import garuda_yaml as gy

    config = _watch_config({"steps": [{"id": "p", "role": "r", "outputs": ["plan"]},
                                      {**step, "repeat_watch": False}]})
    config["roles"]["r2"] = {"harness": "native"}
    with pytest.raises(gy.GarudaConfigError, match=r"flows\.f\.steps\[1\]\.repeat_watch") as err:
        gy.parse(config)
    assert expect in str(err.value)


def test_repeat_watch_on_step_then_flow_then_switch():
    on = protections.repeat_watch_on
    assert on({}, {}, True) is True and on({}, {}, False) is False
    assert on({"repeat_watch": False}, {}, True) is False
    assert on({"repeat_watch": True}, {}, False) is True
    assert on({"repeat_watch": True}, {"repeat_watch": False}, True) is False
    assert on({"repeat_watch": False}, {"repeat_watch": True}, False) is True


def test_applied_lists_the_steps_the_switch_watched():
    steps = [{"id": "a", "role": "r"}, {"id": "b", "role": "r"},
             {"id": "c", "role": "r", "repeat_watch": True},
             {"id": "d", "role": "r", "repeat_watch": False}, {"id": "e", "role": "n"}]
    kw = {"read_only_ids": set(), "refused": False, "acp_ids": set(), "infra_wait": False}
    assert protections.applied({}, steps, watch_ids={"a", "b", "c", "d"}, **kw) == {
        "repeat_watch": ["a", "b"]}
    assert protections.applied({}, steps, **kw) == {}
    for flow in ({"repeat_watch": True}, {"repeat_watch": False}):
        assert protections.applied(flow, steps, watch_ids={"a", "b"}, **kw) == {}


def test_show_line_prints_the_watched_steps():
    rec = {**APPLIED, "repeat_watch": ["plan", "build"]}
    assert protections.show_line(_on(rec)) == (
        "  protections: on when started (flows.protections): infra_wait; one retry of a failed "
        "read-only step on plan; repeated-failure watch on ACP steps plan, build")
    assert protections.show_line(_on({"repeat_watch": ["build"]})) == (
        "  protections: on when started (flows.protections): repeated-failure watch on ACP "
        "steps build")
    assert protections.show_line(_on(APPLIED)) == (
        "  protections: on when started (flows.protections): infra_wait; one retry of a failed "
        "read-only step on plan")
    for bad in ([], "build", ["bad id\nx"], [1], True, None):
        assert protections.show_line(_on({**APPLIED, "repeat_watch": bad})) is None, bad


def test_a_native_role_step_is_not_listed_for_the_repeat_watch(repo):
    # The test config's roles are native: _turn_spec gives them no spec, so nothing is listed.
    runner = _runner(repo, _ok(repo))
    runner.protections = True
    assert "repeat_watch" not in runner._applied_protections()
