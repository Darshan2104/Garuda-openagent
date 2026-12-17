"""``flows.protections`` waits in process for ``garuda flow run`` (#1203), end to end.

A flow with no ``infra_wait`` key waits out a transient failure when the switch is on:
the fake ACP agent fails once, the CLI waits and runs the step again.
"""

import os
import sys
from pathlib import Path

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import engine
from tests.test_flow_infra_wait import _cli, _codes, _flow_run
from tests.test_flow_infra_wait import clock as clock  # noqa: F401 - fixture
from tests.test_flow_infra_wait import repo as repo  # noqa: F401 - fixture


def _switch_on() -> None:
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    path.write_text(path.read_text() + "flows:\n  protections: true\n", encoding="utf-8")


def test_an_on_flow_without_infra_wait_waits_in_process(repo, tmp_path, monkeypatch, capsys,
                                                        clock):
    _cli(tmp_path, monkeypatch, "transient-then-done", infra=False)
    _switch_on()
    code, out, last = _flow_run(monkeypatch, capsys, repo)
    assert code == 0, out
    assert clock == [30]
    rows = engine.receipts(SessionStore(), last["flow_session"])
    assert _codes(rows) == [("build", 1, "flow.infra_wait"), ("build", 2, None)]
    meta = SessionStore().load_meta(last["flow_session"])
    assert meta["flow_state"] == "completed"
    assert meta["flow_protections_applied"]["infra_wait"] is True


def test_an_on_checked_flow_without_infra_wait_waits_in_process(repo, tmp_path, monkeypatch,
                                                                capsys, clock):
    if sys.platform != "linux":
        pytest.skip("owned flow checks require Linux")
    _cli(tmp_path, monkeypatch, "transient-then-done", infra=False)
    _switch_on()
    code, out, last = _flow_run(monkeypatch, capsys, repo, "--check", "true")
    assert code == 0, out
    assert clock == [30]
    rows = engine.receipts(SessionStore(), last["flow_session"])
    assert _codes(rows) == [("build", 1, "flow.infra_wait"), ("build", 2, None)]
    meta = SessionStore().load_meta(last["flow_session"])
    assert meta["flow_state"] == "completed"
    assert meta["state"]["verification"]["status"] == "passed"
