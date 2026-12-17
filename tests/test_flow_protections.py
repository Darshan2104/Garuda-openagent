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
