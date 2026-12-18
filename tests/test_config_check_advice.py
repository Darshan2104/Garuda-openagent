"""Design advice in `garuda config check` (#1208): printed, never launched, never an exit code."""

import json

import pytest

from garuda.acp import options_probe
from garuda.config import flow_advice
from garuda.interfaces import config_check
from garuda.runtime import roles
from tests import test_config_check as base_tests
from tests.test_roles import _repo, _user_file

fakecfg = base_tests.fakecfg  # the fixture, shared

FLOW = """flows:
  f:
    steps:
      - {id: build, role: coder, outputs: [patch], retries: 1}
      - {id: notes, role: writer, write_policy: no-edits, inputs: [patch], outputs: [notes]}
"""
BASE = """version: 1
roles:
  coder: {harness: fakecfg, model_id: fake-large}
  writer: {harness: native, model_id: ollama/llama3}
"""
NO_SILENCE = ("[advice] flow f, step build: external role coder runs here with no silence limit "
              "or deadline; a harness that hangs keeps the flow waiting with nothing to stop it. "
              "Fix: add limits: {silence_min: 30} (or a deadline_min) on the step or the flow, "
              "or flows: {protections: true} in the user-level settings.yaml. "
              "(advice.no_silence_limit)")


@pytest.fixture(autouse=True)
def protections_setting_exists(monkeypatch):
    """NO_SILENCE names flows.protections, which only a Garuda with #1203 suggests."""
    monkeypatch.setattr(flow_advice, "protections_available", lambda: True)


@pytest.fixture
def nothing_launched(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("config check launched something")

    monkeypatch.setattr(options_probe, "run", forbidden)
    monkeypatch.setattr("garuda.agents.setup.RuntimeCatalog.discover", forbidden)


def _check(monkeypatch, capsys, ws, *flags):
    from tests.test_runtime_cli import _main

    return _main(monkeypatch, capsys, "config", "check", *flags, "--workspace", str(ws))


def _codes(out):
    return [line.rsplit("(", 1)[1].rstrip(")") for line in out.splitlines()
            if line.startswith("[advice]")]


def test_advice_is_printed_and_exit_stays_0(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(BASE + FLOW)

    code, out = _check(monkeypatch, capsys, fakecfg)

    assert code == 0, out
    lines = out.splitlines()
    assert lines[0].startswith("[not-checked] coder: fakecfg fake-large")
    assert lines[2:] == [line for line in lines if line.startswith("[advice]")]
    assert NO_SILENCE in lines
    assert any(line.startswith("[advice] flow f, step build: this step may edit and nothing "
                               "after it reviews") and line.endswith("(advice.edit_unchecked)")
               for line in lines)
    assert _codes(out) == ["advice.edit_unchecked", "advice.no_silence_limit",
                           "advice.retry_keeps_edits"]


def test_json_has_role_rows_then_advice_rows(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(BASE)
    _, plain = _check(monkeypatch, capsys, fakecfg, "--json")
    _user_file(BASE + FLOW)

    code, out = _check(monkeypatch, capsys, fakecfg, "--json")

    rows = json.loads(out)
    base = json.loads(plain)
    assert code == 0
    assert rows[:len(base)] == base
    advice = rows[len(base):]
    assert [r["code"] for r in advice] == ["advice.edit_unchecked", "advice.no_silence_limit",
                                           "advice.retry_keeps_edits"]
    for row in advice:
        assert row["status"] == "advice" and row["flow"] == "f" and row["step"] == "build"
        assert (row["role"], row["entry"], row["harness"], row["model_id"]) == (None,) * 4
        assert row["detail"] and row["fix"]


def test_a_role_error_keeps_exit_1_and_still_advises(fakecfg, nothing_launched, monkeypatch,
                                                      capsys):
    _user_file(BASE + "  bad: {harness: fakecfg, model_id: fake-large, effort: high}\n" + FLOW)
    monkeypatch.setitem(roles.PROVEN_OPTIONS, ("fakecfg", "1"), {"model_id": "model"})

    code, out = _check(monkeypatch, capsys, fakecfg)

    assert code == 1, out
    assert "[error] bad:" in out
    assert NO_SILENCE in out.splitlines()


def test_native_role_gets_no_silence_advice(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(BASE + """flows:
  g:
    steps:
      - {id: build, role: writer, outputs: [patch]}
      - {id: look, role: coder, write_policy: no-edits, inputs: [patch]}
""")

    code, out = _check(monkeypatch, capsys, fakecfg)

    assert code == 0, out
    assert "advice.no_silence_limit" in _codes(out)  # coder (ACP), on step look
    assert "flow g, step look: external role coder" in out
    assert "flow g, step build: external" not in out  # writer is native


def test_configured_checks_remove_edit_unchecked(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(BASE + FLOW)
    assert "advice.edit_unchecked" in _codes(_check(monkeypatch, capsys, fakecfg)[1])
    _user_file(BASE + FLOW + "checks:\n  - {run: 'true'}\n")

    code, out = _check(monkeypatch, capsys, fakecfg)

    assert code == 0, out
    assert "advice.edit_unchecked" not in _codes(out)


def test_protections_on_removes_silence_advice(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(BASE + FLOW)
    monkeypatch.setattr(flow_advice, "protections_on", lambda: True)

    code, out = _check(monkeypatch, capsys, fakecfg)

    assert code == 0, out
    assert "advice.no_silence_limit" not in _codes(out)
    assert "advice.edit_unchecked" in _codes(out)


def test_protections_is_read_once(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(BASE + FLOW + "  h:\n    steps:\n      - {id: x, role: coder, write_policy: no-edits}\n")
    calls = []
    monkeypatch.setattr(flow_advice, "protections_on", lambda: calls.append(1) or False)

    _check(monkeypatch, capsys, fakecfg)

    assert calls == [1]


def test_without_flows_the_output_is_unchanged(fakecfg, nothing_launched, monkeypatch, capsys):
    _user_file(base_tests.ROLES)
    rows = config_check.check_roles(fakecfg)

    code, out = _check(monkeypatch, capsys, fakecfg)
    _, as_json = _check(monkeypatch, capsys, fakecfg, "--json")

    assert code == (1 if any(r['status'] == 'error' for r in rows) else 0)
    assert out == "\n".join(config_check.render(rows)) + "\n"
    assert as_json == json.dumps(rows, indent=2) + "\n"
    _user_file("version: 1\n")
    assert _check(monkeypatch, capsys, fakecfg) == (0, "No roles to check.\n")


def test_no_garuda_yaml_is_unchanged(fakecfg, nothing_launched, monkeypatch, capsys):
    code, out = _check(monkeypatch, capsys, fakecfg)

    assert code == 0
    assert out == "No garuda.yaml (user or project). `garuda init` proposes one.\n"


def test_probe_launches_nothing_extra_for_advice(fakecfg, monkeypatch, capsys):
    _user_file(BASE + FLOW)
    seen = []
    monkeypatch.setattr(options_probe, "run", lambda *a, **k: seen.append(1))

    def probe_plan(manifest, record, plan):
        seen.append(plan.runtime_id)

    rows = config_check.check_roles(fakecfg, probe=True, probe_plan=probe_plan)

    assert all(r["status"] != "advice" for r in rows)
    assert seen == ["fakecfg"]  # one probe for the one ACP role, none for its flow


def test_untrusted_project_flow_text_cannot_inject(fakecfg, nothing_launched, monkeypatch, capsys,
                                                    tmp_path):
    repo = _repo(tmp_path / "repo")
    _user_file(BASE)
    (repo / "garuda.yaml").write_text(
        'version: 1\nflows:\n  p:\n    description: "a\\x1b[31mb\\nc"\n    steps:\n'
        "      - {id: build, role: coder, outputs: [patch]}\n")

    code, out = _check(monkeypatch, capsys, repo)

    assert code == 0, out
    assert "\x1b" not in out
    assert "flow p, step build" in out  # the project's flow was loaded and advised
    assert all(line.startswith(("[", "No ")) for line in out.splitlines())
    assert len(out.splitlines()) == 2 + len(_codes(out))  # two role rows
