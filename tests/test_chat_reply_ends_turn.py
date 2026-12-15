"""In an interactive chat a plain reply ends the turn; unattended runs keep the nudge.

The native loop answers a tool-free response with ``CONTINUE_NUDGE`` whenever the
completion gate is on, which it is in every mode. In a dashboard chat that turned
"Hello! How can I help you today?" into a run: the nudge told the model to keep
working, so it started calling tools nobody asked for. ``AgentConfig.reply_ends_turn``
is set by the chat paths only (the dashboard's Chat and ``garuda chat``), and with it a
reply with text is the turn's answer.
"""

import asyncio
import io
import os
import sys
from types import SimpleNamespace

import pytest

from garuda.core.events import EventStore
from garuda.core.loop import DefaultAgent
from garuda.core.permissions import PermissionEngine
from garuda.core.sessions import SessionStore
from garuda.core.steering import CONTINUE_NUDGE, NO_TOOL_NOTE_AFTER
from garuda.interfaces.web.live import ChatSpec, LiveRuns
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.types import AgentConfig, Role, ToolCall
from garuda.workspace.local import LocalEnvironment

HELLO = "Hello! How can I help you today?"


class CountingModel(ScriptModel):
    """A scripted model that counts its calls and keeps what each was sent."""

    def __init__(self, responses):
        super().__init__(responses)
        self.calls = 0
        self.sent: list[list] = []

    async def complete(self, messages, tools=None, temperature=None, max_tokens=None):
        self.calls += 1
        self.sent.append(list(messages))
        return await super().complete(messages, tools, temperature, max_tokens)

    async def stream(self, messages, tools=None, temperature=None, max_tokens=None):
        # The dashboard streams (it passes a delta consumer); count that path too.
        self.calls += 1
        self.sent.append(list(messages))
        async for delta in super().stream(messages, tools, temperature, max_tokens):
            yield delta


def _reply(text: str) -> ModelResponse:
    return ModelResponse(content=text, tool_calls=[])


def _call(name: str, cid: str, **arguments) -> ModelResponse:
    return ModelResponse(content=None, tool_calls=[ToolCall(id=cid, name=name, arguments=arguments)])


def _nudges(messages) -> list[str]:
    return [m.content for m in messages
            if m.role == Role.USER and isinstance(m.content, str)
            and (m.content == CONTINUE_NUDGE or m.content.startswith("[no tool call]"))]


async def _run(tmp_path, responses, **config):
    model = CountingModel(responses)
    events = EventStore()
    config.setdefault("max_turns", 8)
    config.setdefault("force_final_submission", False)
    result = await DefaultAgent().run(
        task="hi", model=model, env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=AgentConfig(**config), events=events,
    )
    return result, model, events


def _session_end(events: EventStore) -> dict:
    return next(e["payload"] for e in events.get_all() if e["type"] == "session_end")


# --- the loop --------------------------------------------------------------------

async def test_in_a_chat_a_plain_reply_ends_the_turn_after_one_call(tmp_path):
    # What the model would do if nudged: run a tool it was never asked to run.
    responses = [_reply(HELLO), _call("bash", "stray", command="echo ran > stray.txt")]
    result, model, events = await _run(tmp_path, responses, reply_ends_turn=True)

    assert model.calls == 1
    assert result.success is True
    assert result.final_message == HELLO
    assert result.turns == 1
    assert _nudges(result.messages) == []
    assert not (tmp_path / "stray.txt").exists()
    assert _session_end(events)["success"] is True
    assert not any(e["type"] == "tool_call" for e in events.get_all())


async def test_a_task_run_still_nudges_a_plain_reply(tmp_path):
    # Unattended runs are unchanged: the same reply is answered with the nudge and the
    # model goes on (here, to call task_complete).
    responses = [_reply(HELLO), _call("task_complete", "done", summary="Said hello to the user.")]
    result, model, _events = await _run(tmp_path, responses)

    assert model.calls == 2
    assert _nudges(result.messages) == [CONTINUE_NUDGE]
    # The nudge is what the second call was sent.
    last = model.sent[1][-1]
    assert last.role == Role.USER and last.content == CONTINUE_NUDGE


async def test_a_task_run_still_winds_down_on_repeated_plain_replies(tmp_path):
    responses = [_reply(f"thinking aloud {i}") for i in range(10)]
    result, model, events = await _run(tmp_path, responses, no_tool_stop_after=5)

    assert not result.success
    assert _session_end(events)["reason"] == "no_tool_calls"
    notes = _nudges(result.messages)
    assert notes[:NO_TOOL_NOTE_AFTER - 1] == [CONTINUE_NUDGE] * (NO_TOOL_NOTE_AFTER - 1)
    assert model.calls > 1


async def test_in_a_chat_tools_then_a_reply_still_works(tmp_path):
    responses = [
        _call("bash", "w", command="echo hi > note.txt"),
        _reply("I wrote note.txt for you."),
        _call("bash", "stray", command="echo ran > stray.txt"),
    ]
    result, model, events = await _run(tmp_path, responses, reply_ends_turn=True)

    assert model.calls == 2
    assert result.success is True
    assert result.final_message == "I wrote note.txt for you."
    assert (tmp_path / "note.txt").read_text().strip() == "hi"
    assert not (tmp_path / "stray.txt").exists()
    assert _nudges(result.messages) == []
    assert [e["payload"]["name"] for e in events.get_all() if e["type"] == "tool_call"] == ["bash"]


async def test_in_a_chat_task_complete_is_handled_as_before(tmp_path):
    responses = [
        _call("bash", "w", command="echo hi > note.txt"),
        ModelResponse(content="All done.", tool_calls=[ToolCall(
            id="done", name="task_complete",
            arguments={"summary": "Wrote note.txt with the greeting in it."})]),
    ]
    chat, chat_model, chat_events = await _run(tmp_path / "chat", responses, reply_ends_turn=True)
    task, task_model, task_events = await _run(tmp_path / "task", list(responses))

    assert chat_model.calls == task_model.calls == 2
    assert (chat.success, chat.final_message) == (task.success, task.final_message)
    assert _session_end(chat_events)["success"] is True
    assert _session_end(task_events)["success"] is True


async def test_in_a_chat_an_empty_response_is_no_reply_and_is_still_nudged(tmp_path):
    responses = [ModelResponse(content="\n\n", tool_calls=[]), _reply(HELLO)]
    result, model, _events = await _run(tmp_path, responses, reply_ends_turn=True)

    assert model.calls == 2
    assert _nudges(result.messages) == [CONTINUE_NUDGE]
    assert result.success is True and result.final_message == HELLO


# --- the dashboard chat ----------------------------------------------------------

@pytest.fixture
async def dashboard_chat(tmp_path, monkeypatch):
    """A dashboard chat whose session is a real one (real loop, tools, context and
    verifier) with a scripted model; only the model and the environment are supplied."""
    from garuda.interfaces.session import AgentSession

    workspace = tmp_path / "project"
    workspace.mkdir()
    store = SessionStore(root=tmp_path / "sessions")
    live = LiveRuns(loop=asyncio.get_running_loop(), store=store, workspaces=(workspace,))
    state = SimpleNamespace(model=None, session=None)

    async def fake_create(**kwargs):
        state.session = AgentSession(
            profile=SimpleNamespace(name="build"),
            # The defaults a chat runs with: the completion gate on.
            config=AgentConfig(max_turns=6, force_final_submission=False,
                               enable_three_step_summary=False),
            model=state.model, permissions=PermissionEngine(mode="yolo"),
            tools=default_tools(), agent=DefaultAgent(),
        )
        return state.session

    async def local_env(*args, **kwargs):
        return LocalEnvironment(workspace_root=workspace), None

    monkeypatch.setattr("garuda.interfaces.session.AgentSession.create", fake_create)
    monkeypatch.setattr("garuda.interfaces.runner.resolve_environment", local_env)
    state.live, state.store, state.workspace = live, store, workspace
    yield state
    await live.aclose()


async def _turn(state, chat_id: str, text: str):
    submitted = await state.live.chat_turn(chat_id, text)
    job = state.live.jobs.get(submitted["job_id"])
    await job._task
    await asyncio.sleep(0)   # the done-callback that clears `busy`
    return submitted, job


async def test_a_dashboard_chat_turn_ends_on_a_plain_reply(dashboard_chat):
    state = dashboard_chat
    state.model = CountingModel([
        _reply(HELLO),
        # Second user message: a tool, then an answer.
        _call("bash", "w", command="echo hi > note.txt"),
        _reply("Wrote note.txt."),
        _call("bash", "stray", command="echo ran > stray.txt"),
    ])
    chat = await state.live.start_chat(ChatSpec())
    assert state.session.config.reply_ends_turn is True

    submitted, job = await _turn(state, chat["chat_id"], "hi")
    assert submitted["turn_index"] == 1
    assert state.model.calls == 1
    assert job.result.success is True and job.result.final_message == HELLO
    info = state.live.chats[chat["chat_id"]].as_dict()
    assert (info["turns"], info["busy"]) == (1, False)
    assert _nudges(state.session.context.get_messages()) == []

    submitted, job = await _turn(state, chat["chat_id"], "write a note")
    assert submitted["turn_index"] == 2
    assert state.model.calls == 3
    assert job.result.success is True and job.result.final_message == "Wrote note.txt."
    assert (state.workspace / "note.txt").exists()
    assert not (state.workspace / "stray.txt").exists()
    # The whole conversation, both turns, carries no nudge.
    assert _nudges(state.session.context.get_messages()) == []

    await state.live.close_chat(chat["chat_id"])
    meta = state.store.load_meta(state.session.events.session_id)
    assert meta["status"] == "finished"


# --- garuda chat (CLI) -----------------------------------------------------------

async def test_the_cli_chat_ends_a_turn_on_a_plain_reply(tmp_path, monkeypatch):
    from garuda.interfaces import cli, main
    from garuda.runtime import recovery

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("TERM", "dumb")
    identify = recovery._process_identity
    monkeypatch.setattr(recovery, "_process_identity",
                        lambda pid: "chat-reply-test" if pid == os.getpid() else identify(pid))
    # The completion gate stays on (the default), which is what made the nudge fire.
    definition = tmp_path / "chat.yaml"
    definition.write_text("version: 1\nextends: garuda/build\n"
                          "limits: {max_turns: 4}\ncontext: {three_step_summary: false}\n")
    terminal = io.StringIO()
    monkeypatch.setattr(sys, "stdout", terminal)
    args = main.build_parser().parse_args([
        "chat", "--workspace", str(workspace), "--permission-mode", "yolo",
        "--agent-file", str(definition), "--no-collection", "--no-stream",
    ])
    model = CountingModel([_reply(HELLO), _call("bash", "stray", command="echo ran > stray.txt")])
    args.model = model
    prompts = iter(["hi", ""])
    monkeypatch.setattr("builtins.input", lambda: next(prompts))

    status = await cli.chat_loop(args)

    assert status == 0
    assert model.calls == 1
    assert HELLO in terminal.getvalue()
    assert not (workspace / "stray.txt").exists()
    assert all(m.content != CONTINUE_NUDGE for sent in model.sent for m in sent)
