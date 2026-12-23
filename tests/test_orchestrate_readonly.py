"""Read-only roles in an ``orchestrate`` step (#1239): as the lead and for ``paths: []`` tasks.

ACP sessions are the scripted launcher of ``tests/test_flow_delegate.py`` or the fake ACP
agent answering as Claude; native ones run through the real launcher with a scripted model.
No model, Docker image or harness runs.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import os
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, delegate, delegate_edit, orchestrate, prompting
from garuda.flows.engine import FlowStopped
from garuda.flows.launch import launch_step
from garuda.runtime.roles import acp_permission
from garuda.workspace import confined_acp
from garuda.workspace.no_edits import manifest
from tests.test_delegate_approvals import claude_fake  # noqa: F401 - fixture
from tests.test_flow_delegate import Script
from tests.test_flow_delegate_edit import _files
from tests.test_orchestrate_loop import (  # noqa: F401 - fixtures
    STEP,
    _config,
    _no_copies_left,
    _receipt,
    _runner,
    _summary,
    _task,
    _tasks,
    _work,
    repo,
    switched_on,
)
from tests.test_orchestrate_native import (  # noqa: F401 - fixture
    _call,
    _done,
    _launcher,
    _mcp,
    _submit,
    _write,
    models,
)

COPY = {"readonly_without_docker": "copy"}
IMAGE = {"confinement": {"image": "my-acp:latest"}}
SPELLINGS = [{"permissions": "readonly"}, {"permissions": "smart", "write_policy": "no-edits"}]
SCOUT = {"harness": "claude", "permissions": "readonly"}
CODER = {"harness": "codex", "permissions": "auto"}
LEAD = {"harness": "claude", "permissions": "smart"}
NATIVE = {"harness": "native", "model_id": "fixture/small"}
AGENTS = {"scout": "Reads the code.", "coder": "Writes code."}
LOOK = _task("look", "scout", [])
API = _task("api", "coder", ["src/api"])
EDIT = _work(("src/api/a.py", "a = 2\n"))


def _setup(*, lead=LEAD, scout=SCOUT, claude=COPY, agents=AGENTS, **more):
    return _config(roles={"boss": lead, "scout": scout, "coder": CODER}, agents=agents,
                   harnesses={"claude": claude, **more})


def _tier(script, label):
    return script.launch(f"{STEP}:{label}").separated


# --- it runs --------------------------------------------------------------------------------


@pytest.mark.parametrize("spelling", SPELLINGS)
async def test_a_read_only_lead_and_agent_work_beside_an_editing_agent(repo, spelling):
    role = {"harness": "claude", **spelling}
    script = Script({f"{STEP}:lead-1": _tasks(LOOK, API), f"{STEP}:r1-api": EDIT,
                     f"{STEP}:lead-2": _summary("done")})
    result = await _runner(repo, script, _setup(lead=role, scout=role)).run()
    assert result.completed, result.stopped
    assert _files(repo)["src/api/a.py"] == "a = 2\n"
    assert [_tier(script, label) for label in ("lead-1", "r1-look", "r1-api", "lead-2")] == [
        True, True, False, True]
    for launch in script.launches:
        assert Path(launch.workspace) != repo and launch.no_edits is False
        assert (acp_permission(launch.role_plan) == "readonly") is launch.separated
    receipt = _receipt(result)
    assert {m["role"]: m.get("readonly_tier") for m in receipt["members"]} == {
        "lead-1": "separated", "r1-look": "separated", "r1-api": None, "lead-2": "separated"}
    assert [t["status"] for t in receipt["rounds"][0]["tasks"]] == ["done", "done"]
    _no_copies_left(result)


async def test_with_an_image_no_session_is_separated(repo):
    script = Script({f"{STEP}:lead-1": _tasks(LOOK), f"{STEP}:lead-2": _summary()})
    config = _setup(lead={**SCOUT, "harness": "opencode"}, claude={**COPY, **IMAGE},
                    opencode=IMAGE)
    result = await _runner(repo, script, config).run()
    assert result.completed, result.stopped
    assert not any(launch.separated for launch in script.launches)
    assert all("readonly_tier" not in m for m in _receipt(result)["members"])


async def test_a_separated_agent_runs_for_real_with_its_requests_denied(repo, claude_fake):
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text() + "flows:\n  orchestrate: true\n")
    claude_fake.write_text("--approval-kind edit")
    lead = Script({f"{STEP}:lead-1": _tasks(LOOK), f"{STEP}:lead-2": _summary("looked")})

    async def launcher(launch):
        real = launch.step_id == f"{STEP}:r1-look"
        return await (launch_step if real else lead)(launch)

    before = manifest(repo)
    result = await _runner(repo, launcher, _setup()).run()
    assert result.completed, result.stopped
    task, = _receipt(result)["rounds"][0]["tasks"]
    meta = SessionStore().load_meta(task["session_id"])
    assert meta["readonly_tier"]["kind"] == "separated" and "confinement" not in meta
    records = [v for k, v in meta.items() if k.startswith("approval:")]
    assert records and {r["outcome"] for r in records} == {"deny"}
    assert task["changed"] == [] and manifest(repo) == before


# --- refused before any session ---------------------------------------------------------------


@pytest.mark.parametrize("harness", ["claude", "codex", "opencode", "pi"])
@pytest.mark.parametrize("where", ["lead", "scout"])
async def test_a_read_only_role_nothing_enforces_is_refused_before_any_session(
        repo, harness, where):
    script = Script({})
    config = _setup(claude={}, **{where: {"harness": harness, "permissions": "readonly"}},
                    **({} if where == "scout" else {"scout": CODER}))
    result = await _runner(repo, script, config).run()
    assert result.stopped.code == "workspace.readonly_unenforced"
    message = str(result.stopped)
    part = "lead role boss" if where == "lead" else "agent scout role scout"
    assert f"the {part} is read-only" in message
    assert f"harnesses.{harness}.confinement.image" in message
    assert "readonly_without_docker: copy" in message
    assert ("is not one" in message) is (harness in ("opencode", "pi"))
    assert script.launches == [] and result.receipts == []


async def test_the_opt_in_does_not_help_a_harness_without_a_read_only_mode(repo):
    script = Script({})
    config = _setup(scout={"harness": "opencode", "permissions": "readonly"}, opencode=COPY)
    result = await _runner(repo, script, config).run()
    assert result.stopped.code == "workspace.readonly_unenforced"
    assert "opencode is not one" in str(result.stopped) and script.launches == []


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_web_on_a_read_only_agent_is_refused_at_load_and_before_the_flow(repo, spelling):
    scout = {"harness": "claude", **spelling}
    agents = {**AGENTS, "scout": {"role": "scout", "prompt": "p", "web": True}}
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.resolve(gy.parse(_setup(scout=scout, agents=agents)), None)
    assert "the agent scout role scout is read-only" in str(refused.value)
    assert "web: true has no effect" in str(refused.value)
    assert refused.value.path.endswith("orchestrate.agents.scout")
    runner = _runner(repo, Script({}), _setup(scout=scout))
    runner.steps[0]["orchestrate"]["agents"]["scout"]["web"] = True
    with pytest.raises(FlowStopped) as stopped:
        orchestrate.session_plans(runner, runner.steps[0])
    assert stopped.value.code == orchestrate.ROLE_STOP and "web: true" in str(stopped.value)


# --- a confinement that fails at launch settles -------------------------------------------------


@pytest.mark.parametrize("label", ["lead-1", "r1-look"])
async def test_a_confinement_that_fails_at_launch_is_a_settled_refusal(repo, label):
    async def refuse(launch):
        raise confined_acp.ConfinementRefused("Docker is not available")

    script = Script({f"{STEP}:lead-1": _tasks(LOOK, API), f"{STEP}:r1-api": EDIT,
                     f"{STEP}:lead-2": _summary(), f"{STEP}:{label}": refuse})
    result = await _runner(repo, script, _setup(lead=SCOUT, claude=IMAGE)).run()
    if label == "lead-1":
        assert result.stopped.code == "workspace.readonly_unenforced"
        assert _receipt(result)["status"] == "stopped" and len(script.launches) == 1
    else:
        assert result.completed, result.stopped
        look, api = _receipt(result)["rounds"][0]["tasks"]
        assert look["status"] == "failed" and "Docker is not available" in look["reason"]
        assert api["status"] == "done"
    _no_copies_left(result)


# --- the tasks check and the prompts --------------------------------------------------------------


async def test_a_read_only_agent_given_paths_gets_the_lead_one_retry(repo):
    bad = _tasks(_task("look", "scout", ["src"]))
    script = Script({f"{STEP}:lead-1": bad, f"{STEP}:lead-1-retry": _tasks(LOOK),
                     f"{STEP}:lead-2": _summary()})
    result = await _runner(repo, script, _setup()).run()
    assert result.completed, result.stopped
    note = script.launch(f"{STEP}:lead-1-retry").prompt.splitlines()[-1]
    assert note.startswith("[garuda] Your last reply could not be used: task 1 gives paths to "
                           'the agent "scout", which is read-only')
    assert script.ids().count(f"{STEP}:r1-look") == 1
    script = Script({f"{STEP}:lead-1": bad, f"{STEP}:lead-1-retry": bad})
    result = await _runner(repo, script, _setup()).run()
    assert result.stopped.code == delegate.TASKS_STOP
    assert len(script.launches) == 2 and "read-only" in str(result.stopped)


async def test_the_lead_is_told_who_is_read_only_and_that_it_cannot_run_tests(repo):
    replies = {f"{STEP}:lead-1": _summary()}
    script = Script(dict(replies))
    await _runner(repo, script, _setup(lead=SCOUT)).run()
    prompt = script.launches[0].prompt
    assert "role scout on claude; web: no; read-only: its paths must be []. Its" in prompt
    assert "role coder on codex; web: no. Its instructions:" in prompt
    assert "you cannot change files or run tests" in prompt
    assert prompting.ORCHESTRATOR_RULES_READ_ONLY in prompt and "run checks" not in prompt
    # Any other lead keeps its prompt.
    script = Script(dict(replies))
    await _runner(repo, script, _setup()).run()
    assert prompting.ORCHESTRATOR_RULES in script.launches[0].prompt
    assert "run tests" not in script.launches[0].prompt


# --- writes are found afterwards --------------------------------------------------------------------


async def test_a_read_only_agent_that_changes_its_copy_fails_its_task_only(repo):
    script = Script({f"{STEP}:lead-1": _tasks(LOOK, API), f"{STEP}:r1-api": EDIT,
                     f"{STEP}:r1-look": _work(("README.md", "changed\n")),
                     f"{STEP}:lead-2": _summary()})
    result = await _runner(repo, script, _setup()).run()
    assert result.completed, result.stopped
    look, api = _receipt(result)["rounds"][0]["tasks"]
    assert look["status"] == "failed" and combine.OUT_OF_SCOPE in look["reason"]
    assert api["status"] == "done" and _files(repo)["README.md"] == "readme\n"


@pytest.mark.parametrize("who", ["lead-1", "r1-look", "lead-2"])
@pytest.mark.parametrize("target", ["README.md", "build/ignored.txt"])
async def test_the_workspace_is_checked_when_there_is_nothing_to_apply(repo, who, target):
    replies = {f"{STEP}:lead-1": _tasks(LOOK), f"{STEP}:lead-2": _summary(),
               f"{STEP}:r1-look": _work()}

    async def stray(launch):
        (repo / target).parent.mkdir(exist_ok=True)
        (repo / target).write_text("stray\n")
        reply = replies[f"{STEP}:{who}"]
        return await reply(launch) if callable(reply) else reply

    script = Script({**replies, f"{STEP}:{who}": stray})
    result = await _runner(repo, script, _setup(lead=SCOUT)).run()
    assert result.stopped.code == "flow.no_edits_changed"
    receipt = _receipt(result)
    assert receipt["no_edits"]["result"] != "unchanged" and receipt["outputs"] == []
    assert receipt["combine"]["status"] == "not_applied"


# --- native read-only roles -------------------------------------------------------------------------


def _native(spelling, **kw):
    return _setup(scout={**NATIVE, **spelling}, claude={}, **kw)


def _told(found, label):
    return [m.content for m in found.of(label)[0]["messages"] if m.role.value == "tool"]


@pytest.mark.parametrize("spelling", SPELLINGS)
async def test_a_native_read_only_lead_and_agent_run_with_their_writes_denied(
        repo, models, spelling):
    def tries():
        return [_write("README.md", "x\n"), _call("bash", command="echo x > README.md"),
                _call("bash", command="python3 -m pytest"), _call("bash", command="ls src")]

    found = models(lead_1=[*tries(), _submit(LOOK, API), _done()],
                   r1_look=[*tries(), _done("Read the code as asked.")],
                   lead_2=[_call("submit_summary", summary="read"), _done()])
    script = Script({f"{STEP}:r1-api": EDIT})
    launcher = _launcher(script)
    result = await _runner(repo, launcher, _native(spelling, lead={**NATIVE, **spelling})).run()
    assert result.completed, result.stopped
    for label in ("lead-1", "r1-look"):
        write, redirect, pytest_run, listing = _told(found, label)[:4]
        for denied in (write, redirect, pytest_run):
            assert "Permission denied" in denied
        assert "api" in listing and "Permission denied" not in listing
        assert launcher.of(label).no_edits is True and launcher.of(label).separated is False
    files = _files(repo)
    assert files["README.md"] == "readme\n" and files["src/api/a.py"] == "a = 2\n"
    assert [t["status"] for t in _receipt(result)["rounds"][0]["tasks"]] == ["done", "done"]


@pytest.mark.parametrize("native_lead", [False, True])
async def test_a_native_read_only_agent_given_paths_is_refused(repo, models, native_lead):
    bad = _task("look", "scout", ["src"])
    found = models(lead_1=[_submit(bad), _submit(LOOK), _done()],
                   lead_2=[_call("submit_summary", summary="read"), _done()])
    script = Script({f"{STEP}:lead-1": _tasks(bad), f"{STEP}:lead-1-retry": _tasks(LOOK),
                     f"{STEP}:lead-2": _summary()})
    config = _native(SPELLINGS[0], lead=NATIVE if native_lead else LEAD)
    result = await _runner(repo, _launcher(script), config).run()
    assert result.completed, result.stopped
    told = (_told(found, "lead-1")[0] if native_lead
            else script.launch(f"{STEP}:lead-1-retry").prompt)
    assert 'gives paths to the agent "scout", which is read-only' in told


def _definition(repo, permissions):
    (repo / ".agent/agents").mkdir(parents=True, exist_ok=True)
    (repo / ".agent/agents/own.yaml").write_text(
        "version: 1\ninstructions: {mode: append, text: Look.}\n"
        f"permissions: {permissions}\n")


async def test_an_allow_rule_does_not_lift_the_readonly_denials(repo, models):
    _definition(repo, "{rules: {tools: {write_file: allow, edit: allow, bash: allow, "
                      "bash_background: allow}}}")
    found = models(r1_look=[_write("README.md", "x\n"),
                            _call("bash", command="echo x > README.md"),
                            _call("bash_background", command="touch new.txt"),
                            _done("Tried to write.")])
    script = Script({f"{STEP}:lead-1": _tasks(LOOK), f"{STEP}:lead-2": _summary()})
    config = _native({"permissions": "readonly", "agent": "own"})
    result = await _runner(repo, _launcher(script), config).run()
    assert result.completed, result.stopped
    assert all("Permission denied" in text for text in _told(found, "r1-look")[:3])
    task, = _receipt(result)["rounds"][0]["tasks"]
    assert task["status"] == "done" and task["changed"] == []


async def test_a_definition_that_is_readonly_makes_the_role_read_only(repo):
    _definition(repo, "{mode: readonly}")
    script = Script({f"{STEP}:lead-1": _summary()})
    result = await _runner(repo, script, _native({"agent": "own"})).run()
    assert result.completed, result.stopped
    assert "read-only: its paths must be []" in script.launches[0].prompt


@pytest.mark.parametrize("where", ["copy", "workspace"])
async def test_a_write_by_an_mcp_tool_of_a_read_only_agent_is_found(repo, models, where):
    _mcp(repo)
    target = "saved.txt" if where == "copy" else str(repo / "saved.txt")
    models(r1_look=[_call("mcp__notes__save", name=target, text="kept"), _done("Saved the file as asked.")])
    script = Script({f"{STEP}:lead-1": _tasks(LOOK, API), f"{STEP}:r1-api": EDIT,
                     f"{STEP}:lead-2": _summary()})
    result = await _runner(repo, _launcher(script), _native(SPELLINGS[0])).run()
    if where == "copy":
        assert result.completed, result.stopped
        look, api = _receipt(result)["rounds"][0]["tasks"]
        assert look["status"] == "failed" and combine.OUT_OF_SCOPE in look["reason"]
        assert api["status"] == "done" and not (repo / "saved.txt").exists()
    else:
        assert result.stopped.code == "flow.no_edits_changed"
        assert _files(repo)["src/api/a.py"] == "a = 1\n"


# --- the other step kinds keep their rules ----------------------------------------------------------


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_delegate_steps_still_refuse_read_only_roles(repo, spelling):
    runner = _runner(repo, Script({}), _setup(scout={"harness": "claude", **spelling}))
    plan = runner._role_plan("scout", step=STEP)
    spec = runner.resolved.config["roles"]["scout"]
    assert "is read-only" in delegate_edit._unsupported(plan, spec)
    assert "is read-only" in delegate._unsupported(plan, spec)
