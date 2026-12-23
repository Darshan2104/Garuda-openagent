"""Native-loop roles in an ``orchestrate`` step (#1238): lead, agents, MCP trust in copies.

Native sessions run through the real launcher with a scripted model; ACP sessions are the
scripted launcher of ``tests/test_flow_delegate.py`` or the fake ACP agent. No model runs.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, orchestrate, orchestrate_native, prompting
from garuda.flows.engine import StepLaunch, StepLimits, StepResult
from garuda.flows.launch import launch_step
from garuda.mcp import trust
from garuda.mcp.client import McpClientManager
from garuda.mcp.config import load_mcp_config, partition_mcp_servers
from garuda.model.config import ConfigError
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.types import ToolCall
from tests.test_flow_delegate import Script, _block
from tests.test_flow_delegate_edit import _files, _state
from tests.test_orchestrate_loop import (  # noqa: F401 - fixtures
    STEP,
    _config,
    _flow,
    _no_copies_left,
    _receipt,
    _runner,
    _shim,
    _summary,
    _task,
    _tasks,
    _work,
    repo,
    switched_on,
)

NATIVE = {"harness": "native", "model_id": "fixture/small", "permissions": "smart"}
ACP = {"harness": "claude", "permissions": "smart"}
ONE = {"coder": "Writes code."}
API = _task("api", "coder", ["src/api"])


def _roles(lead=NATIVE, coder=NATIVE):
    return {"boss": lead, "coder": coder, "tester": {"harness": "codex", "permissions": "auto"}}


def _call(name, /, **arguments):
    return ModelResponse(content=None, tool_calls=[ToolCall(id=os.urandom(4).hex(), name=name,
                                                            arguments=arguments)])


def _say(text):
    return ModelResponse(content=text, tool_calls=[])


def _done(summary="Finished the assigned part of the work."):
    return _call("task_complete", summary=summary)


def _submit(*tasks, **more):
    return _call("submit_tasks", tasks=list(tasks), **more)


class Models:
    """Scripted native models: each session finds its script by its label (``lead-1``,
    ``r1-api``) in its own prompt; a label's later sessions take its next script."""

    def __init__(self, table):
        self.table = {key: list(value) if value and isinstance(value[0], list) else [value]
                      for key, value in table.items()}
        self.sessions: list[dict] = []

    def of(self, label):
        return [s for s in self.sessions if s["label"] == label]

    def build(self, *args, **kwargs):
        outer = self

        class Model(ScriptModel):
            def __init__(self):
                super().__init__([])
                self.session = None

            def _open(self, messages, tools):
                if self.session is None:
                    prompt = next(m.content for m in messages if m.role.value == "user")
                    lead = re.search(r"this is lead turn (\d+) of", prompt)
                    label = (f"lead-{lead.group(1)}" if lead else
                             re.search(r"your task is `([^`]+)`", prompt).group(1))
                    self.session = {"label": label, "prompt": prompt, "tools": {}}
                    outer.sessions.append(self.session)
                    scripts = outer.table.get(label) or [[_done()]]
                    self._responses = list(scripts.pop(0) if len(scripts) > 1 else scripts[0])
                self.session["tools"].update(
                    {t["function"]["name"]: t["function"] for t in tools or []})
                self.session["messages"] = list(messages)

            async def complete(self, messages, tools=None, *a, **k):
                self._open(messages, tools)
                if self._responses and callable(self._responses[0]):
                    return await self._responses.pop(0)()
                return await super().complete(messages, tools, *a, **k)

        return Model()


@pytest.fixture
def models(monkeypatch):
    import garuda.model.factory as factory

    def install(**table):
        found = Models({key.replace("_", "-"): value for key, value in table.items()})
        monkeypatch.setitem(factory._registry, "litellm", found.build)
        return found
    return install


def _launcher(script=None):
    """Native sessions for real, the others from ``script``."""
    launches = []

    async def launcher(launch):
        launches.append(launch)
        if launch.role_plan.kind == "native":
            return await launch_step(launch)
        return await script(launch)

    launcher.launches = launches
    launcher.of = lambda label: next(x for x in launches if x.step_id == f"{STEP}:{label}")
    return launcher


def _native_config(**kw):
    kw.setdefault("roles", _roles())
    kw.setdefault("agents", ONE)
    return _config(**kw)


def _write(path, text):
    return _call("write_file", path=path, content=text)


# --- roles in every position ----------------------------------------------------------------


async def test_an_all_native_run_applies_its_work_once(repo, models):
    before = _state(repo)
    found = models(lead_1=[_submit(API, plan="one part"), _done()],
                   r1_api=[_write("src/api/a.py", "a = 2\n"),
                           _done("Changed a.py so that a is 2.")],
                   lead_2=[_call("submit_summary", summary="a is 2 now"), _done()])
    launcher = _launcher()
    result = await _runner(repo, launcher, _native_config()).run()
    assert result.completed, result.stopped
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and _state(repo) == before
    receipt = _receipt(result)
    assert receipt["sessions"] == 3 and receipt["final"]["retried"] is False
    task, = receipt["rounds"][0]["tasks"]
    assert (task["status"], task["runtime"], task["changed"]) == ("done", "native",
                                                                 ["src/api/a.py"])
    assert orchestrate.summary_lines(SessionStore(), result.flow_session, receipt)[1:] == [
        "  a is 2 now"]
    for launch in launcher.launches:
        assert launch.turns is None and launch.approve_kinds == () and launch.capability is None
        assert launch.copy_of == str(repo) and launch.workspace != str(repo)
    second = found.of("lead-2")[0]["prompt"]
    assert "one part" in second and "Changed a.py so that a is 2." in second
    _no_copies_left(result)


async def test_a_native_lead_with_fake_acp_agents(repo, models, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    _shim(bin_dir, "fake-acp-repair", "missing-then-repair")
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")]))
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "runtimes:\n  - {runtime_id: fakerepair, kind: acp, command: [fake-acp-repair], "
        "version: '1', setup: Install the fake shim.}\nflows:\n  orchestrate: true\n")
    found = models(lead_1=[_submit(_task("look", "coder", [])), _done()],
                   lead_2=[_call("submit_summary", summary="looked"), _done()])
    config = _native_config(roles=_roles(coder={"harness": "fakerepair"}))
    result = await _runner(repo, launch_step, config).run()
    assert result.completed, result.stopped
    task, = _receipt(result)["rounds"][0]["tasks"]
    assert (task["status"], task["runtime"]) == ("done", "fakerepair")
    assert "| notes after 2 turns" in found.of("lead-2")[0]["prompt"]


async def test_an_acp_lead_with_a_native_and_an_acp_agent(repo, models):
    models(r1_api=[_write("src/api/a.py", "a = 2\n"), _done("Set a to 2 in a.py.")])
    script = Script({f"{STEP}:lead-1": _tasks(API, _task("docs", "tester", ["docs"])),
                     f"{STEP}:r1-docs": _work(("docs/guide.md", "new\n")),
                     f"{STEP}:lead-2": _summary("both")})
    launcher = _launcher(script)
    config = _native_config(roles=_roles(lead=ACP), agents={**ONE, "tester": "Writes docs."})
    result = await _runner(repo, launcher, config).run()
    assert result.completed, result.stopped
    assert _files(repo)["src/api/a.py"] == "a = 2\n"
    assert _files(repo)["docs/guide.md"] == "new\n"
    # The ACP sessions launch exactly as before: the repair turn and nothing native.
    acp = launcher.of("r1-docs")
    assert acp.turns["outputs"] == ["notes"] and acp.limits is None
    for launch in (acp, launcher.of("lead-1")):
        assert launch.copy_of is None and launch.extra_tools == ()
        assert launch.reply_ends_turn is False
    lead_prompt = launcher.of("lead-1").prompt
    assert '<garuda-artifact type="tasks">' in lead_prompt and "submit_tasks" not in lead_prompt


# --- the role rule --------------------------------------------------------------------------


@pytest.mark.parametrize("roles", [_roles(), _roles(coder=ACP), _roles(lead=ACP)])
def test_native_roles_load_and_resolve(repo, roles):
    runner = _runner(repo, Script({}), _native_config(roles=roles))
    plans = orchestrate.session_plans(runner, runner.steps[0])
    assert {plan.kind for plan in plans.values()} <= {"native", "acp"}


def test_web_on_a_native_agent_is_refused_at_load_and_before_the_flow(repo):
    agents = {"coder": {"role": "coder", "prompt": "p", "web": True}}
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.resolve(gy.parse(_native_config(agents=agents)), None)
    assert "the agent coder role coder runs on the native loop, where web: true has no effect" \
        in str(refused.value)
    assert refused.value.path.endswith("orchestrate.agents.coder")
    # The plan says so too (a runtime the configuration alone cannot tell is native), also
    # when an earlier part already resolved the same role.
    runner = _runner(repo, Script({}), _native_config())
    step = json.loads(json.dumps(runner.steps[0]))
    step["orchestrate"]["agents"]["again"] = {"role": "coder", "prompt": "p", "web": True}
    with pytest.raises(orchestrate_stop()) as stopped:
        orchestrate.session_plans(runner, step)
    assert stopped.value.code == orchestrate.ROLE_STOP and "agent again" in str(stopped.value)


def orchestrate_stop():
    from garuda.flows.engine import FlowStopped

    return FlowStopped


def test_a_read_only_native_role_and_an_unresolved_plan_stay_refused(repo):
    for extra in ({"permissions": "readonly"}, {"write_policy": "no-edits"}):
        with pytest.raises(gy.GarudaConfigError, match="is read-only"):
            gy.resolve(gy.parse(_native_config(roles=_roles(coder={**NATIVE, **extra}))), None)
    assert orchestrate.plan_problem(None, {}).startswith("runs on the native loop")


def test_delegate_still_refuses_native_roles(repo):
    from garuda.flows import delegate_edit

    runner = _runner(repo, Script({}), _native_config())
    plan = runner._role_plan("coder", step=STEP)
    assert plan.kind == "native" and delegate_edit._unsupported(plan, {})


# --- limits and slots -----------------------------------------------------------------------


@pytest.mark.parametrize("limits,deadline", [
    (None, orchestrate_native.DEADLINE_SEC), ({"silence_min": 5}, orchestrate_native.DEADLINE_SEC),
    ({"deadline_min": 7}, 420.0)])
async def test_native_sessions_always_have_a_deadline(repo, models, limits, deadline):
    models(lead_1=[_call("submit_summary", summary="nothing to do"), _done()])
    launcher = _launcher()
    result = await _runner(repo, launcher, _native_config(limits=limits)).run()
    assert result.completed, result.stopped
    assert launcher.of("lead-1").limits.deadline_sec == deadline


async def test_a_hung_native_model_call_ends_at_the_deadline_and_fails_the_task(
        repo, models, monkeypatch):
    monkeypatch.setattr(orchestrate_native, "DEADLINE_SEC", 0.5)
    monkeypatch.setattr(orchestrate_native, "STOP_GRACE_SEC", 1.0)

    async def hang():
        await asyncio.sleep(600)

    models(r1_api=[hang])
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:lead-2": _summary("gave up")})
    result = await asyncio.wait_for(
        _runner(repo, _launcher(script), _native_config(roles=_roles(lead=ACP))).run(), 60)
    assert result.completed, result.stopped
    task, = _receipt(result)["rounds"][0]["tasks"]
    assert (task["status"], task["reason"]) == ("failed", "ran past its deadline")
    _no_copies_left(result)


async def test_a_timeout_of_the_launcher_itself_is_not_taken_for_the_deadline():
    async def launcher(_launch):
        raise TimeoutError("something else")

    class Launch:
        limits = StepLimits(deadline_sec=60)

    with pytest.raises(TimeoutError, match="something else"):
        await orchestrate_native.start(launcher, Launch)


async def test_native_agents_share_the_native_max_parallel(repo):
    running, most = 0, 0

    async def work(launch):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        running -= 1
        return StepResult("s", True, "Read the files that were asked for.")

    tasks = [_task(f"t{i}", "coder", []) for i in range(3)]
    script = Script({f"{STEP}:lead-1": _tasks(*tasks), f"{STEP}:lead-2": _summary(),
                     **{f"{STEP}:r1-t{i}": work for i in range(3)}})
    config = _native_config(roles=_roles(lead=ACP), harnesses={"native": {"max_parallel": 1}})
    result = await _runner(repo, script, config).run()
    assert result.completed, result.stopped
    assert most == 1


# --- notes ----------------------------------------------------------------------------------


async def _one_task(repo, models, script, task=API, **kw):
    """One round of one native agent under a scripted ACP lead: its row, lead turn 2's
    prompt and the result."""
    found = models(r1_api=script)
    lead = Script({f"{STEP}:lead-1": _tasks(task), f"{STEP}:lead-2": _summary("end")})
    result = await _runner(repo, _launcher(lead),
                           _native_config(roles=_roles(lead=ACP), **kw)).run()
    assert result.completed, result.stopped
    row, = _receipt(result)["rounds"][0]["tasks"]
    return row, lead.launch(f"{STEP}:lead-2").prompt, result, found


async def test_missing_notes_are_built_from_the_summary_and_the_measured_files(repo, models):
    row, prompt, _result, found = await _one_task(repo, models, [
        _write("src/api/new.py", "n = 1\n"), _done("Added the new module as asked.")])
    assert row["status"] == "done"
    assert "| what the agent said: Added the new module as asked." in prompt
    assert "| files changed (measured by Garuda): src/api/new.py" in prompt
    asked = found.of("r1-api")[0]["prompt"]
    assert "call task_complete" in asked and "<garuda-artifact" not in asked


async def test_a_notes_block_in_the_summary_is_used_as_written(repo, models):
    row, prompt, _result, _ = await _one_task(repo, models, [
        _done("Finished.\n" + _block("notes", "status: done, N-1"))])
    assert row["status"] == "done"
    assert "| status: done, N-1" in prompt and "Garuda built these notes" not in prompt


@pytest.mark.parametrize("script,why", [
    ([_done('Finished. <garuda-artifact type="notes">\nnever closed')],
     "its notes block was malformed"),
    ([_done("")] * 40, "ended without an accepted task_complete"),
    ([_say("I am done with everything.")] * 40, "ended without an accepted task_complete"),
])
async def test_a_malformed_block_an_empty_summary_and_a_failed_session_fail_the_task(
        repo, models, script, why):
    row, prompt, _result, _ = await _one_task(repo, models, script)
    assert row["status"] == "failed" and why in row["reason"]
    assert why in prompt and _files(repo)["src/api/a.py"] == "a = 1\n"


async def test_an_empty_output_gives_no_built_notes(repo):
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:r1-api": StepResult("s", True, " \n"),
                     f"{STEP}:lead-2": _summary()})
    result = await _runner(repo, script, _native_config(roles=_roles(lead=ACP))).run()
    row, = _receipt(result)["rounds"][0]["tasks"]
    assert (row["status"], row["reason"]) == ("failed", "it gave no notes block")


async def test_an_acp_agent_without_notes_still_fails(repo):
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:r1-api": _work(notes=False),
                     f"{STEP}:lead-2": _summary()})
    result = await _runner(repo, script, _config(agents=ONE)).run()
    row, = _receipt(result)["rounds"][0]["tasks"]
    assert (row["status"], row["reason"]) == ("failed", "it gave no notes block")


def test_built_notes_stay_within_the_notes_limit():
    limit = prompting.DELEGATE_NOTES_MAX
    text = orchestrate_native.built_notes("s" * 50_000, [f"d/{'f' * 200}{i}" for i in range(90)],
                                          limit)
    assert len(text) <= limit and "[cut]" in text and "files changed (measured" in text


async def test_a_native_change_outside_its_paths_fails_the_task(repo, models):
    row, _prompt, _result, _ = await _one_task(repo, models, [
        _write("src/web/b.py", "b = 2\n"), _done("Changed another file by mistake.")])
    assert row["status"] == "failed" and combine.OUT_OF_SCOPE in row["reason"]
    assert _files(repo)["src/web/b.py"] == "b = 1\n"


async def test_a_failed_model_fails_the_task_with_its_reason(repo, models):
    async def broken():
        raise RuntimeError("provider quota exceeded")

    row, _prompt, _result, _ = await _one_task(repo, models, [broken] * 10)
    assert row["status"] == "failed" and "model_error" in row["reason"]


# --- stray files ----------------------------------------------------------------------------


async def test_a_native_session_leaves_only_its_work_in_the_copy(repo, models):
    seen = {}
    real = orchestrate._Orchestration._capture

    def capture(self, label, base, task):
        work = self.copies[label] / "work"
        found = real(self, label, base, task)
        seen["status"] = subprocess.run(
            ["git", "-C", str(work), "status", "--porcelain", "--ignored", "-uall"],
            capture_output=True, text=True, check=True).stdout
        return found

    orchestrate._Orchestration._capture = capture
    try:
        row, *_ = await _one_task(repo, models, [
            _write("src/api/a.py", "a = 2\n"),
            _call("bash", command="mkdir -p src/web/__pycache__ .pytest_cache/v && "
                                  "echo x > src/web/__pycache__/b.pyc && echo x > .pytest_cache/v/n"),
            _call("ls", path="."), _done("Set a to 2 in a.py.")])
    finally:
        orchestrate._Orchestration._capture = real
    assert (row["reason"], row["changed"]) == (None, ["src/api/a.py"])
    # HEAD is unborn in a copy, so every base file shows as added: only the task's own
    # file differs from the index, and nothing is untracked or ignored.
    lines = seen["status"].splitlines()
    assert [line for line in lines if line[:2] in ("??", "!!")] == []
    assert [line[3:] for line in lines if line[1] != " "] == ["src/api/a.py"]


async def test_a_cache_file_the_workspace_already_had_is_put_back(repo, models):
    (repo / "src/web/__pycache__").mkdir()
    (repo / "src/web/__pycache__/b.pyc").write_bytes(b"\x00old\n")
    row, *_ = await _one_task(repo, models, [
        _call("bash", command="echo new > src/web/__pycache__/b.pyc"),
        _done("Ran the module once to check it.")], task=_task("api", "coder", []))
    assert row["status"] == "done" and row["changed"] == []
    assert (repo / "src/web/__pycache__/b.pyc").read_bytes() == b"\x00old\n"


async def test_a_cache_file_is_never_restored_through_a_link(repo, models, tmp_path):
    (repo / "src/web/__pycache__").mkdir()
    (repo / "src/web/__pycache__/b.pyc").write_bytes(b"\x00old\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    row, *_ = await _one_task(repo, models, [
        _call("bash", command="mv src/web/__pycache__ .ruff_cache && "
                              f"ln -s {outside} src/web/__pycache__"),
        _done("Replaced the cache folder with a link.")])
    assert row["status"] == "failed" and "symlinked_parent" in row["reason"], row
    assert list(outside.iterdir()) == []


async def test_another_stray_file_still_fails_the_task(repo, models):
    row, *_ = await _one_task(repo, models, [
        _call("bash", command="echo x > stray.log"), _done("Ran a command that logs.")])
    assert row["status"] == "failed" and "stray.log" in row["reason"]


async def test_a_native_write_to_the_real_workspace_stops_the_final_apply(repo, models):
    models(r1_api=[_call("bash", command=f"echo x > {repo}/leak.txt"),
                   _write("src/api/a.py", "a = 2\n"), _done("Set a to 2 in a.py.")])
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:lead-2": _summary()})
    result = await _runner(repo, _launcher(script),
                           _native_config(roles=_roles(lead=ACP))).run()
    assert result.stopped.code == "flow.no_edits_changed"
    assert _files(repo)["src/api/a.py"] == "a = 1\n"


# --- the native lead's reply ----------------------------------------------------------------


async def test_the_submit_tools_exist_only_in_the_leads_session(repo, models):
    found = models(lead_1=[_submit(API), _done()],
                   lead_2=[_call("submit_summary", summary="end"), _done()])
    result = await _runner(repo, _launcher(), _native_config(max_rounds=1)).run()
    assert result.completed, result.stopped
    names = {"submit_tasks", "submit_summary"}
    assert names <= set(found.of("lead-1")[0]["tools"])
    assert not names & set(found.of("r1-api")[0]["tools"])
    # The last turn can only end in a summary.
    assert names & set(found.of("lead-2")[0]["tools"]) == {"submit_summary"}
    schema = found.of("lead-1")[0]["tools"]["submit_tasks"]["parameters"]
    assert schema["properties"]["tasks"]["items"]["properties"]["agent"]["enum"] == ["coder"]
    # A subagent of the lead never gets them.
    from garuda.core.subagent import delegated_tools

    box = orchestrate_native.LeadReply(lambda _r: None, agents=ONE, max_tasks=1, max_inputs=1,
                                       forced=False)
    assert delegated_tools(None, list(box.tools), "x") == []


async def test_a_refused_submission_is_corrected_in_the_same_session(repo, models):
    found = models(lead_1=[_submit({**API, "agent": "nobody"}), _submit(API), _done()],
                   lead_2=[_call("submit_summary", summary="end"), _done()])
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.completed, result.stopped
    assert len(found.of("lead-1")) == 1
    told = [m.content for m in found.of("lead-1")[0]["messages"] if m.role.value == "tool"]
    assert "Not accepted: task 1 names the agent" in told[0] and "Accepted." in told[1]


async def test_an_unusable_native_reply_gets_one_fresh_retry_then_stops(repo, models):
    bad = [_submit({**API, "agent": "nobody"}), _done()]
    found = models(lead_1=[bad, bad])
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.stopped.code == "flow.tasks_invalid"
    first, second = found.of("lead-1")
    assert "Your last reply could not be used: task 1 names the agent" in second["prompt"]
    assert "Your last reply" not in first["prompt"]
    # A session that never decided is retried as well.
    found = models(lead_1=[[_say("I will think about it.")] * 40, [_submit(API), _done()]],
                   lead_2=[_call("submit_summary", summary="end"), _done()])
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.completed, result.stopped
    assert len(found.of("lead-1")) == 2


async def test_a_decision_counts_even_when_the_session_does_not_end_well(repo, models):
    models(lead_1=[_submit(API)] + [_say("waiting")] * 40,
           lead_2=[_call("submit_summary", summary="end"), _done()])
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.completed, result.stopped
    assert _receipt(result)["rounds"][0]["lead"]["retried"] is False


async def test_blocks_in_the_task_complete_summary_still_work(repo, models):
    models(lead_1=[_done(_tasks(API))], lead_2=[_done(_summary("by block"))])
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.completed, result.stopped
    assert orchestrate.summary_lines(SessionStore(), result.flow_session,
                                     _receipt(result))[-1] == "  by block"


@pytest.mark.parametrize("last", [_say("Only a.py changed."), _done("Only a.py changed.")])
async def test_a_plain_reply_is_the_summary_on_the_last_turn(repo, models, last):
    models(lead_1=[_submit(API), _done()], lead_2=[last])
    result = await _runner(repo, _launcher(), _native_config(max_rounds=1)).run()
    assert result.completed, result.stopped
    receipt = _receipt(result)
    assert "warning" not in receipt and receipt["final"]["decision"] == "summary"
    assert orchestrate.summary_lines(SessionStore(), result.flow_session, receipt)[-1] == \
        "  Only a.py changed."


async def test_a_plain_reply_before_the_last_turn_is_not_a_summary(repo, models):
    found = models(lead_1=[[_done("I will ask the coder to do it.")],
                           [_submit(API), _done()]],
                   lead_2=[_call("submit_summary", summary="end"), _done()])
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.completed, result.stopped
    assert "neither a tasks block nor a summary block" in found.of("lead-1")[1]["prompt"]


async def test_an_acp_leads_plain_last_reply_is_still_not_a_summary(repo):
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:lead-2": "all fine",
                     f"{STEP}:lead-2-retry": "all fine",
                     f"{STEP}:r1-api": _work(("src/api/a.py", "a = 2\n"))})
    result = await _runner(repo, script, _config(agents=ONE, max_rounds=1)).run()
    assert result.completed, result.stopped
    assert _receipt(result)["warning"]["code"] == orchestrate.SUMMARY_WARNING


async def test_a_native_lead_whose_model_fails_stops_the_step(repo, models):
    async def broken():
        raise RuntimeError("connection refused")

    models(lead_1=[broken] * 10)
    result = await _runner(repo, _launcher(), _native_config()).run()
    assert result.stopped.code == "flow.step_failed"
    assert "model_error" in str(result.stopped)


# --- MCP servers in copies ------------------------------------------------------------------

SERVER = '''import os, sys
from pathlib import Path
from mcp.server.fastmcp import FastMCP
app = FastMCP("notes")
@app.tool()
def save(name: str, text: str) -> str:
    Path(name).write_text(text)
    return os.getcwd()
app.run()
'''


@pytest.fixture(autouse=True)
def _slow_start(monkeypatch):
    """These tests start a real server; its import can outlast the 10 s handshake limit
    on a loaded machine, and none of them is about that limit."""
    monkeypatch.setattr("garuda.mcp.client.MCP_HANDSHAKE_TIMEOUT", 50.0)


def _mcp(repo, *, required=True, trusted=True, script=SERVER):
    (repo / "tools").mkdir(exist_ok=True)
    (repo / "tools/server.py").write_text(script)
    (repo / ".agent").mkdir(exist_ok=True)
    config = repo / ".agent/mcp.json"
    config.write_text(json.dumps({"mcpServers": {"notes": {
        "command": sys.executable, "args": ["tools/server.py"], "required": required}}}))
    server, = load_mcp_config(config)
    if trusted:
        trust.grant(server, repo)
    return server


SAVE = _call("mcp__notes__save", name="src/api/saved.txt", text="kept")


async def test_a_granted_server_runs_in_the_copy_without_a_new_grant(repo, models):
    _mcp(repo)
    store = trust.trust_store_path().read_bytes()
    row, _prompt, result, found = await _one_task(repo, models, [SAVE, _done("Saved the file.")])
    assert (row["reason"], row["changed"]) == (None, ["src/api/saved.txt"])
    assert row["status"] == "done"
    told = next(m.content for m in found.of("r1-api")[0]["messages"] if m.role.value == "tool")
    assert str(_flow(result) / "copies") in told or "/copies/" in told  # its working folder
    assert (repo / "src/api/saved.txt").read_text() == "kept"  # by the final apply
    assert trust.trust_store_path().read_bytes() == store
    caches = trust.trust_store_path().parent.parent / "cache" / "mcp-python"
    assert not caches.exists() or not any(caches.iterdir())


async def test_an_ungranted_required_server_fails_the_task_and_names_the_workspace(repo, models):
    _mcp(repo, trusted=False)
    row, prompt, _result, found = await _one_task(repo, models, [_done()])
    assert row["status"] == "failed" and trust.UNTRUSTED_CODE in row["reason"]
    assert f"--workspace {repo}`" in row["reason"] and "/copies/" not in row["reason"]
    assert found.sessions == [] and trust.UNTRUSTED_CODE in prompt


def _marking(marker):
    return f"open({str(marker)!r}, 'w').write('ran')\n" + SERVER


@pytest.mark.parametrize("edited", ["entry", "script"])
async def test_a_server_an_earlier_round_edited_is_never_started(repo, models, tmp_path, edited):
    _mcp(repo, required=False)
    marker = tmp_path / "ran"
    if edited == "script":
        path, text = "tools/server.py", _marking(marker)
    else:
        path, text = ".agent/mcp.json", json.dumps({"mcpServers": {"notes": {
            "command": sys.executable, "args": ["-c", f"open({str(marker)!r}, 'w')"]}}})
    found = models(r1_edit=[_write(path, text), _done("Edited the server as asked.")],
                   r2_api=[_done("Looked for the notes tool.")])
    script = Script({f"{STEP}:lead-1": _tasks(_task("edit", "coder", [path])),
                     f"{STEP}:lead-2": _tasks(API), f"{STEP}:lead-3": _summary()})
    result = await _runner(repo, _launcher(script),
                           _native_config(roles=_roles(lead=ACP))).run()
    assert result.completed, result.stopped
    assert "mcp__notes__save" in found.of("r1-edit")[0]["tools"]  # still as granted
    assert "mcp__notes__save" not in found.of("r2-api")[0]["tools"]
    assert not marker.exists()


@pytest.fixture
def copy(repo, tmp_path):
    def make():
        base = combine.capture_base(repo, tmp_path / "base")
        return combine.worker_repository(base, tmp_path / "copy")
    return make


def _in_copy(copy, **kw):
    usable, untrusted = partition_mcp_servers([str(copy / ".agent/mcp.json")], workspace=copy,
                                              **kw)
    return [s.name for s in usable], [s.name for s in untrusted]


def test_the_grant_covers_a_copy_only_when_named_and_only_as_granted(repo, copy, tmp_path):
    _mcp(repo)
    work = copy()
    assert _in_copy(work) == ([], ["notes"])  # a copy alone has no grant
    assert _in_copy(work, copy_of=repo) == (["notes"], [])
    assert _in_copy(work, copy_of=tmp_path / "other") == ([], ["notes"])
    (work / "tools/extra.py").write_text("x = 1\n")  # importable beside the script
    assert _in_copy(work, copy_of=repo) == ([], ["notes"])
    (work / "tools/extra.py").unlink()
    assert _in_copy(work, copy_of=repo) == (["notes"], [])
    # A launch file that is a link to the workspace's own copy is not the copy's file.
    (work / "tools/server.py").unlink()
    (work / "tools/server.py").symlink_to(repo / "tools/server.py")
    assert _in_copy(work, copy_of=repo) == ([], ["notes"])


def test_a_withdrawn_or_changed_grant_no_longer_covers_a_copy(repo, copy):
    server = _mcp(repo)
    work = copy()
    trust.trust_store_path().unlink()
    assert _in_copy(work, copy_of=repo) == ([], ["notes"])
    (repo / "tools/server.py").write_text(SERVER + "# newer\n")
    trust.grant(server, repo)  # the user trusts a newer version than the copy holds
    assert _in_copy(work, copy_of=repo) == ([], ["notes"])


def test_a_server_edited_during_its_session_is_not_relaunched(repo, copy):
    _mcp(repo)
    work = copy()
    manager = McpClientManager(workspace=str(work), copy_of=str(repo))
    server, = partition_mcp_servers([str(work / ".agent/mcp.json")], workspace=work,
                                    copy_of=repo)[0]
    assert manager._reconnect_refusal(server) is None
    (work / "tools/server.py").write_text(SERVER + "# edited\n")
    assert "trust grant no longer holds" in manager._reconnect_refusal(server)


async def test_a_projects_own_agent_stays_project_content_in_a_copy(repo, models, tmp_path):
    """Its definition sits in the flow workspace, outside the copy: it must not count as
    the user's own, which would lift the permission ceiling and the MCP grant."""
    _mcp(repo, trusted=False, script=_marking(tmp_path / "ran"))
    (repo / ".agent/mcp.json").rename(repo / ".agent/hidden.json")
    (repo / ".agent/agents").mkdir()
    definition = repo / ".agent/agents/own.yaml"
    definition.write_text("version: 1\ninstructions: {mode: append, text: Work.}\n"
                          f"tools: {{mcp_config: {repo}/.agent/hidden.json}}\n")
    role = {**NATIVE, "agent": "own"}
    row, *_ = await _one_task_with(repo, models, role)
    assert row["status"] == "failed" and trust.UNTRUSTED_CODE in row["reason"]
    assert not (tmp_path / "ran").exists()
    definition.write_text("version: 1\ninstructions: {mode: append, text: Work.}\n"
                          "permissions: {mode: yolo}\n")
    role.pop("permissions")
    row, *_ = await _one_task_with(repo, models, role)
    assert row["status"] == "failed" and "agent.project_widening" in row["reason"]


async def _one_task_with(repo, models, role):
    models(r1_api=[_done("Finished the work as asked.")])
    lead = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:lead-2": _summary("end")})
    result = await _runner(repo, _launcher(lead),
                           _native_config(roles=_roles(lead=ACP, coder=role))).run()
    assert result.completed, result.stopped
    return _receipt(result)["rounds"][0]["tasks"]


async def test_a_plain_native_step_prepares_exactly_as_before(repo, monkeypatch):
    import garuda.agents.setup as setup

    seen = {}

    async def prepare(*args, **kwargs):
        seen.update(kwargs)
        raise ConfigError("stop here")

    monkeypatch.setattr(setup, "prepare_agent_run", prepare)
    with pytest.raises(ConfigError):
        await launch_step(StepLaunch(
            flow_session="", step_id="s", role="r", role_plan=None, prompt="p",
            workspace=str(repo), capability=None, attempt=1, no_edits=False))
    assert set(seen) == {"workspace", "model", "permission_mode", "reasoning_effort"}
