"""Model-layer resilience: retry classification, Retry-After, max_retries=0,
non-retryable fast-fail, and mid-stream fallback."""


import litellm
import pytest

import garuda.model.litellm_model as lm
from garuda.model.litellm_model import (
    LitellmModel,
    _is_retryable,
    _retry_after_seconds,
)
from garuda.model.protocol import ModelResponse
from garuda.types import Message, Role


class _StatusExc(Exception):
    def __init__(self, status_code):
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class _RetryAfterExc(Exception):
    def __init__(self, retry_after=None, header=None):
        super().__init__("rate limited")
        if retry_after is not None:
            self.retry_after = retry_after
        if header is not None:
            self.response = type("R", (), {"headers": {"retry-after": header}})()


def test_is_retryable_by_type():
    assert _is_retryable(litellm.RateLimitError("x", llm_provider="p", model="m"))


def test_is_retryable_by_status_code():
    assert _is_retryable(_StatusExc(529))   # overloaded
    assert _is_retryable(_StatusExc(503))
    assert not _is_retryable(_StatusExc(400))  # bad request
    assert not _is_retryable(_StatusExc(401))
    assert not _is_retryable(ValueError("nope"))


def test_retry_after_from_attr_and_header():
    assert _retry_after_seconds(_RetryAfterExc(retry_after=5)) == 5.0
    assert _retry_after_seconds(_RetryAfterExc(header="12")) == 12.0
    assert _retry_after_seconds(_RetryAfterExc(retry_after=99999)) == lm._MAX_RETRY_SLEEP  # capped
    assert _retry_after_seconds(ValueError("none")) is None


async def test_max_retries_zero_raises_real_exception(monkeypatch):
    async def always_rate_limited(**kwargs):
        raise litellm.RateLimitError("rl", llm_provider="p", model="m")

    monkeypatch.setattr(lm.litellm, "acompletion", always_rate_limited)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=0)
    # Must raise the actual error, NOT TypeError from `raise None`.
    with pytest.raises(litellm.RateLimitError):
        await model.complete([Message(role=Role.USER, content="hi")])


async def test_non_retryable_fails_fast(monkeypatch):
    calls = {"n": 0}

    async def bad_request(**kwargs):
        calls["n"] += 1
        raise _StatusExc(400)

    monkeypatch.setattr(lm.litellm, "acompletion", bad_request)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=5)
    with pytest.raises(_StatusExc):
        await model.complete([Message(role=Role.USER, content="hi")])
    assert calls["n"] == 1  # no wasted retries on a 400


async def test_transient_status_is_retried(monkeypatch):
    calls = {"n": 0}

    async def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _StatusExc(529)
        return _fake_response("done")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(lm.litellm, "acompletion", flaky)
    monkeypatch.setattr(lm.asyncio, "sleep", no_sleep)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=5)
    resp = await model.complete([Message(role=Role.USER, content="hi")])
    assert resp.content == "done"
    assert calls["n"] == 3


async def test_complete_streaming_falls_back_on_midstream_error(monkeypatch):
    model = LitellmModel("openai/gpt-4o-mini")

    async def dying_stream(*args, **kwargs):
        from garuda.model.protocol import StreamDelta

        yield StreamDelta(
            content_delta="par", finish_reason="length", status="incomplete"
        )
        raise litellm.APIConnectionError("dropped", llm_provider="p", model="m")

    async def fake_complete(messages, tools=None, temperature=None, max_tokens=None):
        return ModelResponse(
            content="full answer",
            tool_calls=[],
            raw={"finish_reason": "stop", "status": "completed"},
        )

    monkeypatch.setattr(model, "stream", dying_stream)
    monkeypatch.setattr(model, "complete", fake_complete)
    resp = await model.complete_streaming([Message(role=Role.USER, content="hi")])
    assert resp.content == "full answer"  # fell back to non-streaming complete
    assert resp.raw == {"finish_reason": "stop", "status": "completed"}


def _fake_response(text):
    from types import SimpleNamespace

    msg = SimpleNamespace(content=text, tool_calls=[], reasoning_content=None, thinking_blocks=None)
    choice = SimpleNamespace(message=msg, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=None)


def _reported_error(status, usage=None):
    import httpx

    exc = _StatusExc(status)
    exc.response = httpx.Response(status, json={"usage": usage} if usage is not None else {})
    return exc


def _priced_response(prompt=20, completion=4, cost=0.3):
    return litellm.ModelResponse(
        choices=[{"message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
        usage={"prompt_tokens": prompt, "completion_tokens": completion,
               "total_tokens": prompt + completion, "cost": cost},
    )


@pytest.fixture
def no_backoff(monkeypatch):
    async def no_sleep(_):
        pass

    monkeypatch.setattr(lm.asyncio, "sleep", no_sleep)


@pytest.mark.parametrize("first,reported,success_prompt,expected_tokens,missing", [
    pytest.param(litellm.InternalServerError, None, True, 44, 1, id="500"),
    pytest.param(litellm.Timeout, None, True, 44, 1, id="timeout"),
    pytest.param(litellm.APIConnectionError, None, True, 44, 1, id="connection"),
    pytest.param(litellm.RateLimitError, None, True, 24, 0, id="rejected-429"),
    pytest.param(None, {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.1},
                 True, 36, 0, id="reported"),
    pytest.param(None, {"prompt_tokens": 10, "cost": 0.1},
                 True, 34, 0, id="partial-token-fields"),
    pytest.param(litellm.InternalServerError, None, False, 54, 1, id="reservation-fallback"),
])
async def test_completed_retry_spend(
    monkeypatch, no_backoff, first, reported, success_prompt, expected_tokens, missing,
):
    from garuda.core.events import EventStore
    from garuda.core.spend import SpendGate, SpendLimitExceeded
    from garuda.model import accounting

    error = first("failed", llm_provider="p", model="m") if first else _reported_error(529, reported)
    success = _priced_response()
    if not success_prompt:
        success.usage = {"completion_tokens": 4, "cost": 0.3}
    replies = iter([error, success])

    async def complete(**kwargs):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    gate = SpendGate(max_cost_usd=1.0)
    token = accounting.bind(EventStore(), gate)
    try:
        await accounting.complete(LitellmModel("openai/gpt-4o-mini", max_retries=2), [],
                                  purpose="summary", max_tokens=50)
    finally:
        accounting.reset(token)
    assert gate.settled_tokens == expected_tokens
    assert gate.settled_cost_usd == pytest.approx(0.4 if reported else 0.3)
    assert gate.cost_unknown_calls == missing
    assert gate.snapshot().get("unreported_failed_attempts", 0) == missing
    assert gate.estimated_token_calls == missing
    assert gate.unpriced_model is None
    if missing:
        with pytest.raises(SpendLimitExceeded) as refused:
            await gate.admit("summary", estimate_tokens=50)
        assert refused.value.cause == "cost_unknown"
        assert "1 attempt(s) without reported usage" in str(refused.value)
        assert "--max-run-tokens" in str(refused.value)
    else:
        await gate.admit("summary", estimate_tokens=50)


async def test_unreported_retry_with_reported_terminal_failure(monkeypatch, no_backoff):
    from garuda.core.events import EventStore
    from garuda.core.spend import SpendGate, SpendLimitExceeded
    from garuda.model import accounting

    errors = iter([_reported_error(500), _reported_error(
        529, {"prompt_tokens": 20, "completion_tokens": 4, "cost": 0.3})])

    async def complete(**kwargs):
        raise next(errors)

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    gate = SpendGate(max_cost_usd=1.0)
    token = accounting.bind(EventStore(), gate)
    try:
        with pytest.raises(_StatusExc):
            await accounting.complete(LitellmModel("openai/gpt-4o-mini", max_retries=2), [],
                                      purpose="summary", max_tokens=50)
    finally:
        accounting.reset(token)
    assert gate.settled_tokens == 44
    assert gate.settled_cost_usd == 0.3
    assert gate.cost_unknown_calls == gate.estimated_token_calls == 1
    assert gate.snapshot()["unreported_failed_attempts"] == 1
    assert gate.unknown_outcome_calls == 0
    with pytest.raises(SpendLimitExceeded) as refused:
        await gate.admit("summary", estimate_tokens=50)
    assert refused.value.cause == "cost_unknown"


@pytest.mark.parametrize("prompt", [20, None], ids=["reported-prompt", "reservation-fallback"])
@pytest.mark.parametrize("entry", ["complete_streaming", "loop"])
async def test_stream_setup_retry_spend(monkeypatch, no_backoff, tmp_path, prompt, entry):
    from garuda.core.events import EventStore
    from garuda.core.loop import DefaultAgent
    from garuda.core.spend import SpendGate
    from garuda.model import accounting
    from garuda.tools import default_tools
    from garuda.types import AgentConfig
    from garuda.workspace.local import LocalEnvironment

    async def chunks():
        yield litellm.ModelResponse(
            stream=True, choices=[{"delta": {"content": "done"}, "finish_reason": "stop"}],
            usage={"completion_tokens": 4, "cost": 0.3,
                   **({"prompt_tokens": prompt, "total_tokens": prompt + 4} if prompt else {})},
        )

    calls = 0

    async def complete(**kwargs):
        nonlocal calls
        calls += 1
        assert kwargs["stream"]
        if calls == 1:
            raise _reported_error(500)
        return chunks()

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=2)
    snapshots = []
    gate = SpendGate(max_tokens=10_000, checkpoint=snapshots.append)
    if entry == "complete_streaming":
        reservation = await gate.admit("main", estimate_tokens=50)
        response = await model.complete_streaming([], max_tokens=50)
        await accounting.settle(gate, reservation, response=response, model=model)
    else:
        await DefaultAgent().run(
            task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path),
            tools=default_tools(), config=AgentConfig(max_turns=1, enable_verifier=False,
                force_final_submission=False, max_tokens=50, spend_gate=gate),
            events=EventStore(), model_delta_consumer=lambda d: None,
        )
    estimate = snapshots[0]["reserved_tokens"]
    assert calls == 2
    assert gate.settled_tokens == (44 if prompt else 4 + estimate)
    assert gate.settled_cost_usd == 0.3
    assert gate.cost_unknown_calls == gate.estimated_token_calls == 1
    assert gate.snapshot()["unreported_failed_attempts"] == 1
    assert gate.unpriced_model is None


@pytest.mark.parametrize("reported", [True, False], ids=["reported", "unknown"])
async def test_retry_usage_belongs_to_the_logical_response(monkeypatch, no_backoff, reported):
    failed_usage = {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.1} if reported else None
    replies = iter([_reported_error(529, failed_usage), _priced_response()])

    async def complete(**kwargs):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    response = await LitellmModel("openai/gpt-4o-mini", max_retries=2).complete([])
    assert response.usage == {
        "prompt_tokens": 30 if reported else 20,
        "completion_tokens": 6 if reported else 4,
        "total_tokens": 36 if reported else 24,
        "cost_usd": pytest.approx(0.4 if reported else 0.3),
    }
    assert [a["outcome"] for a in response.attempt_usage] == ["failed", "success"]
    assert response.attempt_usage[0]["usage"] == (
        {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12, "cost_usd": 0.1}
        if reported else {}
    )


@pytest.mark.parametrize("terminal", ["exhausted", "nonretryable", "overflow"])
async def test_terminal_error_carries_all_attempt_usage(monkeypatch, no_backoff, terminal):
    from garuda.model.protocol import ContextOverflowError

    final = (_reported_error(529 if terminal == "exhausted" else 400,
                             {"completion_tokens": 3}) if terminal != "overflow" else
             litellm.ContextWindowExceededError("large", model="m", llm_provider="p"))
    replies = iter([_reported_error(529, {"prompt_tokens": 10, "cost": 0.1}), final])

    async def complete(**kwargs):
        raise next(replies)

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    expected_type = ContextOverflowError if terminal == "overflow" else _StatusExc
    with pytest.raises(expected_type) as raised:
        await LitellmModel("openai/gpt-4o-mini", max_retries=2).complete([])
    assert raised.value.usage == {
        "prompt_tokens": 10, "cost_usd": 0.1,
        **({"completion_tokens": 3} if terminal != "overflow" else {}),
    }
    assert len(raised.value.attempt_usage) == 2
    assert all(a["outcome"] == "failed" for a in raised.value.attempt_usage)
    if terminal != "overflow":
        assert raised.value is final


@pytest.mark.parametrize("first_error,final_status,reported,rejected", [
    pytest.param(litellm.InternalServerError, 429, False, False, id="500-then-429"),
    pytest.param(litellm.ServiceUnavailableError, 429, False, False, id="503-then-429"),
    pytest.param(litellm.Timeout, 429, False, False, id="408-then-429"),
    pytest.param(litellm.APIConnectionError, 429, False, False, id="connection-then-429"),
    pytest.param(litellm.RateLimitError, 429, False, True, id="429-then-429"),
    pytest.param(None, "overflow", False, True, id="overflow-alone"),
    pytest.param(litellm.InternalServerError, "overflow", False, False, id="500-then-overflow"),
    pytest.param(litellm.RateLimitError, "overflow", False, True, id="429-then-overflow"),
    pytest.param(litellm.InternalServerError, 400, False, False, id="500-then-400"),
    pytest.param(litellm.InternalServerError, 429, True, False, id="reported-usage"),
])
async def test_retry_failure_spend_settlement(
    monkeypatch, no_backoff, first_error, final_status, reported, rejected,
):
    from garuda.core.events import EventStore
    from garuda.core.spend import SpendGate, SpendLimitExceeded
    from garuda.model import accounting
    from garuda.model.protocol import ContextOverflowError

    errors = []
    if first_error is not None:
        first = first_error("failed", llm_provider="p", model="m")
        if reported:
            first.usage = {"prompt_tokens": 12, "cost_usd": 0.1}
        errors.append(first)
    final = (litellm.ContextWindowExceededError("large", llm_provider="p", model="m")
             if final_status == "overflow" else _reported_error(final_status))
    errors.append(final)
    replies = iter(errors)
    calls = 0

    async def complete(**kwargs):
        nonlocal calls
        calls += 1
        raise next(replies)

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=2)
    gate = SpendGate(max_cost_usd=1.0)
    estimate = accounting.estimate_tokens([], 50)
    token = accounting.bind(EventStore(session_id="retry-spend"), gate)
    try:
        expected = ContextOverflowError if final_status == "overflow" else type(final)
        with pytest.raises(expected):
            await accounting.complete(model, [], purpose="summary", max_tokens=50)
    finally:
        accounting.reset(token)
    assert calls == len(errors)
    assert gate.settled_tokens == (12 if reported else 0 if rejected else estimate)
    assert gate.settled_cost_usd == (0.1 if reported else 0)
    assert gate.failed_without_usage == int(rejected)
    assert gate.unknown_outcome_calls == gate.estimated_token_calls == gate.cost_unknown_calls == int(
        not rejected and not reported)
    assert gate.reserved_tokens == gate.reserved_calls == 0
    if not rejected and not reported:
        with pytest.raises(SpendLimitExceeded) as refused:
            await gate.admit("summary", estimate_tokens=50)
        assert refused.value.cause == "cost_unknown"
    else:
        await gate.admit("summary", estimate_tokens=50)


@pytest.mark.parametrize("fallback", ["success", "failure", "direct"])
async def test_stream_snapshots_and_failed_establishment_count_once(monkeypatch, no_backoff, fallback):
    calls = []

    async def chunks():
        for completion, cost in [(1, 0.1), (3, 0.2), (3, 0.2)]:
            yield litellm.ModelResponse(
                stream=True, choices=[],
                usage={"prompt_tokens": 10, "completion_tokens": completion,
                       "total_tokens": 10 + completion, "cost": cost},
            )
        raise _reported_error(400, {"prompt_tokens": 10, "completion_tokens": 3,
                                    "total_tokens": 13, "cost": 0.2})

    async def complete(**kwargs):
        calls.append(bool(kwargs.get("stream")))
        if len(calls) == 1:
            raise _reported_error(529, {"prompt_tokens": 5, "completion_tokens": 1, "cost": 0.05})
        if kwargs.get("stream"):
            return chunks()
        if fallback == "failure":
            raise _reported_error(400)  # fallback consumption is unknown
        return _priced_response()

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=2)
    if fallback == "success":
        value = await model.complete_streaming([])
        assert value.content == "done"
        assert value.usage == {"prompt_tokens": 35, "completion_tokens": 8, "total_tokens": 43,
                               "cost_usd": pytest.approx(0.55)}
        assert [a["outcome"] for a in value.attempt_usage] == ["failed", "failed", "success"]
    else:
        with pytest.raises(_StatusExc) as raised:
            if fallback == "direct":
                _ = [delta async for delta in model.stream([])]
            else:
                await model.complete_streaming([])
        value = raised.value
        assert value.usage == {"prompt_tokens": 15, "completion_tokens": 4, "total_tokens": 19,
                               "cost_usd": pytest.approx(0.25)}
        assert all(a["outcome"] == "failed" for a in value.attempt_usage)
        assert len(value.attempt_usage) == (2 if fallback == "direct" else 3)
    assert calls == ([True, True] if fallback == "direct" else [True, True, False])


@pytest.mark.parametrize("received_chunk", [False, True], ids=["before-chunk", "after-role-only-chunk"])
async def test_stream_rejection_evidence_survives_untranslated_chunk(monkeypatch, received_chunk):
    async def chunks():
        if received_chunk:
            # A provider chunk can arrive without producing a StreamDelta.
            yield litellm.ModelResponse(
                stream=True, choices=[{"delta": {"role": "assistant"}, "finish_reason": None}],
            )
        raise _StatusExc(400)

    calls = []

    async def complete(**kwargs):
        calls.append(bool(kwargs.get("stream")))
        if kwargs.get("stream"):
            return chunks()
        raise _StatusExc(400)

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    with pytest.raises(_StatusExc) as raised:
        await LitellmModel("openai/gpt-4o-mini", max_retries=0).complete_streaming([])

    assert calls == [True, False]
    assert raised.value.usage == {}
    assert [a.get("rejected") for a in raised.value.attempt_usage] == [not received_chunk, True]


@pytest.mark.parametrize("raw, expected", [
    ({"usage": {"completion_tokens": 2}}, {"completion_tokens": 2}),
    ({"usage": litellm.Usage(completion_tokens=2)}, {"completion_tokens": 2}),
    ({"usage": {"prompt_tokens": None}}, {}),
    ({"usage": {"prompt_tokens_details": {"cached_tokens": 0}, "cache_creation_input_tokens": 0}},
     {"cache_read_tokens": 0, "cache_creation_tokens": 0}),
    ({"usage": {"prompt_tokens": 0, "completion_tokens": 0}},
     {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
    ({"_hidden_params": {"response_cost": 0.25}}, {"cost_usd": 0.25}),
    ({"usage": {"cost": True, "prompt_tokens": -1, "completion_tokens": True}}, {}),
    ({"usage": {"cost": float("inf")}}, {}),
])
def test_usage_extraction_keeps_missing_fields_unknown(raw, expected):
    assert lm._extract_usage(raw) == expected


async def test_response_parse_failure_retains_provider_usage(monkeypatch):
    from types import SimpleNamespace

    async def complete(**kwargs):
        return SimpleNamespace(choices=[], usage=litellm.Usage(
            prompt_tokens=10, completion_tokens=2, total_tokens=12, cost=0.1))

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    with pytest.raises(IndexError) as raised:
        await LitellmModel("openai/gpt-4o-mini").complete([])
    assert raised.value.usage == {
        "prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12, "cost_usd": 0.1,
    }
    assert raised.value.attempt_usage == [{"usage": raised.value.usage, "outcome": "failed"}]


async def test_reused_transport_error_does_not_reconsume_its_accounting(monkeypatch, no_backoff):
    error = _reported_error(529, {"prompt_tokens": 10, "cost": 0.1})

    async def complete(**kwargs):
        raise error

    monkeypatch.setattr(lm.litellm, "acompletion", complete)
    with pytest.raises(_StatusExc) as raised:
        await LitellmModel("openai/gpt-4o-mini", max_retries=3).complete([])
    assert raised.value.usage == {"prompt_tokens": 30, "cost_usd": pytest.approx(0.3)}
    assert len(raised.value.attempt_usage) == 3


_STUB_USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15, "cost": 0.000123}


@pytest.fixture
def cost_reporting_provider():
    """An OpenAI-compatible endpoint that reports the billed cost in ``usage.cost``."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            base = {"id": "x", "created": 0, "model": "stub"}
            if request.get("stream"):
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                chunk = {**base, "object": "chat.completion.chunk"}
                for data in (
                    {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hi"},
                                           "finish_reason": None}]},
                    {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {**chunk, "choices": [], "usage": _STUB_USAGE},
                ):
                    self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
                return
            body = json.dumps({**base, "object": "chat.completion", "usage": _STUB_USAGE, "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("name", ["openai/stub", "openrouter/stub"])
async def test_streamed_call_keeps_provider_reported_cost(cost_reporting_provider, name):
    """LiteLLM rebuilds a stream's final usage from token counts; the billed cost
    must survive so a dollar cap behaves the same in a terminal (streaming) and not."""
    from garuda.core.spend import SpendGate
    from garuda.model import accounting

    model = LitellmModel(name, api_key="not-a-key", api_base=cost_reporting_provider, max_retries=1)
    messages = [Message(role=Role.USER, content="hi")]
    complete = await model.complete(messages, max_tokens=5)
    streamed = await model.complete_streaming(messages, max_tokens=5)

    assert streamed.usage["cost_usd"] == pytest.approx(0.000123) == complete.usage["cost_usd"]
    assert [attempt["usage"].get("cost_usd") for attempt in streamed.attempt_usage] == [
        pytest.approx(0.000123)]

    gate = SpendGate(max_cost_usd=1.0)
    await accounting.settle(gate, await gate.admit("main", estimate_tokens=20), response=streamed)
    assert gate.cost_unknown_calls == 0
    assert gate.settled_cost_usd == pytest.approx(0.000123)
    await gate.admit("main", estimate_tokens=20)
