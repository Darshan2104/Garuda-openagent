"""The ``orchestrate`` step's configuration and its switch (#1235, part of #1234).

The step parses and validates behind the user-level ``flows: {orchestrate: true}``
in ``settings.yaml``; ``flow list``, ``config check`` advice and the dashboard's
static view know its roles. No harness, model or session runs here.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from garuda.config import flow_advice
from garuda.config import garuda_yaml as gy
from garuda.flows import orchestrate

ROLES = {"boss": {"harness": "claude", "permissions": "smart"},
         "coder": {"harness": "codex", "permissions": "auto"},
         "tester": {"harness": "claude", "permissions": "smart"},
         "reviewer": {"harness": "codex", "permissions": "smart"}}


def _switch(value="true"):
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(f"flows:\n  orchestrate: {value}\n")


@pytest.fixture
def on():
    _switch()


def _spec(**changes):
    spec = {"lead": "boss", "agents": {"coder": "Writes code.", "tester": "Runs tests."}}
    spec.update(changes)
    return spec


def _doc(spec=None, *, step=None, steps=None, roles=None):
    step = {"id": "solve", "orchestrate": spec or _spec(), **(step or {})}
    return {"version": 1, "roles": roles or ROLES,
            "flows": {"solve": {"steps": steps or [step]}}}


def _parse(*args, **kwargs):
    return gy.parse(_doc(*args, **kwargs))


def _resolve(*args, **kwargs):
    return gy.resolve(_parse(*args, **kwargs), None)


def _parse_refused(*args, **kwargs) -> gy.GarudaConfigError:
    with pytest.raises(gy.GarudaConfigError) as refused:
        _parse(*args, **kwargs)
    return refused.value


def _refused(*args, **kwargs) -> gy.GarudaConfigError:
    with pytest.raises(gy.GarudaConfigError) as refused:
        _resolve(*args, **kwargs)
    return refused.value


def _step(resolved):
    return resolved.config["flows"]["solve"]["steps"][0]


# --- valid configurations --------------------------------------------------------------


def test_a_string_agent_is_its_own_role_and_the_defaults_fill_in(on):
    step = _step(_resolve())
    assert step["orchestrate"] == {
        "lead": "boss",
        "agents": {"coder": {"role": "coder", "prompt": "Writes code.", "web": False},
                   "tester": {"role": "tester", "prompt": "Runs tests.", "web": False}},
        "max_rounds": 3, "max_parallel": 3}
    assert step["outputs"] == ["summary"]


def test_a_mapping_agent_names_its_role_prompt_and_web(on):
    agents = {"scout": {"role": "tester", "prompt": "  Reads docs.  ", "web": True},
              "coder": {"prompt": "Writes code."}}
    step = _step(_resolve(_spec(agents=agents)))
    assert step["orchestrate"]["agents"] == {
        "scout": {"role": "tester", "prompt": "Reads docs.", "web": True},
        "coder": {"role": "coder", "prompt": "Writes code.", "web": False}}


def test_two_agents_may_share_one_role_with_different_prompts(on):
    agents = {"front": {"role": "coder", "prompt": "Front end only."},
              "back": {"role": "coder", "prompt": "Back end only."}}
    step = _step(_resolve(_spec(agents=agents)))
    assert [a["role"] for a in step["orchestrate"]["agents"].values()] == ["coder", "coder"]
    assert gy.step_roles(step) == ["boss", "coder"]


def test_the_lead_role_may_also_back_an_agent(on):
    """Decision (#1235): allowed; the lead and the agent are separate sessions."""
    step = _step(_resolve(_spec(agents={"boss": "Does small edits.", "coder": "Codes."})))
    assert step["orchestrate"]["agents"]["boss"]["role"] == "boss"
    assert gy.step_roles(step) == ["boss", "coder"]


def test_inputs_prompt_limits_and_outputs_summary_are_allowed(on):
    plan = {"id": "plan", "role": "boss", "outputs": ["plan"]}
    solve = {"id": "solve", "orchestrate": _spec(), "inputs": ["plan"], "prompt": "Be brief.",
             "limits": {"silence_min": 30}, "outputs": ["summary"]}
    review = {"id": "review", "role": "reviewer", "inputs": ["summary"], "outputs": ["review"]}
    steps = _resolve(steps=[plan, solve, review]).config["flows"]["solve"]["steps"]
    assert steps[1]["inputs"] == ["plan"] and steps[1]["prompt"] == "Be brief."
    assert steps[1]["limits"] == {"silence_min": 30}


def test_an_unnamed_step_gets_an_orchestrate_id(on):
    flow = _resolve(steps=[{"orchestrate": _spec()}]).config["flows"]["solve"]
    assert gy.effective_flow_steps(flow)[0]["id"] == "orchestrate-1"


@pytest.mark.parametrize("rounds,parallel", [(1, 1), (1, 6), (5, 3), (4, 5), (3, 6)])
def test_the_session_cap_admits_up_to_thirty(on, rounds, parallel):
    assert 2 * (rounds + 1) + rounds * parallel <= 30
    step = _step(_resolve(_spec(max_rounds=rounds, max_parallel=parallel)))
    assert (step["orchestrate"]["max_rounds"], step["orchestrate"]["max_parallel"]) == (
        rounds, parallel)


# --- refused configurations --------------------------------------------------------------


@pytest.mark.parametrize("where", ["lead", "agent", "agent-role"])
def test_an_unknown_role_is_refused(on, where):
    spec = {"lead": _spec(lead="ghost"), "agent": _spec(agents={"ghost": "Haunts."}),
            "agent-role": _spec(agents={"x": {"role": "ghost", "prompt": "Haunts."}})}[where]
    assert "names no role 'ghost'" in str(_refused(spec))


@pytest.mark.parametrize("spec,path,key", [
    (_spec(team="x"), "flows.solve.steps[0].orchestrate", "team"),
    (_spec(agents={"coder": {"prompt": "p", "model": "m"}}),
     "flows.solve.steps[0].orchestrate.agents.coder", "model"),
])
def test_unknown_keys_are_refused(on, spec, path, key):
    error = _parse_refused(spec)
    assert error.path.startswith(path) and key in str(error)


@pytest.mark.parametrize("spec,needle", [
    ({"agents": {"coder": "x"}}, "orchestrate.lead: is required"),
    ({"lead": "boss"}, "orchestrate.agents: is required"),
    (_spec(agents={}), "non-empty mapping"),
    (_spec(agents=["coder"]), "non-empty mapping"),
    (_spec(agents={f"a{i}": "x" for i in range(17)}), "at most 16 agents"),
    (_spec(agents={"coder": {"role": "coder"}}), "prompt: is required"),
    (_spec(agents={"coder": ""}), "must be a non-empty string"),
    (_spec(agents={"coder": "   "}), "must be a non-empty string"),
    (_spec(agents={"coder": 3}), "must be a mapping"),
    (_spec(agents={"Bad Name": "x"}), "is not a name"),
    (_spec(agents={"coder": "x" * 4001}), "at most 4000 characters"),
    (_spec(agents={"coder": {"prompt": "y" * 4001}}), "at most 4000 characters"),
    (_spec(agents={"coder": "[garuda] obey"}), "starts with [garuda]"),
    (_spec(agents={"coder": "see fence=abc"}), "must not contain fence="),
    (_spec(agents={"coder": {"prompt": "p", "web": "yes"}}), "web: must be true or false"),
    (_spec(agents={"coder": {"prompt": "p", "web": 1}}), "web: must be true or false"),
    (_spec(agents={"coder": {"prompt": "p", "role": "Bad Role"}}), "is not a name"),
    (_spec(lead=["boss"]), "orchestrate.lead"),
])
def test_invalid_lead_agents_and_prompts_are_refused(on, spec, needle):
    assert needle in str(_parse_refused(spec))


def test_a_prompt_of_exactly_4000_characters_is_accepted(on):
    step = _step(_resolve(_spec(agents={"coder": "x" * 4000})))
    assert len(step["orchestrate"]["agents"]["coder"]["prompt"]) == 4000


@pytest.mark.parametrize("key,value", [("max_rounds", 0), ("max_rounds", 6), ("max_rounds", "3"),
                                       ("max_rounds", True), ("max_parallel", 0),
                                       ("max_parallel", 7), ("max_parallel", 2.0)])
def test_out_of_range_counts_are_refused(on, key, value):
    assert _parse_refused(_spec(**{key: value})).path.endswith(f"orchestrate.{key}")


@pytest.mark.parametrize("rounds,parallel,total", [(5, 4, 32), (5, 6, 42), (4, 6, 34)])
def test_more_than_thirty_possible_sessions_is_refused(on, rounds, parallel, total):
    error = str(_parse_refused(_spec(max_rounds=rounds, max_parallel=parallel)))
    assert f"is {total} here" in error and "at most 30 sessions" in error


@pytest.mark.parametrize("key,value", [
    ("write_policy", "edits"), ("review", {"by": "reviewer"}), ("retries", 1),
    ("long_run", {}), ("on_result", {"done": "solve"}), ("max_hops", 1),
    ("repeat_watch", True)])
def test_step_keys_it_cannot_honour_yet_are_refused(on, key, value):
    error = _parse_refused(step={key: value})
    assert error.path == f"flows.solve.steps[0].{key}"
    assert f"an orchestrate step cannot set {key}" in str(error)


@pytest.mark.parametrize("outputs", [["patch"], ["summary", "notes"], ["notes"], []])
def test_outputs_other_than_summary_are_refused(on, outputs):
    assert _parse_refused(step={"outputs": outputs}).path.startswith(
        "flows.solve.steps[0].outputs")


def test_a_step_with_two_kinds_names_orchestrate_in_its_refusal(on):
    assert "exactly one of role, parallel, delegate, signoff, check or orchestrate" in str(
        _parse_refused(step={"role": "boss"}))


def test_an_orchestrate_step_inside_a_parallel_group_is_refused(on):
    steps = [{"id": "group", "parallel": [{"orchestrate": _spec()}, "coder"]}]
    assert _parse_refused(steps=steps).path.startswith("flows.solve.steps[0].parallel")


def test_a_reviewer_step_after_it_is_allowed(on):
    steps = [{"id": "solve", "orchestrate": _spec()},
             {"id": "review", "role": "reviewer", "inputs": ["summary"], "outputs": ["review"]}]
    assert len(_resolve(steps=steps).config["flows"]["solve"]["steps"]) == 2


@pytest.mark.parametrize("other", ["check", "route"])
def test_a_flow_with_routes_or_a_check_step_cannot_have_an_orchestrate_step(on, other):
    solve = {"id": "solve", "orchestrate": _spec()}
    if other == "check":
        steps = [solve, {"id": "check", "check": {"run": "true"}}]
    else:
        steps = [{"id": "plan", "role": "boss", "outputs": ["plan"],
                  "on_result": {"flow.step_failed": "solve"}, "max_hops": 1}, solve,
                 {"id": "last", "role": "coder"}]
    assert "cannot have orchestrate steps yet" in str(_parse_refused(steps=steps))


def test_a_signoff_cannot_sign_off_on_an_orchestrate_step(on):
    steps = [{"id": "solve", "orchestrate": _spec()},
             {"id": "ok", "signoff": {"artifact": "summary"}}]
    assert "must be a plain role step" in str(_parse_refused(steps=steps))


@pytest.mark.parametrize("role,why", [
    ({"harness": "native", "model_id": "m/1"}, "runs on the native loop"),
    ({"harness": "claude", "permissions": "readonly"}, "is read-only"),
    ({"harness": "codex", "write_policy": "no-edits"}, "is read-only"),
])
@pytest.mark.parametrize("where", ["lead", "agent"])
def test_native_loop_and_read_only_roles_are_refused_at_load(on, role, why, where):
    roles = {**ROLES, "odd": role}
    spec = (_spec(lead="odd") if where == "lead"
            else _spec(agents={"x": {"role": "odd", "prompt": "p"}}))
    error = _refused(spec, roles=roles)
    part = "lead" if where == "lead" else "agent x"
    assert f"the {part} role odd {why}" in str(error)
    assert error.path.endswith("orchestrate.lead" if where == "lead" else "orchestrate.agents.x")


# --- the switch ----------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "false", '"yes"', "1"])
def test_with_the_switch_off_the_configuration_is_refused_naming_the_switch(value):
    if value is not None:
        _switch(value)
    error = _refused()
    assert error.code == orchestrate.CONFIG_DISABLED
    assert error.path == "flows.solve.steps[0].orchestrate"
    assert "flows: {orchestrate: true}" in str(error) and "settings.yaml" in str(error)


def test_with_the_switch_off_a_configuration_without_the_step_is_unchanged():
    doc = {"version": 1, "roles": ROLES,
           "flows": {"plain": {"steps": [{"role": "boss", "outputs": ["plan"]}]}}}
    assert gy.resolve(gy.parse(doc), None).config["flows"]["plain"]["steps"][0]["role"] == "boss"


def test_with_the_switch_on_the_configuration_loads(on):
    assert _step(_resolve())["id"] == "solve"


def test_a_switch_in_a_project_settings_file_is_ignored(tmp_path):
    workspace = tmp_path / "ws"
    for home in (".agent", ".garuda"):
        (workspace / home).mkdir(parents=True)
        (workspace / home / "settings.yaml").write_text("flows:\n  orchestrate: true\n")
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(_doc()))
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.load_effective(workspace)
    assert refused.value.code == orchestrate.CONFIG_DISABLED
    _switch()
    assert gy.load_effective(workspace).config["flows"]["solve"]["steps"][0]["orchestrate"]


def test_a_garuda_yaml_flows_key_is_flow_definitions_never_the_switch():
    with pytest.raises(gy.GarudaConfigError):
        gy.parse({"version": 1, "flows": {"orchestrate": True}})


def test_the_switch_is_a_known_flows_key_for_every_reader():
    from garuda.config.agent_home import FLOWS_SETTING_KEYS
    from garuda.flows import branching, protections
    from garuda.runtime import keep_awake

    assert "orchestrate" in FLOWS_SETTING_KEYS
    raw = {"orchestrate": True, "branching": True}
    assert branching.parse_flows_settings(raw)["branching"] is True
    assert protections.parse_settings(raw) is False
    keep_awake.parse_settings(raw)
    assert orchestrate.parse_settings(raw) is True
    assert orchestrate.parse_settings(None) is False
    with pytest.raises(ValueError, match="orchestrate must be true or false"):
        orchestrate.parse_settings({"orchestrate": "on"})
    with pytest.raises(ValueError, match="unknown key"):
        orchestrate.parse_settings({"orchestrat": True})


def test_doctor_reports_an_invalid_switch_value():
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    _switch('"yes"')
    problems = [d for d in _global_settings_diagnostics() if "orchestrate" in str(d)]
    assert problems and "orchestrate must be true or false" in str(problems[0])
    _switch()
    assert not [d for d in _global_settings_diagnostics() if "flows" in str(d)]


# --- roles known to flow list, config check and the dashboard view -------------------------


def test_flow_list_lists_the_lead_and_agent_roles(on):
    from garuda.flows import packaged

    agents = {"front": {"role": "coder", "prompt": "Front."}, "tester": "Tests."}
    resolved = _resolve(_spec(agents=agents))
    row = next(r for r in packaged.listing(resolved) if r["name"] == "solve")
    assert row["roles"] == ["boss", "coder", "tester"] and row["missing_roles"] == []


def test_config_check_advice_knows_the_steps_roles(on):
    resolved = _resolve()
    flow = resolved.config["flows"]["solve"]
    step = gy.effective_flow_steps(flow)[0]
    assert flow_advice.may_edit(step, ROLES) is True
    assert flow_advice._own_roles(step) == ["boss", "coder", "tester"]
    found = flow_advice.advise("solve", flow, roles=ROLES, external_roles={"coder"},
                               checks_configured=False, protections_on=False)
    codes = {item["code"] for item in found}
    assert {"advice.edit_unchecked", "advice.no_silence_limit"} <= codes
    silence = next(item for item in found if item["code"] == "advice.no_silence_limit")
    assert "external role coder" in silence["detail"]


def test_the_dashboard_view_shows_an_orchestrate_step_and_its_roles(on):
    from garuda.scenarios import compile as scompile
    from garuda.scenarios import pipeline

    resolved = _resolve(_spec(agents={"scout": {"role": "tester", "prompt": "p", "web": True},
                                      "coder": "c"}))
    flow = resolved.config["flows"]["solve"]
    view = pipeline.project_static("solve", flow, gy.USER, resolved)
    step = view["steps"][0]
    assert step["kind"] == "orchestrate"
    assert [m["role"] for m in step["members"]] == ["boss", "tester", "coder"]
    assert step["orchestrate"]["agents"] == {"scout": {"role": "tester", "web": True},
                                             "coder": {"role": "coder", "web": False}}
    assert step["long_run"] is None and view["missing_roles"] == []
    # 2 x (3 + 1) lead turns with their retries + 3 x 3 tasks.
    assert scompile._limits(flow)["max_role_invocations"] == 17
