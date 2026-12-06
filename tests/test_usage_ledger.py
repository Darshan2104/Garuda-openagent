"""The idempotent usage ledger and native accounting (#168, plan task E.1)."""

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from garuda.core.events import EventStore, EventType
from garuda.core.metrics import aggregate_model_metrics
from garuda.core.sessions import SessionStore
from garuda.model import accounting
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.observability import usage
from garuda.observability.ledger import Ledger, LedgerRefused, totals
from garuda.types import Message, Role

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_790_000_000.0  # 2026-09-21 in UTC


def call(key, **fields):
    return {"kind": "native_model_call", "key": key, "time": NOW, "session_id": "s1",
            "input_tokens": 10, "output_tokens": 5, "total_tokens": 15, **fields}


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "usage")


# --- the writer ---------------------------------------------------------------------------


@pytest.mark.parametrize("record", [
    call("k", task="fix the login bug"),  # task text has no field
    call("k", prompt="..."), call("k", output="..."), call("k", path="/etc/passwd"),
    call("k", model="/etc/passwd"), call("k", model="a b"), call("k", model="../x"),
    call("k", account_name="me@example.com"), call("k", input_tokens=-1),
    call("k", cost_usd="free"), call("k", input_tokens=True),
    {**call("k"), "kind": "mystery"}, {"kind": "native_model_call", "key": "k"},
])
def test_the_writer_refuses_anything_outside_the_schema(ledger, record):
    with pytest.raises(LedgerRefused):
        ledger.append(record)
    assert ledger.files() == []


def test_the_same_key_is_written_once_however_often_it_is_presented(ledger):
    assert ledger.append(call("native:s1:0")) is True
    assert ledger.append(call("native:s1:0")) is False
    assert ledger.append_many([call("native:s1:0"), call("native:s1:1")]) == 1
    assert len(list(ledger.records())) == 2
    # a different instance (another process, after a restart) sees the same keys
    assert Ledger(ledger.root).append(call("native:s1:1")) is False


def test_records_land_in_the_month_they_happened(ledger):
    september, october = 1_789_000_000.0, 1_791_000_000.0
    ledger.append(call("a", time=september))
    ledger.append(call("b", time=october))
    assert [p.name for p in ledger.files()] == ["2026-09.jsonl", "2026-10.jsonl"]


def test_a_torn_last_line_is_fenced_off_and_never_read_as_a_record(ledger):
    ledger.append(call("a"))
    path = ledger.files()[0]
    with path.open("ab") as handle:
        handle.write(b'{"kind": "native_model_call", "key": "tor')  # a crash mid-write
    assert ledger.append(call("b")) is True
    keys = {r["key"] for r in Ledger(ledger.root).records()}
    assert keys == {"a", "b"} and ledger.malformed_lines() == 1


def test_storage_is_owner_only(ledger):
    ledger.append(call("a"))
    assert oct(ledger.root.stat().st_mode & 0o777) == "0o700"
    assert oct(ledger.files()[0].stat().st_mode & 0o777) == "0o600"


WRITER = """
import sys
from garuda.observability.ledger import Ledger
root, name, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
ledger = Ledger(root)
for i in range(count):
    ledger.append({"kind": "native_model_call", "key": f"{name}:{i}", "time": 1790000000.0,
                   "session_id": name, "input_tokens": 1, "output_tokens": 1})
    ledger.append({"kind": "native_model_call", "key": f"shared:{i}", "time": 1790000000.0,
                   "session_id": "shared", "input_tokens": 1, "output_tokens": 1})
"""


def test_writers_in_separate_processes_never_interleave_or_double_count(tmp_path):
    root = tmp_path / "usage"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(WRITER), str(root),
                               f"w{i}", "40"], env=env, stderr=subprocess.PIPE, text=True)
             for i in range(4)]
    for proc in procs:
        assert proc.wait(timeout=120) == 0, proc.stderr.read()
    ledger = Ledger(root)
    lines = ledger.files()[0].read_text().splitlines()
    assert all(json.loads(line) for line in lines)  # every line whole
    assert len(lines) == 4 * 40 + 40  # four private streams and one shared stream written once
    assert ledger.malformed_lines() == 0


def test_pruning_drops_old_months_only_and_session_cleanup_never_touches_it(ledger, tmp_path):
    old, recent = 1_700_000_000.0, 1_790_000_000.0  # Nov 2023, Sep 2026
    ledger.append(call("old", time=old))
    ledger.append(call("recent", time=recent))
    assert ledger.prune(keep_months=13, now=recent) == ["2023-11.jsonl"]
    assert [r["key"] for r in ledger.records()] == ["recent"]
    before = totals(list(ledger.records()))
    store = SessionStore(tmp_path / "sessions")
    store.begin("s1", task="t", model="m", agent="a", workspace=str(tmp_path))
    import shutil
    shutil.rmtree(store.session_dir("s1"))  # what pruning sessions does
    assert totals(list(ledger.records())) == before


# --- native accounting --------------------------------------------------------------------------


def _response(content="ok", prompt=100, completion=20, cost=None):
    usage_ = {"prompt_tokens": prompt, "completion_tokens": completion,
              "total_tokens": prompt + completion}
    if cost is not None:
        usage_["cost_usd"] = cost
    return ModelResponse(content=content, tool_calls=[], usage=usage_)


def _by_purpose(ledger_records):
    out = {}
    for record in ledger_records:
        bucket = out.setdefault(record.get("call_purpose") or "unknown",
                                {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                 "total_tokens": 0, "cost_unknown_calls": 0, "cost_usd": 0.0})
        bucket["calls"] += record.get("calls", 1)
        bucket["prompt_tokens"] += record.get("input_tokens") or 0
        bucket["completion_tokens"] += record.get("output_tokens") or 0
        bucket["total_tokens"] += record.get("total_tokens") or 0
        if record.get("cost_usd") is None:
            bucket["cost_unknown_calls"] += 1
        else:
            bucket["cost_usd"] = round(bucket["cost_usd"] + record["cost_usd"], 8)
    return out


async def test_auxiliary_calls_are_tagged_and_the_ledger_equals_the_session_metrics(tmp_path):
    from garuda.context.summarizer import summarize_incremental, summarize_three_step

    store = SessionStore(tmp_path / "sessions")
    events = EventStore("11111111-1111-1111-1111-111111111111")
    store.begin(events.session_id, task="t", model="m", agent="a", workspace=str(tmp_path))
    ledger = Ledger(tmp_path / "usage")
    usage.attach(events, store, ledger=ledger)
    messages = [Message(role=Role.USER, content="hello"), Message(role=Role.ASSISTANT, content="hi")]

    model = ScriptModel([_response(cost=0.001), _response(), _response(cost=0.002),
                         _response(cost=0.003)])
    token = accounting.bind(events)
    try:
        await summarize_three_step(model, messages, "task")  # three calls
        await summarize_incremental(model, "", messages, "task")  # one more
    finally:
        accounting.reset(token)
    events.append(EventType.MODEL_RESPONSE, {
        "turn": 1, "content": "x", "tool_calls": [], "usage": {
            "prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        "model_binding_role": "reasoning", "call_purpose": "controller", "duration_ms": 5.0})

    metrics = aggregate_model_metrics(events.get_all())["by_call_purpose"]
    assert metrics["summarizer"]["calls"] == 4  # the backlog item: they were invisible
    assert _by_purpose(ledger.records()) == {
        k: {kk: vv for kk, vv in v.items() if kk != "duration_ms"} for k, v in metrics.items()}
    assert {r["origin"] for r in ledger.records()} == {"run"}


async def test_a_full_run_is_recorded_once_per_call(tmp_path):
    from garuda.core.loop import DefaultAgent
    from garuda.tools import tools_for_names
    from garuda.types import AgentConfig, ToolCall
    from garuda.workspace.local import LocalEnvironment

    store = SessionStore(tmp_path / "sessions")
    events = EventStore("22222222-2222-2222-2222-222222222222")
    store.begin(events.session_id, task="t", model="m", agent="a", workspace=str(tmp_path))
    ledger = Ledger(tmp_path / "usage")
    usage.attach(events, store, ledger=ledger)
    done = ModelResponse(content=None, tool_calls=[ToolCall(
        id="d", name="task_complete",
        arguments={"summary": "A fully detailed completion summary of the work done."})],
        usage={"prompt_tokens": 40, "completion_tokens": 8, "total_tokens": 48, "cost_usd": 0.01})
    result = await DefaultAgent().run(
        task="t", model=ScriptModel([done]), env=LocalEnvironment(workspace_root=tmp_path),
        tools=tools_for_names(["task_complete"]), config=AgentConfig(enable_verifier=False,
                                                                     max_turns=3),
        events=events)
    assert result.success
    records = list(ledger.records())
    assert len(records) == 1 and records[0]["input_tokens"] == 40 and records[0]["cost_usd"] == 0.01
    metrics = aggregate_model_metrics(events.get_all())
    assert totals(records)["native_calls"] == sum(
        v["calls"] for v in metrics["by_call_purpose"].values())
    assert totals(records)["total_tokens"] == sum(
        v["total_tokens"] for v in metrics["by_call_purpose"].values())


def test_unknown_cost_is_never_zero_filled(ledger):
    ledger.append(call("a", cost_usd=0.5))
    ledger.append(call("b"))  # an unpriced call
    summary = totals(list(ledger.records()))
    assert summary["cost_usd"] == 0.5 and summary["cost_unknown_records"] == 1


def test_a_subagents_calls_are_recorded_under_the_root_task(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    parent = EventStore("33333333-3333-3333-3333-333333333333")
    child = EventStore("44444444-4444-4444-4444-444444444444")
    for s in (parent, child):
        store.begin(s.session_id, task="t", model="m", agent="a", workspace=str(tmp_path))
    ledger = Ledger(tmp_path / "usage")
    usage.attach(parent, store, ledger=ledger)
    from garuda.core.subagent import persist_child_events

    persist_child_events(parent, child)
    for s in (parent, child):
        s.append(EventType.MODEL_RESPONSE, {"usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                                       "total_tokens": 2}, "call_purpose": "controller"})
    by_session = {r["session_id"]: r for r in ledger.records()}
    assert by_session[parent.session_id]["origin"] == "run"
    assert by_session[child.session_id]["origin"] == "subagent"
    assert {r["root_id"] for r in by_session.values()} == {parent.session_id}


def test_reconcile_completes_a_crashed_sessions_accounting_exactly_once(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sid = "55555555-5555-5555-5555-555555555555"
    store.begin(sid, task="t", model="m", agent="a", workspace=str(tmp_path))
    events = EventStore(sid, persist_path=store.events_path(sid))  # no ledger observer: it crashed
    for i in range(3):
        events.append(EventType.MODEL_RESPONSE, {"usage": {"prompt_tokens": 10 + i,
                                                           "completion_tokens": 1, "total_tokens": 11 + i},
                                                 "call_purpose": "controller"})
    ledger = Ledger(tmp_path / "usage")
    assert usage.reconcile(store, sid, ledger=ledger) == 3
    assert usage.reconcile(store, sid, ledger=ledger) == 0
    assert totals(list(ledger.records()))["input_tokens"] == 10 + 11 + 12


def test_a_fallback_is_recorded_once_and_is_not_a_call(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sid = "66666666-6666-6666-6666-666666666666"
    store.begin(sid, task="t", model="m", agent="a", workspace=str(tmp_path))
    store.update_meta(sid, {"role": {"name": "reviewer", "fallback": {
        "primary": {"harness": "claude"}, "taken": {"harness": "codex", "index": 1},
        "skipped": [{"harness": "claude", "reason": "harness.logged_out"}]}}})
    ledger = Ledger(tmp_path / "usage")
    assert usage.record_fallback_start(store, sid, ledger=ledger) is True
    assert usage.record_fallback_start(store, sid, ledger=ledger) is False
    (record,) = ledger.records()
    assert (record["kind"], record["from_harness"], record["to_harness"], record["reason"]) == (
        "fallback_start", "claude", "codex", "harness.logged_out")
    assert totals([record])["native_calls"] == 0 and totals([record])["fallback_starts"] == 1
    # a session that started on its primary records nothing
    store.update_meta(sid, {"role": {"name": "reviewer", "fallback": {"taken": {"index": 0}}}})
    assert usage.record_fallback_start(store, "66666666-6666-6666-6666-666666666666",
                                       ledger=Ledger(tmp_path / "other")) is False


def test_the_clock_is_not_a_source_of_records(ledger):
    # a record without a time is refused rather than stamped with "now"
    with pytest.raises(LedgerRefused):
        ledger.append({"kind": "native_model_call", "key": "x"})
    assert time.time() > NOW


def test_the_role_comes_from_the_shape_the_role_plan_really_records(tmp_path):
    from garuda.runtime.roles import RolePlan

    store = SessionStore(tmp_path / "sessions")
    sid = "77777777-7777-7777-7777-777777777777"
    store.begin(sid, task="t", model="m", agent="a", workspace=str(tmp_path))
    store.update_meta(sid, {"role": RolePlan(role="reviewer", runtime_id="native",
                                             kind="native").record()})
    events = EventStore(sid)
    ledger = Ledger(tmp_path / "usage")
    usage.attach(events, store, ledger=ledger)
    events.append(EventType.MODEL_RESPONSE, {"usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                                       "total_tokens": 2}, "call_purpose": "controller"})
    (record,) = ledger.records()
    assert record["role"] == "reviewer"


@pytest.mark.parametrize("boundary", ["loop", "auxiliary"])
@pytest.mark.parametrize("reported", [True, False], ids=["partial-cost", "unknown"])
@pytest.mark.parametrize("succeeds", [True, False], ids=["success", "failure"])
async def test_retry_call_is_one_persisted_accounting_event(
    tmp_path, monkeypatch, boundary, reported, succeeds
):
    import httpx
    import litellm

    from garuda.core.loop import DefaultAgent
    from garuda.model.litellm_model import LitellmModel
    from garuda.types import AgentConfig
    from garuda.workspace.local import LocalEnvironment

    store = SessionStore(tmp_path / "sessions")
    events = EventStore("55555555-5555-5555-5555-555555555555", call_purpose="controller")
    store.begin(events.session_id, task="t", model="m", agent="a", workspace=str(tmp_path))
    events.attach_persistence(store.events_path(events.session_id))
    ledger = Ledger(tmp_path / "usage")
    usage.attach(events, store, ledger=ledger)
    calls = 0

    async def provider(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 2 and succeeds:
            return litellm.ModelResponse(
                choices=[{"message": {"role": "assistant", "content": "done"}, "finish_reason": "length"}],
                usage={"prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24, "cost": 0.3},
            )
        status = 529 if calls == 1 else 400
        exc = litellm.APIError(message="failure", status_code=status, llm_provider="openai", model="m")
        # The retry has a known invoice; the terminal failed attempt is unreported.
        data = {"usage": {"prompt_tokens": 10, "cost": 0.1,
                          "prompt_tokens_details": {"cached_tokens": 4}}} if calls == 1 and reported else {}
        exc.response = httpx.Response(status, json=data)
        raise exc

    async def no_sleep(_):
        pass

    monkeypatch.setattr(litellm, "acompletion", provider)
    monkeypatch.setattr("garuda.model.litellm_model.asyncio.sleep", no_sleep)
    model = LitellmModel("openai/gpt-4o-mini", max_retries=2)
    if boundary == "loop":
        result = await DefaultAgent().run(
            task="t", model=model, env=LocalEnvironment(workspace_root=tmp_path), tools=[],
            config=AgentConfig(enable_verifier=False), events=events,
        )
        assert result.success is succeeds
        assert result.metadata["usage"].get("cost_usd", 0) == pytest.approx(
            (0.1 if reported else 0) + (0.3 if succeeds else 0)
        )
    else:
        token = accounting.bind(events)
        try:
            if succeeds:
                await accounting.complete(model, [], purpose="summarizer")
            else:
                with pytest.raises(litellm.APIError):
                    await accounting.complete(model, [], purpose="summarizer")
        finally:
            accounting.reset(token)
    assert calls == 2
    responses = [e for e in events.get_all() if e["type"] in ("model_response", "model_call_failed")
                 and not e["payload"].get("truncated")]
    assert len(responses) == 1
    assert responses[0]["type"] == ("model_response" if succeeds else "model_call_failed")
    payload = responses[0]["payload"]
    assert payload.get("outcome") == (None if succeeds else "failed")
    assert len(payload["attempt_usage"]) == 2
    assert "completion_tokens" in payload["usage_unknown"]
    incomplete_cost = not reported or not succeeds
    assert ("cost_usd" in payload["usage_unknown"]) is incomplete_cost
    expected_prompt = (10 if reported else 0) + (20 if succeeds else 0)
    expected_cost = (0.1 if reported else 0) + (0.3 if succeeds else 0)
    records = list(ledger.records())
    assert len(records) == 1
    row = records[0]
    assert row.get("input_tokens") == (expected_prompt if reported or succeeds else None)
    assert row.get("cost_usd") == (pytest.approx(expected_cost) if reported or succeeds else None)
    assert row["usage_unknown"] == payload["usage_unknown"]
    assert row["cache_tokens"] == (4 if reported else None)
    assert row.get("outcome") == payload.get("outcome")
    purpose = "controller" if boundary == "loop" else "summarizer"
    metrics = aggregate_model_metrics(events.get_all())["by_call_purpose"][purpose]
    assert metrics["calls"] == 1
    assert metrics["prompt_tokens"] == expected_prompt
    assert metrics["cost_usd"] == pytest.approx(expected_cost)
    assert metrics["cost_unknown_calls"] == int(incomplete_cost)
    assert metrics["usage_unknown_calls"]["completion_tokens"] == 1
    summary = totals(records)
    assert summary["native_calls"] == 1
    assert summary["cost_usd"] == metrics["cost_usd"]
    assert summary["cost_unknown_records"] == int(incomplete_cost)
    assert summary["usage_unknown_records"]["completion_tokens"] == 1
    assert usage.reconcile(store, events.session_id, ledger=ledger) == 0
    assert usage.reconcile(store, events.session_id, ledger=ledger) == 0

    from garuda.core import conversation, usage_stats

    stats = usage_stats.stats(records, "24h", records[0]["time"] + 1)
    assert stats["measures"]["cost"]["known_usd"] == (
        pytest.approx(expected_cost) if reported or succeeds else None
    )
    expected_state = "partial" if incomplete_cost and (reported or succeeds) else (
        "unknown" if incomplete_cost else "known")
    assert stats["measures"]["cost"]["state"] == expected_state
    assert stats["coverage"]["native_calls_with_unknown_cost"] == int(incomplete_cost)
    used = conversation.conversation(store, events.session_id, ledger=ledger)["models_used"]
    assert used["rows"][0]["cost_usd"] == pytest.approx(expected_cost)
    assert used["rows"][0]["cost_unknown"] == int(incomplete_cost)


async def test_cancelled_auxiliary_retry_reaches_the_persisted_ledger_once(tmp_path, ledger):
    from garuda.core.spend import SpendGate
    from garuda.model.usage import attach_usage

    store = SessionStore(tmp_path / "sessions")
    events = EventStore()
    events.attach_persistence(store.begin(events.session_id, task="t", model="m", agent="a",
                                          workspace=str(tmp_path)))
    usage.attach(events, store, ledger=ledger)
    started = asyncio.Event()
    reported = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "cost_usd": 0.01}

    class InterruptedModel(ScriptModel):
        async def complete(self, *args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                attach_usage(exc, [{"outcome": "failed", "usage": reported},
                                   {"outcome": "interrupted", "usage": {}}])
                raise

    gate = SpendGate(max_tokens=10_000)
    token = accounting.bind(events, gate)
    try:
        work = asyncio.create_task(accounting.complete(InterruptedModel([]), [],
                                                        max_tokens=50, purpose="summarizer"))
        await asyncio.wait_for(started.wait(), 5)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
    finally:
        accounting.reset(token)

    assert gate.snapshot()["settled_cost_usd"] == 0.01
    assert gate.snapshot()["reserved_tokens"] == 0
    [event] = events.get_all()
    assert event["type"] == EventType.MODEL_CALL_FAILED.value
    assert event["payload"]["usage"] == reported
    assert [entry["outcome"] for entry in event["payload"]["attempt_usage"]] == ["failed", "interrupted"]
    [row] = ledger.records()
    assert (row["call_purpose"], row["outcome"], row["total_tokens"], row["cost_usd"]) == (
        "summarizer", "interrupted", 120, 0.01)
    assert "cost_usd" in row["usage_unknown"]
    assert usage.reconcile(store, events.session_id, ledger=ledger) == 0
    assert list(ledger.records()) == [row]


async def test_interrupted_stream_records_usage_as_a_lower_bound(tmp_path, ledger):
    from garuda.core import conversation, usage_stats
    from garuda.core.loop import DefaultAgent
    from garuda.model.protocol import StreamDelta
    from garuda.model.script_model import ScriptedStream
    from garuda.types import AgentConfig
    from garuda.workspace.local import LocalEnvironment

    store = SessionStore(tmp_path / "sessions")
    events = EventStore(call_purpose="controller")
    store.begin(events.session_id, task="t", model="m", agent="a", workspace=str(tmp_path))
    events.attach_persistence(store.events_path(events.session_id))
    usage.attach(events, store, ledger=ledger)
    partial = {"prompt_tokens": 40, "completion_tokens": 1, "total_tokens": 41,
               "cost_usd": 0.002}
    stream = ScriptedStream([StreamDelta(usage=partial), asyncio.CancelledError()])

    with pytest.raises(asyncio.CancelledError):
        await DefaultAgent().run(
            task="t", model=ScriptModel([stream]), env=LocalEnvironment(workspace_root=tmp_path),
            tools=[], config=AgentConfig(enable_verifier=False), events=events,
            model_delta_consumer=lambda delta: None,
        )

    [row] = ledger.records()
    assert row["outcome"] == "interrupted"
    assert row.get("usage_unknown") == ["completion_tokens", "cost_usd", "total_tokens"]
    assert (row["input_tokens"], row["output_tokens"], row["total_tokens"], row["cost_usd"]) == (
        40, 1, 41, 0.002)
    assert usage.reconcile(store, events.session_id, ledger=ledger) == 0
    records = list(ledger.records())
    summary = totals(records)
    assert summary["native_calls"] == summary["cost_unknown_records"] == 1
    assert summary["cost_usd"] == 0.002
    stats = usage_stats.stats(records, "24h", row["time"] + 1)
    assert stats["measures"]["cost"] == {
        "state": "partial", "known_usd": 0.002, "unpriced_records": 1}
    assert stats["coverage"]["native_calls_with_unknown_cost"] == 1
    used = conversation.conversation(store, events.session_id, ledger=ledger)["models_used"]
    [model] = used["rows"]
    assert model["calls"] == model["cost_unknown"] == 1
    assert model["cost_usd"] == 0.002


def test_totals_count_every_call_a_native_record_stands_for():
    """A collection attempt of three model calls is three calls, as the metrics count it."""
    event = {"type": "collection", "session_id": "s1",
             "timestamp": "2026-12-01T00:00:00+00:00",
             "payload": {"attempt_metrics": [{
                 "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost_usd": 0.01},
                 "model": "m1", "model_binding_role": "collection",
                 "call_purpose": "collector", "model_calls": 3, "elapsed_ms": 5}]}}
    records = usage.native_records(event, 0, {"root_id": "s1", "origin": "run"})
    metrics = aggregate_model_metrics([event])
    assert totals(records)["native_calls"] == 3
    assert totals(records)["native_calls"] == metrics["by_call_purpose"]["collector"]["calls"]


def _native_run_kwargs(tmp_path, store, calls=2):
    from garuda.core.loop import DefaultAgent
    from garuda.core.permissions import PermissionEngine
    from garuda.tools import tools_for_names
    from garuda.types import AgentConfig, ToolCall

    responses = [ModelResponse(content=None, tool_calls=[ToolCall(id=str(n), name="bash", arguments={
                     "command": "true"})], usage={"prompt_tokens": 10 + n, "completion_tokens": 1,
                                                  "total_tokens": 11 + n}) for n in range(calls - 1)]
    responses.append(ModelResponse(content=None, tool_calls=[ToolCall(
        id="done", name="task_complete", arguments={"summary": "done"})],
        usage={"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}))
    return dict(model=ScriptModel(responses), agent=DefaultAgent(),
                tools=tools_for_names(["bash", "task_complete"]),
                config=AgentConfig(max_turns=5, enable_verifier=False, permission_mode="yolo"),
                permissions=PermissionEngine(mode="yolo"), workspace=str(tmp_path / "ws"),
                store=store)


def _logged_calls(store, sid):
    lines = store.events_path(sid).read_text(encoding="utf-8").splitlines()
    return sum(1 for line in lines if json.loads(line).get("type") == "model_response")


def _ledger_rows(sid):
    return [r for r in Ledger().records() if r.get("session_id") == sid]


async def test_a_run_whose_ledger_observer_could_not_write_loses_no_records(tmp_path, monkeypatch):
    """`reconcile` had no caller: a call the observer could not record was lost for good.
    The run's end now settles the ledger from the persisted log, once per call."""
    from garuda.interfaces.runner import run_agent_task

    (tmp_path / "ws").mkdir()
    store = SessionStore(tmp_path / "sessions")

    def unwritable(self, event, events):
        raise OSError("ledger unavailable")

    monkeypatch.setattr(usage.NativeUsageObserver, "__call__", unwritable)
    events = EventStore(session_id="lost-calls")
    result = await run_agent_task(task="t", events=events, **_native_run_kwargs(tmp_path, store))
    assert result.success
    calls = _logged_calls(store, "lost-calls")
    assert calls == 2
    rows = _ledger_rows("lost-calls")
    assert len(rows) == calls and len({r["key"] for r in rows}) == calls
    assert sum(r["input_tokens"] for r in rows) == 10 + 5
    assert usage.reconcile(store, "lost-calls") == 0


async def test_settling_a_run_the_observer_recorded_adds_nothing(tmp_path):
    """The observer's keys and the log's line numbers agree, so the end-of-run settle never
    writes a call twice."""
    from garuda.interfaces.runner import run_agent_task

    (tmp_path / "ws").mkdir()
    store = SessionStore(tmp_path / "sessions")
    result = await run_agent_task(task="t", events=EventStore(session_id="observed"),
                                  **_native_run_kwargs(tmp_path, store, calls=3))
    assert result.success
    rows = _ledger_rows("observed")
    assert len(rows) == _logged_calls(store, "observed") == 3
    assert usage.reconcile(store, "observed") == 0


async def test_a_resume_settles_the_ledger_of_the_run_that_crashed(tmp_path, monkeypatch):
    """A run that died before its end (simulated: neither the observer nor the end-of-run
    settle wrote) has its calls recorded when a resume recovers it."""
    from garuda.interfaces.runner import run_agent_task

    (tmp_path / "ws").mkdir()
    store = SessionStore(tmp_path / "sessions")
    with monkeypatch.context() as crash:
        crash.setattr(usage.NativeUsageObserver, "__call__", lambda self, event, events: None)
        crash.setattr(usage, "settle", lambda *args, **kwargs: None)
        await run_agent_task(task="t", events=EventStore(session_id="crashed"),
                             **_native_run_kwargs(tmp_path, store))
    assert _ledger_rows("crashed") == []
    result = await run_agent_task(task="go on", events=EventStore(session_id="resumed"),
                                  resume="crashed", **_native_run_kwargs(tmp_path, store))
    assert result.success
    assert len(_ledger_rows("crashed")) == _logged_calls(store, "crashed") == 2


async def test_a_chat_settles_its_ledger_when_it_is_saved(monkeypatch):
    """`garuda chat` saves its session without the runner, so it settles the ledger itself."""
    from types import SimpleNamespace

    from garuda.interfaces import cli
    from garuda.workspace import evidence

    settled, finished = [], []
    monkeypatch.setattr(usage, "settle", lambda store, sid: settled.append((store, sid)))
    monkeypatch.setattr(evidence, "finish_session_evidence", lambda *_a: {})
    store = SimpleNamespace(finish=lambda sid, result: finished.append(sid))
    session = SimpleNamespace(events=SimpleNamespace(session_id="chat-1"),
                              context=SimpleNamespace(get_messages=lambda: []))
    await cli._persist_chat_session(store, session, None, ".")
    assert finished == ["chat-1"] and settled == [(store, "chat-1")]
