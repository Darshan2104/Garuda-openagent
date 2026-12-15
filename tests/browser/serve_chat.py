"""Serve a dashboard whose chat uses a ScriptModel that trips a `smart` ask.

`AgentSession.create` is patched to build the same session it always does but with a scripted
model, so every layer under test — the permission engine, the approval broker, the routes, the
heartbeat reaper — is the real one. The grace window is shortened so the abandoned-tab check
does not take 30 seconds.

`tools/web.py`'s fetcher is stubbed as well, so the grounding check exercises the route, the
panel and the saved file without any check in this suite reaching the network.
"""

import asyncio
import io
import os
import sys
from email.message import Message as Headers
from pathlib import Path

from garuda.interfaces.web import DashboardConfig, build_context, launch_url
from garuda.interfaces.web import http as http_module
from garuda.interfaces.web.approvals import ApprovalBroker
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.types import ToolCall

#: `smart` mode asks about this rather than allowing it, which is the whole point.
ASK_COMMAND = "rm -rf build/"
#: What a model says to "hi": no tool call, nothing left to do.
PLAIN_REPLY = "Hello! How can I help you today?"


class ArmedAskModel(ScriptModel):
    """Asks for the screened command once per *submitted turn*, then finishes.

    Three shapes were tried; the first two are recorded because both failed in ways that
    looked like product bugs.

    A fixed `ScriptModel` list runs dry — once exhausted it returns a bare "Done." forever,
    so the second chat turn produced no tool call and there was no approval to test.

    Alternating ask/report per *call* is worse: the loop makes more than two calls per
    submission, so every odd call asked again and one user message produced an unbounded
    chain of approvals.

    Deriving it from the message list fails too, and this is the interesting one: after a
    tool result the newest user-role message is not the user's — the harness re-pins its
    working-state card as a user message — so "the newest user message changed" fires again
    inside the same turn.

    So the turn boundary comes from the only place that actually knows it: `chat_turn` arms
    the model as it submits. One ask per submission, and a content-only response ends it.
    """

    def __init__(self):
        super().__init__([], model_name="script/chat-check")
        self._armed = False
        self._calls = 0
        self._delegating = False
        self._markup_step = 0
        self._plain = False
        self._failing = False

    def arm(self, task="") -> None:
        self._armed = True
        self._delegating = "delegate-child-preview" in task
        self._markup_step = 1 if "markup-check" in task else 0
        self._plain = "plain-reply" in task
        self._failing = "fail-check" in task

    async def complete(self, messages, tools=None, temperature=None, max_tokens=None):
        self._calls += 1
        if self._plain:
            # A greeting and nothing else: in a chat that is the turn's answer. Nudged on,
            # the next call would be the cleanup reply below, which the checks would see.
            self._plain = self._armed = False
            return ModelResponse(content=PLAIN_REPLY, tool_calls=[])
        if self._failing:
            # Every call of this turn fails, the loop's non-streaming fallback included.
            self._armed = False
            raise RuntimeError("scripted provider outage")
        if self._markup_step:
            return self._markup_reply()
        if self._delegating:
            if self._armed:
                self._armed = False
                return ModelResponse(content=None, tool_calls=[ToolCall(
                    "delegate", "invoke_subagent", {"profile": "harbor", "task": "child-preview-task",
                                                    "handoff": "none"})])
            return ModelResponse(content=None, tool_calls=[ToolCall(
                "done", "task_complete", {"summary": "Finished the delegated investigation."})])
        if self._armed:
            self._armed = False
            return ModelResponse(
                content="I'll remove the build directory.",
                tool_calls=[
                    ToolCall(id=f"c{self._calls}", name="bash",
                             arguments={"command": ASK_COMMAND})
                ],
            )
        return ModelResponse(content="Done with the build directory.", tool_calls=[
            ToolCall(id=f"done{self._calls}", name="task_complete", arguments={
                "summary": "Finished the requested build directory cleanup operation.",
            }),
        ])

    def _markup_reply(self) -> ModelResponse:
        """A local model's shape (seen live with Qwen on mlx_lm.server): thinking, then
        whitespace as the text of every reply that only calls tools, then an answer that
        names code in backticks (and markup that must stay literal)."""
        self._armed = False
        step, self._markup_step = self._markup_step, self._markup_step + 1
        read = ToolCall(f"m{self._calls}", "read_file", {"path": "grounding/spec.txt"})
        if step == 1:
            return ModelResponse(content="\n\n", reasoning_content="I should read the spec first.",
                                 tool_calls=[read])
        if step == 2:
            return ModelResponse(content="\n\n", tool_calls=[read])
        self._markup_step = 0
        return ModelResponse(
            content="\n\n`calc.py` defines `add`; <b>not bold</b>.\n",
            reasoning_content="Now I can answer.\n\n",
            tool_calls=[ToolCall(f"mdone{self._calls}", "task_complete", {
                "summary": "Explained that calc.py defines the add function for the user.",
            })])

    async def stream(self, messages, tools=None, temperature=None, max_tokens=None):
        if self._delegating and any(m.role == "user" and "child-preview-task" in (m.content or "")
                                    for m in messages[:3]):
            from garuda.model.protocol import StreamDelta

            for _ in range(14):
                yield StreamDelta(content_delta="<b>child</b> streaming ")
                await asyncio.sleep(0.6)
            yield StreamDelta(tool_call_delta={
                "index": 0, "id": "child-done", "name": "task_complete",
                "arguments": '{"summary": "Finished the delegated investigation."}',
            })
            yield StreamDelta(done=True, finish_reason="tool_calls")
            return
        response = await self.complete(messages, tools, temperature, max_tokens)
        # Delay after real deltas so Chrome can observe the in-flight preview
        # before tool dispatch/completion, without a provider or a UI stub.
        async for delta in ScriptModel([response]).stream(messages, tools, temperature, max_tokens):
            yield delta
            if delta.content_delta:
                await asyncio.sleep(0.6)


#: Stands in for the real page body. The fetcher itself is covered by unit tests; what a
#: browser check adds is the panel, the route and the provenance line in the saved file.
async def main() -> None:
    port = int(sys.argv[1])
    sessions = Path(sys.argv[2])
    workspace = Path(sys.argv[3])
    # A second allowed workspace, so the check can hold two chats at once: each chat leases its
    # workspace for its whole life.
    second = workspace.parent / f"{workspace.name}-second"
    (second / "build").mkdir(parents=True, exist_ok=True)
    (second / "build" / "out.o").write_text("x\n")
    token = sys.argv[4]

    from garuda.interfaces import session as session_module

    # The real `create` resolves the default model through the model factory, which refuses
    # a model with no credential before building it; a dummy key lets it build the client
    # the script model then replaces. Nothing is ever sent with it.
    os.environ.setdefault("OPENROUTER_API_KEY", "local-browser-protocol-fixture")
    original_create = session_module.AgentSession.create.__func__

    async def create_with_script(cls, **kwargs):
        session = await original_create(cls, **kwargs)
        session.model = ArmedAskModel()
        # Two model calls per turn is all this needs; a cap keeps a runaway loop from
        # filling the transcript if the script ever changes.
        session.config.max_turns = 4
        session.config.enable_verifier = False
        session.config.enable_acceptance_contract = False
        session.config.subagents = [*(session.config.subagents or []), "harbor"]
        return session

    session_module.AgentSession.create = classmethod(create_with_script)

    # No check in this suite touches the network. The vetting itself is unit-tested; here the
    # subject is the route, the panel and the file that lands in the workspace.
    from garuda.tools import web as web_module

    class Page(io.BytesIO):
        status = 200

        def __init__(self, url):
            super().__init__(f"Retry documentation for {url}.\n\nThe ceiling is 120 seconds.".encode())
            self.url = url
            self.headers = Headers()
            self.headers["Content-Type"] = "text/plain; charset=utf-8"

        def geturl(self):
            return self.url

    class Opener:
        def open(self, request, timeout):
            return Page(request.full_url)

    # Replace only address lookup and HTTP transport; extraction, provenance,
    # source persistence and rendering remain the production owners.
    web_module._ssrf_error = lambda url: None
    web_module._build_opener = lambda allowed_domains=None: Opener()

    config = DashboardConfig(
        port=port,
        token=token,
        sessions_dir=sessions,
        allow_run=True,
        workspaces=(workspace, second),
        open_browser=False,
    )
    ctx = build_context(config, loop=asyncio.get_running_loop())
    # Short windows so the abandoned-tab check runs in seconds rather than minutes. The
    # values are published by /api/approvals, so the client and the check both read them
    # rather than assuming the defaults.
    ctx.live.approvals = ApprovalBroker(timeout=60.0, grace=3.0)
    ctx.live.reap_interval_seconds = 1.0

    # Arm the model as the turn is submitted: the only place that unambiguously knows a new
    # user turn has begun.
    original_turn = ctx.live.chat_turn

    async def armed_turn(chat_id, task):
        chat = ctx.live.chats.get(chat_id)
        if chat is not None and hasattr(chat.session.model, "arm"):
            chat.session.model.arm(task)
            # A plain-reply turn runs with the completion gate on, as a real chat does: that
            # gate is what used to answer a reply with "call task_complete" and keep going.
            chat.session.config.enable_verifier = "plain-reply" in task
        return await original_turn(chat_id, task)

    ctx.live.chat_turn = armed_turn
    server, bound = http_module.bind(ctx, port)
    print(f"scripted chat dashboard on {launch_url(ctx)}", flush=True)
    try:
        await asyncio.to_thread(server.serve_forever)
    finally:
        server.shutdown()
        server.server_close()
        await ctx.live.aclose()


if __name__ == "__main__":
    asyncio.run(main())
