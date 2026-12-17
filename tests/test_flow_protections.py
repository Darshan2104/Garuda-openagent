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
from tests.test_flows import Fake, _block, _plan, _runner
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
