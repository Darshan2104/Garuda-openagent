"""Opt-in live streaming through the native loop (#389).

Every test drives ``DefaultAgent.run`` with a delta consumer and checks what the
rest of the run acts on: the assembled response, dispatched tools, workspace
effects, usage and the ``model_response`` trajectory.
"""

import asyncio
import json
import os
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from garuda.core.events import EventStore
from garuda.core.loop import DefaultAgent
from garuda.core.metrics import aggregate_model_metrics
from garuda.model import streaming
from garuda.model.protocol import ContextOverflowError, ModelResponse, StreamDelta
from garuda.model.script_model import ScriptedStream, ScriptModel
from garuda.model.streaming import LiveDelta, stream_complete
from garuda.tools import default_tools
from garuda.types import AgentConfig, ToolCall
from garuda.workspace.local import LocalEnvironment

WRITE = {"path": "a.txt", "content": "hi"}
READ = {"path": "a.txt"}


def _tool_turn():
    return ModelResponse(
        content="Writing then reading.",
        tool_calls=[ToolCall(id="w", name="write_file", arguments=WRITE),
                    ToolCall(id="r", name="read_file", arguments=READ)],
        raw={"finish_reason": "tool_calls", "status": "completed"},
        usage={"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 49},
        reasoning_content="Plan: write, read.",
    )


def _interleaved_stream():
    """The same turn as ``_tool_turn``, as a provider might fragment it."""
    write, read = json.dumps(WRITE), json.dumps(READ)
    return ScriptedStream([
        StreamDelta(reasoning_delta="Plan: "),
        StreamDelta(content_delta="Writing "),
        StreamDelta(tool_call_delta={"index": 0, "id": "w", "name": "write_file", "arguments": write[:7]}),
        StreamDelta(reasoning_delta="write, read."),
        StreamDelta(tool_call_delta={"index": 1, "id": "r", "name": "read_file", "arguments": ""}),
        StreamDelta(content_delta="then reading."),
        StreamDelta(tool_call_delta={"index": 0, "arguments": write[7:]}),
        StreamDelta(tool_call_delta={"index": 1, "arguments": read}),
        StreamDelta(usage={"prompt_tokens": 40, "completion_tokens": 3, "total_tokens": 43}),
        StreamDelta(finish_reason="tool_calls", status="completed"),
        StreamDelta(usage={"prompt_tokens": 40, "completion_tokens": 9, "total_tokens": 49}),
        StreamDelta(done=True),
    ])


def _final():
    return ModelResponse(content="All done.", tool_calls=[], raw={"finish_reason": "stop"},
                         usage={"prompt_tokens": 60, "completion_tokens": 2, "total_tokens": 62})


async def _run(tmp_path, responses, consumer=None, model=None):
    events = EventStore()
    result = await DefaultAgent().run(
        task="t", model=model or ScriptModel(responses), env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=AgentConfig(max_turns=4, enable_verifier=False),
        events=events, model_delta_consumer=consumer,
    )
    return result, events.get_all()


def _of(events, kind):
    return [e["payload"] for e in events if e["type"] == kind]


def _comparable(payload):
    return {k: v for k, v in payload.items() if k not in {"duration_ms", "live_coverage"}}


async def test_streamed_run_matches_the_ordinary_run(tmp_path: Path):
    plain_dir, live_dir = tmp_path / "plain", tmp_path / "live"
    plain_dir.mkdir()
    live_dir.mkdir()
    plain, plain_events = await _run(plain_dir, [_tool_turn(), _final()])
    seen: list[LiveDelta] = []
    live, live_events = await _run(live_dir, [_interleaved_stream(), _final()], seen.append)

    assert [_comparable(p) for p in _of(live_events, "model_response")] == [
        _comparable(p) for p in _of(plain_events, "model_response")]
    assert [p["live_coverage"] for p in _of(live_events, "model_response")] == ["streamed"] * 2
    assert all("live_coverage" not in p for p in _of(plain_events, "model_response"))
    assert [(p["name"], p["arguments"]) for p in _of(live_events, "tool_call")] == [
        (p["name"], p["arguments"]) for p in _of(plain_events, "tool_call")]
    assert (live_dir / "a.txt").read_text() == "hi"
    assert live.metadata["usage"] == plain.metadata["usage"] == {
        "prompt_tokens": 100, "completion_tokens": 11, "total_tokens": 111}
    # Index 0 is the system prompt, which names each run's own workspace.
    assert [(m.role, m.content) for m in live.messages[1:]] == [
        (m.role, m.content) for m in plain.messages[1:]]
    assert "".join(d.text for d in seen if d.kind == "text") == "Writing then reading.All done."
    assert "".join(d.text for d in seen if d.kind == "reasoning") == "Plan: write, read."


@pytest.mark.parametrize("finish_reason", ["stop", None], ids=["finish-and-usage", "usage-only-done"])
async def test_terminal_only_stream_matches_the_ordinary_run(tmp_path: Path, monkeypatch, finish_reason):
    usage = {"prompt_tokens": 40, "completion_tokens": 0, "total_tokens": 40}
    ordinary = ModelResponse(content=None, tool_calls=[], raw={"finish_reason": finish_reason}, usage=usage)
    deltas = ([StreamDelta(finish_reason="stop", usage=usage), StreamDelta(done=True)]
              if finish_reason is not None else [StreamDelta(usage=usage, done=True)])
    plain, plain_events = await _run(tmp_path, [ordinary])

    # Trajectory events omit finish_reason; observe the real assembled response
    # on its way into the loop without replacing the streaming implementation.
    assembled = []

    async def observe_response(*args, **kwargs):
        call = await stream_complete(*args, **kwargs)
        assembled.append(call.response)
        return call

    monkeypatch.setattr(streaming, "stream_complete", observe_response)
    seen: list[LiveDelta] = []
    live, live_events = await _run(tmp_path, [ScriptedStream(deltas)], seen.append)

    [response] = assembled
    assert response.content == ordinary.content is None
    assert response.tool_calls == ordinary.tool_calls == []
    assert response.raw["finish_reason"] == ordinary.raw["finish_reason"] == finish_reason
    assert response.usage == ordinary.usage == usage
    [plain_response] = _of(plain_events, "model_response")
    [live_response] = _of(live_events, "model_response")
    assert _comparable(live_response) == _comparable(plain_response)
    assert live_response["live_coverage"] == "streamed"
    assert "stream_error" not in live_response
    assert _of(live_events, "model_call_failed") == []
    assert _of(live_events, "tool_call") == []
    assert seen == []
    assert live.success == plain.success is True
    assert live.final_message == plain.final_message == ""
    assert live.metadata["usage"] == plain.metadata["usage"] == usage


async def test_truncated_streamed_arguments_are_not_dispatched(tmp_path: Path):
    stream = ScriptedStream([
        StreamDelta(tool_call_delta={"index": 0, "id": "w", "name": "write_file",
                                     "arguments": '{"path": "a.txt", "content": "h'}),
        StreamDelta(finish_reason="length"),
        StreamDelta(done=True),
    ])
    result, events = await _run(tmp_path, [stream, _final()], lambda d: None)

    assert not (tmp_path / "a.txt").exists()
    assert _of(events, "tool_result") == []
    [answer] = [m for m in result.messages if m.tool_call_id == "w"]
    assert "Malformed tool arguments" in answer.content
    assert any(p.get("truncated") for p in _of(events, "model_response"))


@pytest.mark.parametrize("ending", ["error", "no_terminal_chunk"])
async def test_midstream_failure_falls_back_once_without_dispatch(tmp_path: Path, ending):
    deltas = [
        StreamDelta(content_delta="Partial "),
        StreamDelta(tool_call_delta={"index": 0, "id": "w", "name": "write_file",
                                     "arguments": json.dumps(WRITE)}),
        StreamDelta(usage={"prompt_tokens": 40, "completion_tokens": 4}),
    ]
    if ending == "error":
        deltas.append(ConnectionResetError("dropped"))
    seen: list[LiveDelta] = []
    result, events = await _run(tmp_path, [ScriptedStream(deltas), _final()], seen.append)

    assert not (tmp_path / "a.txt").exists()
    assert _of(events, "tool_call") == []
    assert [(d.kind, d.text) for d in seen] == [("text", "Partial "), ("discard", "")]
    [response] = _of(events, "model_response")
    assert response["content"] == "All done."
    assert response["live_coverage"] == "fallback"
    assert response["stream_error"] == ("ConnectionResetError: dropped" if ending == "error"
                                        else "IncompleteStreamError: stream ended without a terminal chunk")
    assert [a["outcome"] for a in response["attempt_usage"]] == ["failed", "success"]
    assert response["usage"] == {"prompt_tokens": 100, "completion_tokens": 6, "total_tokens": 62}
    assert "total_tokens" in response["usage_unknown"]
    assert result.metadata["usage"] == response["usage"]
    assert result.success and result.final_message == "All done."


async def test_fallback_with_nested_or_missing_usage_values_keeps_the_answer(tmp_path: Path):
    stream = ScriptedStream([StreamDelta(content_delta="Par"),
                             StreamDelta(usage={"prompt_tokens": 40, "completion_tokens": 1}),
                             ConnectionResetError("dropped")])
    answer = ModelResponse(content="All done.", tool_calls=[], raw={"finish_reason": "stop"},
                           usage={"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 3},
                                  "cost_usd": None})
    result, events = await _run(tmp_path, [stream, answer], lambda d: None)

    [response] = _of(events, "model_response")
    assert response["live_coverage"] == "fallback"
    assert response["usage"] == {"prompt_tokens": 45, "completion_tokens": 1}
    assert result.success and result.final_message == "All done."


async def test_failed_fallback_records_one_failed_call(tmp_path: Path):
    class Unreachable(ScriptModel):
        async def complete(self, *args, **kwargs):
            raise ConnectionError("still down")

    stream = ScriptedStream([StreamDelta(content_delta="Par"),
                             StreamDelta(usage={"prompt_tokens": 40, "completion_tokens": 1}),
                             ConnectionResetError("dropped")])
    result, events = await _run(tmp_path, [], lambda d: None, model=Unreachable([stream]))

    assert not result.success
    # A failed call is its own event; no model_response reads as a reply.
    assert _of(events, "model_response") == []
    [failed] = _of(events, "model_call_failed")
    assert failed["outcome"] == "failed"
    assert failed["live_coverage"] == "fallback"
    assert failed["stream_error"] == "ConnectionResetError: dropped"
    assert failed["usage"] == {"prompt_tokens": 40, "completion_tokens": 1}
    assert result.metadata["usage"] == failed["usage"]


@pytest.mark.parametrize("status,partial,missing", [
    pytest.param(None, True, 1, id="incomplete-stream"),
    pytest.param(500, True, 1, id="500-after-content"),
    pytest.param(500, False, 1, id="500-before-content"),
    pytest.param(400, True, 1, id="400-after-content"),
    pytest.param(400, False, 0, id="rejected-400-before-content"),
])
async def test_completed_stream_fallback_spend(tmp_path, status, partial, missing):
    from garuda.core.spend import SpendLimitExceeded

    deltas = [StreamDelta(content_delta="Partial")] if partial else []
    if status is not None:
        error = RuntimeError("stream failed")
        error.status_code = status
        deltas.append(error)
    answer = ModelResponse(content="All done.", tool_calls=[],
                           usage={"prompt_tokens": 20, "total_tokens": 24, "cost_usd": 0.3})
    config = AgentConfig(max_turns=1, enable_verifier=False, force_final_submission=False,
                         max_tokens=50, max_run_cost_usd=1.0)
    result = await DefaultAgent().run(
        task="t", model=ScriptModel([ScriptedStream(deltas), answer]),
        env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(), config=config,
        model_delta_consumer=lambda d: None,
    )
    assert result.final_message == "All done."
    gate = config.spend_gate
    assert gate.settled_tokens == 24 + 20 * missing
    assert gate.settled_cost_usd == 0.3
    assert gate.cost_unknown_calls == gate.estimated_token_calls == missing
    assert gate.snapshot().get("unreported_failed_attempts", 0) == missing
    assert gate.unpriced_model is None
    if missing:
        with pytest.raises(SpendLimitExceeded) as refused:
            await gate.admit("main", estimate_tokens=50)
        assert refused.value.cause == "cost_unknown"
    else:
        await gate.admit("main", estimate_tokens=50)


@pytest.mark.parametrize("stream_status,fallback_status,delta,rejected", [
    pytest.param(400, 400, None, True, id="400-then-400-before-delta"),
    pytest.param(500, 429, None, False, id="500-then-429-before-delta"),
    pytest.param(400, 400, StreamDelta(content_delta="Partial"), False, id="400-after-text"),
    pytest.param(400, 400, StreamDelta(reasoning_delta="Plan"), False, id="400-after-reasoning"),
    pytest.param(400, 400, StreamDelta(tool_call_delta={"index": 0, "arguments": "{"}),
                 False, id="400-after-tool-fragment"),
    pytest.param(400, 400, StreamDelta(usage={"total_tokens": 0}), False, id="400-after-usage"),
    pytest.param(400, 400, StreamDelta(), False, id="400-after-empty-delta"),
])
async def test_failed_stream_fallback_spend(tmp_path, stream_status, fallback_status, delta, rejected):
    # Neither error supplies attempt_usage: the stream accumulator and fallback
    # accounting must produce the provenance used by the run's spend gate.
    stream_error = RuntimeError("stream failed")
    stream_error.status_code = stream_status
    fallback_error = RuntimeError("fallback failed")
    fallback_error.status_code = fallback_status

    class Unreachable(ScriptModel):
        async def complete(self, *args, **kwargs):
            raise fallback_error

    model = Unreachable([ScriptedStream(([delta] if delta is not None else []) + [stream_error])])
    config = AgentConfig(max_turns=3, enable_verifier=False, max_tokens=50, max_run_tokens=10_000)
    events = EventStore()
    result = await DefaultAgent().run(
        task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=config, events=events, model_delta_consumer=lambda d: None,
    )

    assert not result.success
    [failed] = _of(events.get_all(), "model_call_failed")
    assert failed["live_coverage"] == "fallback"
    assert failed["usage"] == (delta.usage or {} if delta is not None else {})
    gate = config.spend_gate
    assert gate.failed_without_usage == int(rejected)
    assert gate.unknown_outcome_calls == gate.estimated_token_calls == gate.cost_unknown_calls == int(not rejected)
    assert (gate.settled_tokens == 0) if rejected else (gate.settled_tokens > 0)
    assert gate.reserved_tokens == gate.reserved_calls == 0
    # This emitted evidence must identify both attempts, even for legacy models.
    assert [a.get("rejected") for a in failed["attempt_usage"]] == [rejected, True]


async def test_cancellation_propagates_with_nothing_dispatched(tmp_path: Path):
    started = asyncio.Event()

    async def stalled(delta):
        started.set()
        await asyncio.Event().wait()

    stream = ScriptedStream([
        StreamDelta(tool_call_delta={"index": 0, "id": "w", "name": "write_file",
                                     "arguments": json.dumps(WRITE)}),
        StreamDelta(content_delta="Writing"),
        StreamDelta(done=True),
    ])
    model = ScriptModel([stream, _final()])
    events = EventStore()
    task = asyncio.create_task(DefaultAgent().run(
        task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=AgentConfig(max_turns=4, enable_verifier=False),
        events=events, model_delta_consumer=stalled,
    ))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not (tmp_path / "a.txt").exists()
    assert _of(events.get_all(), "tool_call") == []
    assert _of(events.get_all(), "model_response") == []
    assert len(model._responses) == 1  # no fallback call was made


@pytest.mark.parametrize("with_attempts", [False, True], ids=["usage-only", "attempt-provenance"])
async def test_cancelled_stream_keeps_reported_partial_usage(tmp_path: Path, with_attempts):
    started = asyncio.Event()

    async def stalled(delta):
        if delta.kind == "text":
            started.set()
            await asyncio.Event().wait()

    partial = {"prompt_tokens": 40, "completion_tokens": 1, "total_tokens": 41,
               "cost_usd": 0.002}
    attempts = [{"usage": partial, "outcome": "success"}] if with_attempts else None
    stream = ScriptedStream([StreamDelta(usage=partial, attempt_usage=attempts),
                             StreamDelta(content_delta="Par"),
                             StreamDelta(done=True)])
    config = AgentConfig(max_tokens=50, max_run_tokens=1_000_000, max_run_cost_usd=1.0)
    events = EventStore()
    task = asyncio.create_task(DefaultAgent().run(
        task="t", model=ScriptModel([stream]), env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=config, events=events, model_delta_consumer=stalled,
    ))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        estimate = config.spend_gate.reserved_tokens
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    [failed] = _of(events.get_all(), "model_call_failed")
    assert failed["outcome"] == "interrupted"
    assert failed["usage"] == partial
    assert failed["live_coverage"] == "streamed"
    assert failed["attempt_usage"] == [
        {"usage": partial, "outcome": "interrupted", "rejected": False}]
    if with_attempts:
        assert attempts == [{"usage": partial, "outcome": "success"}]
    assert _of(events.get_all(), "model_response") == []
    assert _of(events.get_all(), "tool_call") == []
    gate = config.spend_gate
    assert gate.settled_cost_usd == 0.002
    assert gate.interrupted_calls == gate.cost_unknown_calls == 1
    assert gate.settled_tokens >= estimate > 41
    assert gate.reserved_tokens == gate.reserved_calls == 0
    metrics = aggregate_model_metrics(events.get_all())
    for dimension in ("by_model_binding_role", "by_call_purpose"):
        [record] = metrics[dimension].values()
        assert record["calls"] == 1
        assert record["cost_unknown_calls"] == 1
        assert record["cost_usd"] == partial["cost_usd"]
        assert record["completion_tokens"] == 1
        assert record["total_tokens"] == 41
        assert record["usage_unknown_calls"] == {
            "completion_tokens": 1, "total_tokens": 1, "cost_usd": 1}


async def test_cancelled_fallback_keeps_failed_stream_usage(tmp_path: Path):
    started = asyncio.Event()

    class HangingFallback(ScriptModel):
        async def complete(self, *args, **kwargs):
            started.set()
            await asyncio.Event().wait()

    partial = {"prompt_tokens": 40, "completion_tokens": 1, "total_tokens": 41,
               "cost_usd": 0.002}
    stream = ScriptedStream([StreamDelta(usage=partial), ConnectionResetError("dropped")])
    config = AgentConfig(max_tokens=50, max_run_tokens=1_000_000, max_run_cost_usd=1.0)
    events = EventStore()
    task = asyncio.create_task(DefaultAgent().run(
        task="t", model=HangingFallback([stream]), env=LocalEnvironment(workspace_root=tmp_path),
        tools=default_tools(), config=config, events=events, model_delta_consumer=lambda d: None,
    ))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        estimate = config.spend_gate.reserved_tokens
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    [failed] = _of(events.get_all(), "model_call_failed")
    assert failed["outcome"] == "interrupted"
    assert failed["live_coverage"] == "fallback"
    assert failed["stream_error"] == "ConnectionResetError: dropped"
    assert [a["outcome"] for a in failed["attempt_usage"]] == ["failed", "interrupted"]
    assert failed["attempt_usage"][-1] == {
        "usage": {}, "outcome": "interrupted", "rejected": False}
    assert failed["usage"] == partial
    assert _of(events.get_all(), "model_response") == []
    assert _of(events.get_all(), "tool_call") == []
    gate = config.spend_gate
    # The interrupted fallback keeps its own reservation on top of stream usage.
    assert gate.settled_tokens == 41 + estimate
    assert gate.settled_cost_usd == 0.002
    assert gate.interrupted_calls == gate.cost_unknown_calls == gate.estimated_token_calls == 1
    assert gate.unreported_failed_attempts == 1
    assert gate.reserved_tokens == gate.reserved_calls == 0


async def test_disconnected_consumer_does_not_change_the_run(tmp_path: Path):
    calls = []

    def gone(delta):
        calls.append(delta)
        raise BrokenPipeError("viewer left")

    result, events = await _run(tmp_path, [_interleaved_stream(), _final()], gone)

    assert (tmp_path / "a.txt").read_text() == "hi"
    first = _of(events, "model_response")[0]
    assert first["live_coverage"] == "streamed"
    assert first["live_consumer_error"] == "BrokenPipeError"
    assert len(calls) == 2  # one delta per call, then detached
    assert result.success


async def test_model_without_stream_keeps_the_complete_path(tmp_path: Path):
    class CompleteOnly:
        model_name = "legacy/complete-only"
        supports_tool_calling = True

        def __init__(self):
            self._inner = ScriptModel([_tool_turn(), _final()])

        async def complete(self, messages, tools=None, max_tokens=None):
            return await self._inner.complete(messages, tools=tools, max_tokens=max_tokens)

        def count_tokens(self, messages):
            return self._inner.count_tokens(messages)

    seen = []
    result, events = await _run(tmp_path, [], seen.append, model=CompleteOnly())

    assert seen == []
    assert [p["live_coverage"] for p in _of(events, "model_response")] == ["not_streamed"] * 2
    assert (tmp_path / "a.txt").read_text() == "hi"
    assert result.success


async def test_overflow_is_not_replayed_without_streaming():
    model = ScriptModel([ScriptedStream([StreamDelta(content_delta="x"), ContextOverflowError("big")]),
                         _final()])
    seen: list[LiveDelta] = []
    with pytest.raises(ContextOverflowError) as raised:
        await stream_complete(model, [], consumer=seen.append)
    assert raised.value.live == {"live_coverage": "not_streamed"}
    assert [d.kind for d in seen] == ["text", "discard"]
    assert len(model._responses) == 1  # the loop shrinks and asks again; no blind replay


@contextmanager
def _sse_endpoint(chunks: list[dict], completion: dict | None = None):
    """A local OpenAI-compatible endpoint that streams ``chunks`` over real HTTP.

    A non-streaming request is answered with ``completion``; ``server.streamed``
    records each request's ``stream`` flag.
    """

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.streamed.append(bool(request.get("stream")))
            if not request.get("stream"):
                assert completion is not None
                body = json.dumps(completion).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    server.streamed = []
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _chunk(delta=None, finish_reason=None, usage=None):
    chunk = {"id": "s", "object": "chat.completion.chunk", "created": 1, "model": "fixture",
             "choices": [] if delta is None and finish_reason is None
             else [{"index": 0, "delta": delta or {}, "finish_reason": finish_reason}]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


async def test_litellm_stream_over_http_dispatches_only_the_assembled_call(tmp_path: Path):
    from garuda.model.litellm_model import LitellmModel

    args = json.dumps(WRITE)
    first_turn = [
        _chunk({"role": "assistant", "content": "Writ"}),
        _chunk({"content": "ing."}),
        _chunk({"tool_calls": [{"index": 0, "id": "call_w", "type": "function",
                                "function": {"name": "write_file", "arguments": args[:9]}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": args[9:]}}]}),
        _chunk(finish_reason="tool_calls"),
        _chunk(usage={"prompt_tokens": 30, "completion_tokens": 7, "total_tokens": 37}),
    ]
    seen: list[LiveDelta] = []
    with _sse_endpoint(first_turn) as server:
        model = LitellmModel("openai/fixture", api_key="local-fixture", max_retries=1,
                             api_base=f"http://127.0.0.1:{server.server_port}/v1")
        events = EventStore()
        await DefaultAgent().run(
            task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path),
            tools=default_tools(), config=AgentConfig(max_turns=1, enable_verifier=False,
                                                      force_final_submission=False),
            events=events, model_delta_consumer=seen.append,
        )

    response = _of(events.get_all(), "model_response")[0]
    assert response["content"] == "Writing."
    assert response["tool_calls"] == [{"id": "call_w", "name": "write_file", "arguments": WRITE}]
    assert response["usage"] == {"prompt_tokens": 30, "completion_tokens": 7, "total_tokens": 37}
    assert response["live_coverage"] == "streamed"
    assert [d.text for d in seen if d.kind == "text"] == ["Writ", "ing."]
    assert (tmp_path / "a.txt").read_text() == "hi"


async def test_litellm_stream_closed_before_finish_reason_falls_back(tmp_path: Path):
    from garuda.model.litellm_model import LitellmModel

    # The connection closes cleanly mid-answer: no chunk carries a finish_reason.
    cut_short = [
        _chunk({"role": "assistant", "content": "Partial ans"}),
        _chunk({"tool_calls": [{"index": 0, "id": "call_w", "type": "function",
                                "function": {"name": "write_file", "arguments": json.dumps(WRITE)[:12]}}]}),
    ]
    completion = {"id": "c", "object": "chat.completion", "created": 1, "model": "fixture",
                  "choices": [{"index": 0, "finish_reason": "stop",
                               "message": {"role": "assistant", "content": "All done."}}],
                  "usage": {"prompt_tokens": 30, "completion_tokens": 2, "total_tokens": 32}}
    seen: list[LiveDelta] = []
    config = AgentConfig(max_turns=1, enable_verifier=False, force_final_submission=False,
                         max_run_tokens=1_000_000)
    with _sse_endpoint(cut_short, completion) as server:
        model = LitellmModel("openai/fixture", api_key="local-fixture", max_retries=1,
                             api_base=f"http://127.0.0.1:{server.server_port}/v1")
        events = EventStore()
        result = await DefaultAgent().run(
            task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path),
            tools=default_tools(), config=config,
            events=events, model_delta_consumer=seen.append,
        )

    assert server.streamed == [True, False]
    [response] = _of(events.get_all(), "model_response")
    assert response["live_coverage"] == "fallback"
    # Either Garuda's own check or a newer LiteLLM (1.109 raises MidStreamFallbackError
    # "Stream ended before a finish...") may notice the early end; both must fall back.
    error = response["stream_error"]
    assert error.startswith("IncompleteStreamError") or "Stream ended before" in error, error
    assert response["content"] == "All done."
    assert _of(events.get_all(), "tool_call") == []
    assert not (tmp_path / "a.txt").exists()
    assert [d.kind for d in seen] == ["text", "discard"]
    assert result.final_message == "All done."
    # Every attempt is charged once: the cut-off stream either reported its own
    # usage (newer LiteLLM estimates it) or is charged at the request's prompt size.
    from garuda.core.spend import usage_tokens
    from garuda.model.usage import unreported_attempts

    attempts = response["attempt_usage"]
    assert [a["outcome"] for a in attempts] == ["failed", "success"]
    gate = config.spend_gate
    unreported = gate.snapshot()["unreported_failed_attempts"]
    reported = sum(usage_tokens(a["usage"]) for a in attempts)
    assert unreported == unreported_attempts(attempts)
    assert gate.settled_tokens == reported + 30 * unreported
    assert gate.settled_tokens > 32


def _subagent_call(name="invoke_subagent", **arguments):
    return ModelResponse(content=None, tool_calls=[ToolCall("delegated", name, arguments)])


def _child_stream(text="child working", *, fail=False):
    return ScriptedStream([
        StreamDelta(content_delta=text[:5]),
        StreamDelta(content_delta=text[5:]),
        *([ConnectionError("child disconnected")] if fail else [
            StreamDelta(tool_call_delta={
                "index": 0, "id": "child-done", "name": "task_complete",
                "arguments": json.dumps({"summary": "Finished the delegated investigation."}),
            }),
            StreamDelta(done=True, finish_reason="tool_calls"),
        ]),
    ])


@pytest.mark.parametrize("enabled", [True, False])
async def test_subagent_deltas_are_labelled_only_when_opted_in(tmp_path, enabled):
    from garuda.types import Role

    events = EventStore(persist_path=tmp_path / "events.jsonl")
    seen = []
    config = (AgentConfig(stream_subagent_deltas=True, enable_verifier=False)
              if enabled else AgentConfig(enable_verifier=False))
    child = (_child_stream() if enabled else
             _subagent_call("task_complete", summary="Finished the delegated investigation."))
    result = await DefaultAgent().run(
        task="delegate then answer", model=ScriptModel([
            _subagent_call(profile="harbor", task="investigate", handoff="none"),
            child,
            _subagent_call("task_complete", summary="Finished the delegated investigation."),
            ScriptedStream([StreamDelta(content_delta="Parent answer."),
                            StreamDelta(done=True, finish_reason="stop")]),
        ]), env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(),
        config=config, events=events, model_delta_consumer=seen.append,
    )

    assert result.success and result.final_message == "Parent answer."
    [handoff] = [p for p in _of(events.get_all(), "user_message") if p.get("subagent")]
    child_events = [json.loads(line) for line in
                    (tmp_path / "subagents" / f"{handoff['session_id']}.jsonl").read_text().splitlines()]
    labelled = [d for d in seen if d.source is not None]
    if enabled:
        assert "".join(d.text for d in labelled if d.kind == "text") == "child working"
        assert {(d.source, d.agent, d.depth) for d in labelled} == {
            (handoff["session_id"], "harbor", 1),
        }
        assert _of(child_events, "model_response")[0]["live_coverage"] == "streamed"
    else:
        assert labelled == []
        assert all("live_coverage" not in p for p in _of(child_events, "model_response"))
    assert "".join(d.text for d in seen if d.kind == "text" and d.source is None) == "Parent answer."
    assert all(d.agent is None and d.depth == 0 for d in seen if d.source is None)
    assert not any(m.role == Role.ASSISTANT and "child working" in (m.content or "")
                   for m in result.messages)


async def test_nested_child_fallback_discards_only_the_innermost_source(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    user_agents = Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).parent / "agents"  # relay turns the verifier off: a user agent
    user_agents.mkdir(exist_ok=True)
    (user_agents / "relay.yaml").write_text(
        "name: relay\npermission_mode: yolo\ntools: [invoke_subagent, task_complete]\n"
        "enable_acceptance_contract: false\nenable_verifier: false\n"
    )
    seen = []

    async def consume(delta):
        seen.append(delta)

    result = await DefaultAgent().run(
        task="delegate twice", model=ScriptModel([
            _subagent_call(profile="relay", task="delegate again", handoff="none"),
            _subagent_call(profile="harbor", task="investigate", handoff="none"),
            _child_stream(fail=True),
            _subagent_call("task_complete", summary="Recovered the delegated investigation."),
            _subagent_call("task_complete", summary="Finished the delegated investigation."),
            ModelResponse(content="Relay finished.", tool_calls=[]),
            _final(),
        ]), env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(),
        agents_dir=agents, config=AgentConfig(stream_subagent_deltas=True, enable_verifier=False),
        model_delta_consumer=consume,
    )
    assert result.success
    [discard] = [d for d in seen if d.kind == "discard"]
    assert discard.source is not None and discard.agent == "harbor" and discard.depth == 2
    assert {d.source for d in seen if d.text.startswith("child")} == {discard.source}
    relay = [d for d in seen if d.agent == "relay"]
    assert "".join(d.text for d in relay) == "Relay finished."
    assert {d.depth for d in relay} == {1}
    assert {d.source for d in relay}.isdisjoint({discard.source, None})


@pytest.mark.parametrize("kind", ["collection", "consult"])
async def test_consult_and_collection_children_never_forward_deltas(tmp_path, monkeypatch, kind):
    from garuda.core.sessions import SessionStore
    from garuda.model.config import CollectionPolicy
    from garuda.types import Role

    seen = []
    config = AgentConfig(stream_subagent_deltas=True, enable_verifier=False,
                         bootstrap_environment=False, enable_three_step_summary=False)
    events = EventStore(persist_path=tmp_path / "events.jsonl")
    kwargs = {}
    if kind == "collection":
        child = ScriptModel([_subagent_call("submit_collection", summary="No facts needed.",
                            findings=[], evidence=[], unknowns=["No evidence available."], buffer_ids=[])])
        parent = ScriptModel([
            _subagent_call("delegate_collection", objective="inspect", questions=["what is here?"], handoff="none"),
            _final(),
        ])
        kwargs = {"collection_model": child, "collection_policy": CollectionPolicy(enabled=True)}
    else:
        import subprocess

        import garuda.model.factory as factory
        from garuda.consult.service import ConsultService
        from tests.test_consult import make_resolved

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        subprocess.run(["git", "init", "-q", str(workspace)], check=True)
        (workspace / "notes.txt").write_text("evidence")
        store = SessionStore(tmp_path / "sessions")
        store.begin(events.session_id, task="inspect", model="m1", agent="build", workspace=str(workspace))
        store.update_meta(events.session_id, {"role": {"name": "coder", "runtime_id": "native", "kind": "native"}})
        child = ScriptModel([_subagent_call("task_complete", summary="Inspect the notes before editing.")])
        monkeypatch.setitem(factory._registry, "litellm", lambda *a, **kw: child)
        config.consult_service = ConsultService(store, make_resolved())
        config.consult_targets = ["reviewer"]
        parent = ScriptModel([_subagent_call("consult", target="reviewer", question="What should I inspect?"), _final()])
    result = await DefaultAgent().run(
        task="inspect", model=parent, env=LocalEnvironment(workspace if kind == "consult" else tmp_path), config=config,
        events=events, tools=default_tools(), model_delta_consumer=seen.append, **kwargs,
    )
    assert result.success
    assert any(d.kind == "text" and d.source is None for d in seen)
    assert not any(d.source is not None for d in seen)
    assert any(m.role == Role.TOOL for m in result.messages)
    # Prove the auxiliary provider actually ran, rather than passing because
    # admission rejected it before forwarding could be exercised.
    assert child._responses == [], [m.content for m in result.messages if m.role == Role.TOOL]
