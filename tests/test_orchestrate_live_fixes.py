"""Three fixes from the first live runs of the ``orchestrate`` step (#1252): the prompts
name the commands a role approves, and ``flow show`` says why a lead turn was retried and
which silence limit its sessions have."""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import copy
import json

import pytest

from garuda.acp.allow_list import FORBIDDEN
from garuda.core import read_model
from garuda.core.sessions import SessionStore
from garuda.flows import delegate, engine, orchestrate, prompting
from garuda.interfaces.main import _flow_live_lines, _flow_silence_line
from tests.test_flow_delegate_edit import _files
from tests.test_orchestrate_loop import (  # noqa: F401 - fixtures
    API,
    ROLES,
    STEP,
    _config,
    _prompt,
    _receipt,
    _runner,
    _summary,
    _task,
    _tasks,
    _work,
    repo,
    switched_on,
)
from tests.test_orchestrate_resume import _labels, _main, _resume, _s

A2 = _work(("src/api/a.py", "a = 2\n"))
ALLOW = ["python3 -m pytest*", "npm test"]


def _roles(**more):
    roles = copy.deepcopy(ROLES)
    for name, spec in more.items():
        roles[name].update(spec)
    return roles


def _said(script, label):
    return script.launch(f"{STEP}:{label}").prompt


# --- 1. the approved commands ------------------------------------------------------------------


async def test_the_lead_and_the_agents_are_told_their_own_roles_commands(repo):
    script = _s(lead_1=_tasks(API), r1_api=A2, lead_2=_summary())
    result = await _runner(repo, script, _config(roles=_roles(
        boss={"approvals": {"allow": ALLOW}}, coder={"approvals": {"allow": ["make check"]}}),
    )).run()
    assert result.completed, result.stopped
    for label in ("lead-1", "lead-2"):
        assert "`python3 -m pytest*`, `npm test`" in _said(script, label)
        assert "a pipe, a redirect, chaining" in _said(script, label)
        assert "make check" not in _said(script, label)
    assert "`make check`" in _said(script, "r1-api") and "pytest" not in _said(script, "r1-api")


@pytest.mark.parametrize("role", [
    {}, {"approvals": {"allow": []}},
    {"approvals": {"allow": ALLOW}, "write_policy": "no-edits"},
    {"approvals": {"allow": ALLOW}, "harness": "native", "model_id": "m/1"},
], ids=["none", "empty", "read-only", "native"])
def test_a_role_that_nothing_extra_is_approved_for_is_told_nothing(repo, role):
    """A read-only role's list never applies, and a native one's only covers a harness's
    requests: Garuda's own rules decide there and say why they refuse a call."""
    from types import SimpleNamespace

    spec = {**ROLES["boss"], **role}
    plan = SimpleNamespace(kind="native" if spec["harness"] == "native" else "acp",
                           permissions=spec["permissions"], harness_mode=None, harness=None,
                           write_policy=spec.get("write_policy"), runtime_id=spec["harness"],
                           approvals_allow=tuple((spec.get("approvals") or {}).get("allow", ())))
    assert orchestrate._approved_commands(plan) == ()
    assert _prompt(allow=()) == _prompt() and prompting.commands_rule(()) == ""


def test_the_rule_is_short_and_names_what_an_allow_list_never_matches():
    rule = prompting.commands_rule(ALLOW)
    assert "\n" not in rule and len(rule) < 400
    assert {"|", ">"} < set(FORBIDDEN)  # the pipe and the redirect it warns of
    many = prompting.commands_rule([f"tool{n} " + "x" * 180 for n in range(32)])
    assert len(many) < prompting.COMMANDS_SHOWN + 400 and "(and 27 more)" in many


async def test_an_attempt_recorded_before_the_rule_is_resumed_as_it_was(repo, monkeypatch):
    """What an attempt depends on is the roles, not the prompt's text."""
    config = _config(roles=_roles(boss={"approvals": {"allow": ALLOW}}))
    first_script = _s(lead_1=_tasks(API), r1_api=A2, lead_2="no block",
                      lead_2_retry="still none")
    with monkeypatch.context() as patch:
        patch.setattr(prompting, "commands_rule", lambda allow: "")
        patch.setattr(orchestrate, "_retry", lambda lead: {})
        patch.setattr(orchestrate, "_silence_record", lambda *_a: {})
        first = await _runner(repo, first_script, config).run()
    assert not first.completed and "approved for you" not in _said(first_script, "lead-1")
    script = _s(lead_2=_summary())
    second = await _resume(repo, first, script, config)
    assert second.completed, second.stopped
    assert _labels(script) == ["lead-2"] and "approved for you" in _said(script, "lead-2")
    assert _files(repo)["src/api/a.py"] == "a = 2\n"


# --- 2. a retried lead turn --------------------------------------------------------------------


async def test_flow_show_says_which_lead_turn_was_retried_and_why(repo, monkeypatch, capsys):
    long = _task("api", "coder", ["src/api"], task="x" * 2_001)
    result = await _runner(repo, _s(
        lead_1=_tasks(long), lead_1_retry=_tasks(API), r1_api=A2,
        lead_2="no block", lead_2_retry=_summary())).run()
    assert result.completed, result.stopped
    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session)
    assert code == 0
    line, = [x for x in out.splitlines() if "was retried" in x]
    assert line.startswith("    lead: turn 1 was retried, its first reply could not be used: ")
    assert "2000" in line.replace(",", "")
    assert "lead: summary on turn 2 (after a retry: it has neither a tasks block nor" in out
    receipt = _receipt(result)
    assert receipt["rounds"][0]["lead"]["retry_reason"] in line


async def test_a_resume_keeps_the_reason_of_a_retry(repo):
    first = await _runner(repo, _s(lead_1="none", lead_1_retry=_tasks(API), r1_api=A2,
                                   lead_2="none", lead_2_retry="none")).run()
    second = await _resume(repo, first, _s(lead_2=_summary()))
    assert second.completed, second.stopped
    lead = _receipt(second)["rounds"][0]["lead"]
    assert lead["reused_from"] == 1 and "neither a tasks block" in lead["retry_reason"]


async def test_an_older_record_shows_the_code_and_a_turn_without_a_retry_nothing(repo):
    result = await _runner(repo, _s(lead_1="none", lead_1_retry=_tasks(API), r1_api=A2,
                                    lead_2=_summary())).run()
    receipt = copy.deepcopy(_receipt(result))
    del receipt["rounds"][0]["lead"]["retry_reason"]
    lines = orchestrate.table_lines(receipt)
    assert [x for x in lines if "was retried" in x] == [
        "lead: turn 1 was retried, its first reply could not be used: flow.output_missing"]
    assert "lead: summary on turn 2" in lines
    receipt["rounds"][0]["lead"]["retried"] = False
    assert not [x for x in orchestrate.table_lines(receipt) if "retried" in x]


# --- 3. the silence limit ----------------------------------------------------------------------


@pytest.mark.parametrize("limits, native, shown", [
    ({"silence_min": 10}, False, "silence: ok (limit for each lead and agent session: 600s"),
    ({"silence_min": 10, "tool_silence_min": 120}, True,
     "silence: ok (limit for each external harness session: 600s, 7200s during a tool call)"),
    ({"deadline_min": 5}, False, "silence: ok (no silence limit)"),
], ids=["external", "with a native agent", "no silence limit"])
async def test_flow_show_names_the_limit_of_a_running_steps_sessions(
        repo, limits, native, shown):
    seen = []

    async def lead(launch):
        live = read_model.flow_in_flight(SessionStore(), launch.flow_session)
        seen.append([x.strip() for x in _flow_live_lines(live) if "silence:" in x])
        return delegate_ok(_summary())

    from tests.test_flow_delegate import _ok as delegate_ok

    roles = _roles(coder={"harness": "native", "model_id": "m/1", "permissions": "smart"}
                   if native else {})
    result = await _runner(repo, _s(lead_1=lead), _config(limits=limits, roles=roles)).run()
    assert result.completed, result.stopped
    (line,), = seen
    assert line.startswith(shown), line


def test_a_step_of_native_roles_only_has_no_silence_limit():
    from types import SimpleNamespace

    limits = engine.StepLimits(silence_sec=600.0)
    plan = SimpleNamespace(kind="native")
    assert orchestrate._silence_record(limits, {"a": plan}) == {}


def test_another_steps_silence_line_is_unchanged(tmp_path):
    assert _flow_silence_line({"silence_state": "ok"}) == "silence: ok (no silence limit)"
    assert _flow_silence_line({"silence_state": "warn", "silence_limit_sec": 600.0,
                               "idle_sec": 500}) == "silence: warn (idle 500s of 600s limit)"
    path = tmp_path / "p.jsonl"  # a delegate step's start record is not read for limits
    path.write_text(json.dumps({"event": "start", "silence": {"silence_sec": 600}}) + "\n")
    assert read_model._session_silence(path) is None
    assert delegate.read_progress(path)
