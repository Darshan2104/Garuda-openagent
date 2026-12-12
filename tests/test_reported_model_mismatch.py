"""Garuda records the model the harness ran, not only the one it asked for (#1149).

The fake ACP agent selects the role's model, then names another in its
``usage_update`` (as Claude Code does when plan mode swaps ``haiku`` for sonnet).
"""

import json
import os
import shlex
import stat
import sys
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core import read_model
from garuda.core.sessions import SessionStore
from garuda.flows import review as rv
from garuda.runtime import roles

REPO = Path(__file__).resolve().parents[1]
ROLE = "version: 1\nroles:\n  coder: {harness: fakecfg, model_id: fake-small}\n"


def _harness(tmp_path, monkeypatch, *flags: str) -> Path:
    from tests.test_roles import _repo

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "fake-acp-shim"
    shim.write_text(f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(REPO))} exec "
                    f"{shlex.quote(sys.executable)} -m garuda.acp.fake_agent "
                    "--profile config-options --agent-info '{\"version\": \"1\"}' "
                    f"{' '.join(shlex.quote(f) for f in flags)} \"$@\"\n")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    settings = tmp_path / "settings.yaml"
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    settings.write_text("runtimes:\n  - runtime_id: fakecfg\n    kind: acp\n"
                        "    command: [fake-acp-shim]\n    version: '1'\n    setup: shim\n")
    monkeypatch.setitem(roles.PROVEN_OPTIONS, ("fakecfg", "1"),
                        {"model_id": "model", "effort": "effort"})
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ROLE)
    return _repo(tmp_path / "ws")


def _run_and_show(monkeypatch, capsys, ws) -> tuple[str, dict]:
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "run", "-t", "hello", "--workspace", str(ws),
                      "--role", "coder", "--workspace-kind", "local")
    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    code, shown = _main(monkeypatch, capsys, "sessions", "show", meta["session_id"], "--json",
                        "--workspace", str(ws))
    assert code == 0, shown
    return out, json.loads(shown)


def test_a_harness_that_ran_another_model_is_recorded_and_warned(tmp_path, monkeypatch, capsys):
    ws = _harness(tmp_path, monkeypatch, "--report-usage", "--usage-model", "claude-sonnet-5-5")

    out, row = _run_and_show(monkeypatch, capsys, ws)

    assert "[garuda] warning: fakecfg ran claude-sonnet-5-5, not the requested fake-small" in out
    assert row["reported_model"] == "claude-sonnet-5-5"
    assert row["requested_model"] == "fake-small"
    assert row["model_mismatch"] == {"requested": "fake-small", "reported": "claude-sonnet-5-5"}


@pytest.mark.parametrize("flags", [("--report-usage", "--usage-model", "fake-small"), ()])
def test_a_harness_that_ran_the_requested_model_is_no_mismatch(tmp_path, monkeypatch, capsys,
                                                                flags):
    ws = _harness(tmp_path, monkeypatch, *flags)

    out, row = _run_and_show(monkeypatch, capsys, ws)

    assert "not the requested" not in out
    assert row["reported_model"] == row["requested_model"] == "fake-small"
    assert row["model_mismatch"] is None


class _Store:
    def __init__(self, metas):
        self.metas = metas

    def load_meta(self, session_id):
        return self.metas[session_id]


def _meta(requested, ran):
    return {"role": {"acp_options": {"model": requested}},
            "usage_summary": {"segments": [{"model": ran}]}}


def test_review_independence_uses_the_model_that_ran():
    store = _Store({"reviewer": _meta("haiku", "claude-sonnet-5-5"),
                    "coder": _meta("haiku", "claude-haiku-4-5")})

    assert rv.reported_models(store, "reviewer") == ["claude-sonnet-5-5"]
    # The reviewer asked for the coder's model but ran another: no shared model.
    assert not any(rv.same_model(a, b) for a in rv.reported_models(store, "reviewer")
                   for b in rv.reported_models(store, "coder"))
    assert read_model.model_mismatch(store.load_meta("reviewer")) == {
        "requested": "haiku", "reported": "claude-sonnet-5-5"}
    # An alias of the model that ran is no mismatch.
    assert read_model.model_mismatch(store.load_meta("coder")) is None


def test_a_session_whose_usage_named_no_model_falls_back_to_the_requested_one():
    store = _Store({"s": {"role": {"acp_options": {"model": "haiku"}}}})

    assert rv.reported_models(store, "s") == ["haiku"]
    assert read_model.reported_model(store.load_meta("s")) == "haiku"
    assert read_model.model_mismatch(store.load_meta("s")) is None


def _review_shares_no_model(_root):
    store = _Store({"reviewer": _meta("haiku", "claude-sonnet-5-5"),
                    "coder": _meta("claude-haiku-4-5", "claude-haiku-4-5")})
    shared = [a for a in rv.reported_models(store, "reviewer")
              for b in rv.reported_models(store, "coder") if rv.same_model(a, b)]
    assert not shared, f"reviewer shared model {shared}"


def _requested_model_counts_as_ran(mp):
    """The pre-#1149 bug: the model asked for is always added to what ran."""
    real = rv.reported_models

    def planted(store, session_id):
        found = real(store, session_id)
        asked = read_model.requested_model(store.load_meta(session_id))
        return list(dict.fromkeys([*found, *([asked] if asked else [])]))

    mp.setattr(rv, "reported_models", planted)


def test_a_planted_requested_model_is_caught_by_review_independence(tmp_path):
    from tests.planted_bugs import Fault, assert_catches

    assert_catches(_review_shares_no_model,
                   Fault("requested-model-counts-as-ran", _requested_model_counts_as_ran,
                         r"reviewer shared model \['haiku'\]"), tmp_path)
