"""A native orchestrate lead's accepted decision is final and ends its turn (#1261).

In process with scripted models, and in owned workers against a scripted local endpoint.
No model runs.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import os

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import orchestrate, orchestrate_native, prompting
from garuda.model.protocol import ModelResponse
from garuda.types import Role, ToolCall
from tests import test_orchestrate_owned_native as owned
from tests.test_flow_delegate import Script
from tests.test_flow_delegate_edit import _files
from tests.test_orchestrate_loop import (  # noqa: F401 - fixtures
    STEP,
    _receipt,
    _runner,
    repo,
    switched_on,
)
from tests.test_orchestrate_native import (  # noqa: F401 - fixtures
    API,
    NATIVE,
    _call,
    _done,
    _launcher,
    _native_config,
    _roles,
    _submit,
    _write,
    models,
)
from tests.test_orchestrate_owned_native import claude_cli, endpoint, linux  # noqa: F401

READ_ONLY = {**NATIVE, "permissions": "readonly"}
CODER = [_write("src/api/a.py", "a = 2\n"), _done("Set a to 2.")]
SUMMARY = [_call("submit_summary", summary="a is 2 now")]
#: What the small model did after its tasks were accepted, in the reported runs: it looked for
#: a file no agent had written yet, had a made-up check rejected, and gave up.
WANDERS = [("read_file", {"path": "src/api/new.py"}),
           ("task_complete", {"summary": "The tasks are handed out.",
                              "verification_commands": ["test -f src/api/new.py"]}),
           ("submit_summary", {"summary": "It failed: no file was written."}),
           ("task_complete", {"summary": "I submitted my decision."})]


def _several(*calls):
    return ModelResponse(content=None, tool_calls=[
        ToolCall(id=os.urandom(4).hex(), name=name, arguments=arguments)
        for name, arguments in calls])


def _never(asked):
    async def model_call():
        asked.append(1)
        return _done()
    return model_call


def _sessions(launcher, label):
    """The stored meta and transcript of the native session ``label``."""
    launch = launcher.of(label)
    store = launch.store or SessionStore()
    found = [store.load_meta(m["session_id"]) for m in store.list_sessions(limit=None)
             if (m.get("flow_step") or {}).get("step_id") == launch.step_id
             or m.get("workspace") == launch.workspace]
    meta, = found
    return meta, store.load_messages(meta["session_id"])


def _assert_the_work_was_done(repo, receipt):
    task, = receipt["rounds"][0]["tasks"]
    assert (task["id"], task["status"]) == ("r1-api", "done")
    assert receipt["rounds"][0]["lead"]["retried"] is False
    assert _files(repo)["src/api/a.py"] == "a = 2\n"


@pytest.mark.parametrize("lead", [NATIVE, READ_ONLY], ids=["editing", "read-only"])
async def test_a_lead_that_wanders_off_cannot_replace_its_accepted_tasks(repo, models, lead):
    found = models(lead_1=[_submit(API), *[_call(name, **args) for name, args in WANDERS]],
                   r1_api=list(CODER), lead_2=list(SUMMARY))
    result = await _runner(repo, _launcher(), _native_config(roles=_roles(lead=lead))).run()
    assert result.completed, result.stopped
    receipt = _receipt(result)
    _assert_the_work_was_done(repo, receipt)
    assert receipt["sessions"] == 3 and len(found.of("lead-1")) == 1
    assert orchestrate.summary_lines(SessionStore(), result.flow_session, receipt)[-1] == \
        "  a is 2 now"


@linux
async def test_the_same_in_a_checked_run(repo, endpoint):
    model = endpoint({"lead-1": [owned._submit(API), *WANDERS],
                      "r1-api": [owned._write("src/api/a.py", "a = 2\n"), owned.DONE],
                      "lead-2": [owned._finish("a is 2 now"), WANDERS[1], WANDERS[2]]})
    flow = await owned._run(repo)
    assert flow.completed, flow.stopped
    receipt, = owned._builds(flow.flow_session)
    _assert_the_work_was_done(repo, receipt)
    assert owned._verified(flow.flow_session) == "passed"
    # One model call per lead session: the accepted decision was its last.
    assert [s["label"] for s in model.seen].count("lead-1") == 1
    assert [s["label"] for s in model.seen].count("lead-2") == 1
    for entry in receipt["closures"]:
        assert SessionStore().load_meta(entry["session_id"])["state"]["outcome"] == "completed"


async def test_the_session_ends_completed_at_the_decision_with_a_whole_transcript(repo, models):
    asked = []
    models(lead_1=[_submit(API), _never(asked)], r1_api=list(CODER),
           lead_2=[*SUMMARY, _never(asked)])
    launcher = _launcher()
    result = await _runner(repo, launcher, _native_config()).run()
    assert result.completed, result.stopped
    assert asked == []
    for label in ("lead-1", "lead-2"):
        meta, messages = _sessions(launcher, label)
        assert meta["state"]["outcome"] == "completed" and meta["turns"] == 1
        assert messages[-1].role == Role.TOOL and messages[-1].content.startswith("Accepted.")
        assert messages[-1].tool_call_id == messages[-2].tool_calls[0].id
        assert "task_complete" not in messages[-1].content


async def test_the_first_accepted_decision_of_one_reply_wins(repo, models):
    asked = []
    tasks = {"tasks": [API]}
    wrong = {"tasks": [{**API, "agent": "nobody"}]}
    models(lead_1=[_several(("submit_tasks", wrong), ("submit_tasks", tasks),
                            ("submit_summary", {"summary": "nothing to do"}),
                            ("write_file", {"path": "late.txt", "content": "x"}),
                            ("task_complete", {"summary": "I submitted my decision."})),
                   _never(asked)],
           r1_api=list(CODER), lead_2=list(SUMMARY))
    launcher = _launcher()
    result = await _runner(repo, launcher, _native_config()).run()
    assert result.completed, result.stopped
    _assert_the_work_was_done(repo, _receipt(result))
    assert asked == []
    _meta, messages = _sessions(launcher, "lead-1")
    calls = next(m for m in messages if m.tool_calls).tool_calls
    told = [m for m in messages if m.role == Role.TOOL]
    assert [m.tool_call_id for m in told] == [c.id for c in calls]
    assert told[0].content.startswith("Not accepted: task 1 names the agent")
    assert told[1].content.startswith("Accepted.")
    assert {m.content for m in told[2:]} == {
        "Not executed: the run ended when submit_tasks was accepted."}


async def test_a_decision_on_the_sessions_last_turn_is_used(repo, models, monkeypatch):
    from garuda.agents import setup

    real = setup.prepare_agent_run

    async def two_turns(*args, **kwargs):
        prepared = await real(*args, **kwargs)
        if kwargs.get("extra_tools"):
            prepared.config.max_turns = 2
        return prepared

    monkeypatch.setattr(setup, "prepare_agent_run", two_turns)
    asked = []
    models(lead_1=[_call("ls", path="."), _submit(API), _never(asked)], r1_api=list(CODER),
           lead_2=list(SUMMARY))
    launcher = _launcher()
    result = await _runner(repo, launcher, _native_config()).run()
    assert result.completed, result.stopped
    _assert_the_work_was_done(repo, _receipt(result))
    meta, _messages = _sessions(launcher, "lead-1")
    assert asked == [] and meta["state"]["outcome"] == "completed" and meta["turns"] == 2


async def test_a_resume_reuses_the_accepted_decision(repo, models):
    from tests import test_orchestrate_review as rev

    found = models(lead_1=[_submit(API), *[_call(name, **args) for name, args in WANDERS]],
                   lead_2=list(SUMMARY))
    config = _native_config(roles=_roles(coder={"harness": "claude", "permissions": "smart"}))
    first = await _runner(repo, _launcher(Script({f"{STEP}:r1-api": rev._limited})), config).run()
    assert first.stopped.code == "flow.quota_wait"
    from tests.test_orchestrate_loop import _work

    script = Script({f"{STEP}:r1-api": _work(("src/api/a.py", "a = 2\n"))})
    second = await _runner(repo, _launcher(script), config,
                           flow_session=first.flow_session).run(resume=True)
    assert second.completed, second.stopped
    assert len(found.of("lead-1")) == 1 and _files(repo)["src/api/a.py"] == "a = 2\n"


def test_a_later_submission_never_replaces_an_accepted_one():
    box = orchestrate_native.LeadReply(lambda reply: None if "ok" in reply else "it is bad",
                                       agents=["coder"], max_tasks=1, max_inputs=1, forced=False)
    assert box.submit("bad") == "it is bad" and box.state == "refused"
    assert box.submit("ok 1") is None
    assert "final" in box.submit("ok 2") and "final" in box.submit("bad")
    assert (box.state, box.accepted, box.refused) == ("accepted", "ok 1", "bad")


@pytest.mark.parametrize("last", [False, True])
def test_the_lead_is_no_longer_told_to_call_task_complete(last):
    text = prompting.native_orchestrator_instructions(last=last, max_tasks=2, max_inputs=2)
    assert "task_complete" not in text and "your turn is over" in text
    box = orchestrate_native.LeadReply(lambda _r: None, agents=["coder"], max_tasks=1,
                                       max_inputs=1, forced=last)
    assert all("ends your turn" in tool.description for tool in box.tools)
