"""The opt-in repeat watch (#1206): unit tests, then the fake agent through ``run_acp_task``."""

from __future__ import annotations

import asyncio

import pytest

from garuda.acp.protocol import AcpRepeatError
from garuda.acp.repeat_watch import MAX_FINGERPRINTS, MAX_LIVE_CALLS, RepeatWatch
from garuda.core.failure_evidence import classify_exception

ERROR = "ls: cannot access '/x': No such file or directory"


def _text(text):
    return [{"type": "content", "content": {"type": "text", "text": text}}]


def _call(i, command="ls /x", *, status="failed", text=ERROR, kind="execute", raw_input=None,
          raw_output=None, description=None, first=True):
    """Feed-ready updates: the ``tool_call`` then its ending ``tool_call_update``."""
    tool_id = f"c{i}"
    if raw_input is None:
        raw_input = {"command": command, "description": description or f"try {i}"}
    start = {"sessionUpdate": "tool_call", "toolCallId": tool_id, "kind": kind,
             "status": "pending", "rawInput": raw_input}
    end = {"sessionUpdate": "tool_call_update", "toolCallId": tool_id, "status": status}
    if text is not None:
        end["content"] = _text(text)
    if raw_output is not None:
        end["rawOutput"] = raw_output
    return [start, end]


def _feed(watch, updates):
    result = None
    for update in updates:
        result = watch.observe(update) or result
    return result


def _repeat(watch, n, start=0, **kwargs):
    """Feed ``n`` calls; the evidence of the first one that trips, else None."""
    for i in range(start, start + n):
        evidence = _feed(watch, _call(i, **kwargs))
        if evidence:
            return evidence
    return None


def test_five_identical_failures_trip_on_the_fifth():
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    evidence = _feed(watch, _call(4))
    assert evidence["count"] == 5 and evidence["kind"] == "execute"
    assert evidence["call"] == "bash(ls /x)" and evidence["tool_call_id"] == "c4"
    assert len(evidence["outcome"]) == 16 and int(evidence["outcome"], 16) >= 0
    assert "No such file" in evidence["error"] and len(evidence["error"]) <= 300


def test_four_do_not_trip():
    assert _repeat(RepeatWatch(), 4) is None


def test_a_tripped_fingerprint_starts_again():
    watch = RepeatWatch(limit=2)
    assert _repeat(watch, 2)["count"] == 2
    assert _repeat(watch, 1, start=10) is None
    assert _repeat(watch, 1, start=11)["count"] == 2


def test_the_same_call_with_a_different_error_each_time_never_trips():
    watch = RepeatWatch()
    for i in range(20):
        assert _feed(watch, _call(i, text=f"{ERROR} {i}")) is None


def test_different_calls_with_the_same_error_never_trip():
    watch = RepeatWatch()
    for i in range(20):
        assert _feed(watch, _call(i, f"ls /x{i}")) is None


def test_a_success_between_failures_resets_the_count():
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    assert _feed(watch, _call(50, status="completed", text="ok")) is None
    assert _repeat(watch, 4, start=100) is None
    assert _repeat(watch, 1, start=200)["count"] == 5


def test_successful_repeats_never_trip():
    watch = RepeatWatch()
    for i in range(20):
        assert _feed(watch, _call(i, status="completed", text="ok")) is None


@pytest.mark.parametrize("command,text", [
    ("sleep 5; ls /x", ERROR),
    ("curl http://example.invalid/x", ERROR),
    ("ps aux", ERROR),
    ("ls /x", "the command timed out"),
])
def test_time_dependent_calls_never_trip(command, text):
    watch = RepeatWatch()
    assert _repeat(watch, 12, command=command, text=text) is None


@pytest.mark.parametrize("kind", ["fetch", "other", "think", "delete", "move", "switch_mode",
                                  "bogus"])
def test_other_kinds_never_trip(kind):
    watch = RepeatWatch()
    assert _repeat(watch, 12, kind=kind, raw_input={"path": "/x"}) is None


def test_no_input_or_an_empty_input_never_trips():
    watch = RepeatWatch()
    for i in range(12):
        updates = _call(i)
        for update in updates:
            update.pop("rawInput", None)
        assert _feed(watch, updates) is None
    assert _repeat(watch, 12, start=100, raw_input={}) is None


def test_no_outcome_never_trips():
    assert _repeat(RepeatWatch(), 12, text=None) is None


def test_a_denied_call_never_counts():
    watch = RepeatWatch(limit=3)
    assert _repeat(watch, 2) is None
    watch.denied("c2")
    assert _feed(watch, _call(2)) is None
    assert _feed(watch, _call(3))["count"] == 3  # the denied one left the count at 2


def test_the_claude_shape_counts():
    watch = RepeatWatch()
    for i in range(5):
        start, end = _call(i)
        full = start["rawInput"]
        start["rawInput"] = {}
        end["rawInput"] = full
        evidence = _feed(watch, [start, end])
    assert evidence["count"] == 5


def test_the_codex_shape_counts_despite_a_changing_duration():
    watch = RepeatWatch()
    evidence = None
    for i in range(5):
        raw_input = {"command": ["bash", "-lc", "ls /x"], "cwd": "/w"}
        raw_output = {"exit_code": 2, "stdout": "", "stderr": ERROR, "duration": {"secs": i}}
        evidence = _feed(watch, _call(i, raw_input=raw_input, raw_output=raw_output, text=None))
    assert evidence["count"] == 5 and "(exit 2)" in evidence["error"]
    assert "bash -lc ls /x" in evidence["call"]


def test_a_different_cwd_is_a_different_call():
    watch = RepeatWatch()
    for i in range(10):
        raw_input = {"command": "ls /x", "cwd": f"/w{i}"}
        assert _feed(watch, _call(i, raw_input=raw_input)) is None


def test_read_calls_count_whole_input_minus_description():
    watch = RepeatWatch()
    evidence = None
    for i in range(5):
        raw_input = {"file_path": "/missing.txt", "description": f"d{i}"}
        evidence = _feed(watch, _call(i, kind="read", raw_input=raw_input,
                                      text="File does not exist."))
    assert evidence["count"] == 5 and evidence["call"].startswith("read_file(")


class _Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.mark.parametrize("launch", [
    {"command": "nohup srv &"},
    {"command": "srv", "run_in_background": True},
    {"command": "srv --port 1 &"},
])
def test_a_detached_launch_opens_a_window_without_counting(launch):
    clock = _Clock()
    watch = RepeatWatch(limit=2, clock=clock)
    _feed(watch, _call(0, raw_input=dict(launch), status="completed", text="started"))
    assert _repeat(watch, 6, start=1) is None  # inside the window
    clock.now += 301
    assert _repeat(watch, 2, start=20)["count"] == 2


def test_the_launching_call_that_fails_is_not_counted():
    clock = _Clock()
    watch = RepeatWatch(limit=2, clock=clock)
    assert _repeat(watch, 4, command="nohup srv &") is None


def test_a_call_is_judged_once():
    watch = RepeatWatch(limit=2)
    updates = _call(0)
    _feed(watch, updates)
    for _ in range(5):
        assert watch.observe(updates[1]) is None  # later terminal updates are ignored
    assert _feed(watch, _call(1))["count"] == 2


def test_malformed_input_is_ignored():
    watch = RepeatWatch()
    for bad in (None, "x", 3, [], {}, {"sessionUpdate": "tool_call"},
                {"sessionUpdate": "tool_call", "toolCallId": 5, "status": "failed"},
                {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "failed",
                 "rawInput": {"command": 7}, "content": 3, "rawOutput": [1]}):
        assert watch.observe(bad) is None


def test_memory_is_bounded():
    watch = RepeatWatch()
    for i in range(5000):
        _feed(watch, _call(i, f"ls /x{i}"))
        watch.observe({"sessionUpdate": "tool_call", "toolCallId": f"open{i}", "kind": "read",
                       "rawInput": {"file_path": f"/{i}"}, "status": "pending"})
        watch.denied(f"d{i}")
    assert len(watch._calls) <= MAX_LIVE_CALLS
    assert len(watch._counts) <= MAX_FINGERPRINTS
    assert len(watch._denied) <= 256


@pytest.mark.parametrize("limit", [1, 0, -3, "5", 2.5, None, True])
def test_a_bad_limit_raises(limit):
    with pytest.raises(ValueError):
        RepeatWatch(limit)


def test_classify_exception_names_the_repeat():
    assert classify_exception(AcpRepeatError("x")) == ("acp.repeated_failure", "agent-runtime")
    assert AcpRepeatError("x", evidence={"count": 5}).evidence == {"count": 5}


def test_the_watch_trips_only_when_it_counts():
    """Planted bug: a watch that never reports must fail the trip scenario."""
    from tests.planted_bugs import Fault, assert_catches

    def scenario(_root):
        assert _repeat(RepeatWatch(), 5) is not None, "repeat watch did not trip"

    fault = Fault("never-trips", lambda mp: mp.setattr(RepeatWatch, "observe", lambda *_a: None),
                  "repeat watch did not trip")
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as root:
        assert_catches(scenario, fault, Path(root))


# --- the fake agent through run_acp_task -------------------------------------------------


def _setup(tmp_path, monkeypatch, *extra, state=False):
    from tests.test_runtime_cli import (
        _git_workspace,
        _install_shim,
        _on_path,
        _trusted_settings,
    )

    ws = _git_workspace(tmp_path)
    _install_shim(tmp_path / "bin", profile="repeat-fail",
                  state_file=tmp_path / "state.json" if state else None, extra=extra)
    _on_path(monkeypatch, tmp_path / "bin")
    _trusted_settings(tmp_path, monkeypatch)
    return ws


class _Hook:
    def __init__(self, rotate_once=False):
        self.reports = []
        self.rotate_once = rotate_once

    def __call__(self, report):
        from garuda.runtime.turn_hook import TurnDecision

        self.reports.append(report)
        if self.rotate_once and report.error is not None:
            self.rotate_once = False
            return TurnDecision.rotate("again")
        return TurnDecision.finish()


async def _run(ws, **kwargs):
    from garuda.core.sessions import SessionStore
    from garuda.interfaces.runtime_cli import run_acp_task

    store = SessionStore()
    try:
        result = await asyncio.wait_for(
            run_acp_task("go", runtime_id="fakeacp", workspace=str(ws), store=store,
                         emit=lambda _line: None, **kwargs), 60)
        return store, result, None
    except AcpRepeatError as exc:
        return store, None, exc


def _meta(store):
    (entry,) = store.list_sessions()
    return store.load_meta(entry["session_id"])


async def test_a_repeating_turn_ends_and_the_session_settles(tmp_path, monkeypatch):
    from tests.test_runtime_cli import _pid_gone

    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "20")
    hook = _Hook()
    store, _result, error = await _run(ws, after_turn=hook, repeat_watch=5)
    assert error is not None and error.evidence["count"] == 5
    assert "No such file" in error.evidence["error"]
    meta = _meta(store)
    assert meta["status"] == "failed" and meta["stop_reason"] == "repeated_failure"
    assert meta["error_code"] == "run.repeated_failure"
    children = meta.get("runtime_children", [])
    assert children and all(_pid_gone(c["pid"]) for c in children)
    (report,) = hook.reports
    assert report.error is error and report.live is False


async def test_without_the_watch_the_turn_runs_to_its_end(tmp_path, monkeypatch):
    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "20")
    store, result, error = await _run(ws)
    assert error is None
    assert result["status"] == "completed" and result["stop_reason"] == "end_turn"
    assert "gave up" in result["reply"]
    assert _meta(store)["status"] == "completed"


@pytest.mark.parametrize("mode,trips", [
    ("errors", False), ("calls", False), ("success", False), ("time", False),
    ("no-input", False), ("no-output", False), ("codex", True), ("read", True),
])
async def test_each_mode_with_the_watch(tmp_path, monkeypatch, mode, trips):
    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "8", "--repeat-mode", mode)
    store, result, error = await _run(ws, repeat_watch=5)
    if trips:
        assert error is not None and error.evidence["count"] == 5
        assert _meta(store)["error_code"] == "run.repeated_failure"
    else:
        assert error is None, error
        assert result["status"] == "completed" and result["stop_reason"] == "end_turn"
        assert "gave up" in result["reply"]


async def test_a_rotated_harness_session_is_watched_too(tmp_path, monkeypatch):
    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "20", "--repeat-turns", "1", state=True)
    hook = _Hook(rotate_once=True)
    store, result, error = await _run(ws, after_turn=hook, repeat_watch=5)
    assert error is None, error
    assert result["status"] == "completed" and "done" in result["reply"]
    assert result["turns"]["turns"] == 2 and result["turns"]["rotations"] == 1
    assert isinstance(hook.reports[0].error, AcpRepeatError)
    assert _meta(store)["status"] == "completed"


@pytest.mark.parametrize("value", [1, 0, "5", 2.5, True])
async def test_a_bad_repeat_watch_raises_before_anything_starts(tmp_path, monkeypatch, value):
    from garuda.core.sessions import SessionStore
    from garuda.interfaces.runtime_cli import run_acp_task

    ws = _setup(tmp_path, monkeypatch)
    store = SessionStore()
    with pytest.raises(ValueError):
        await run_acp_task("go", runtime_id="fakeacp", workspace=str(ws), store=store,
                           emit=lambda _line: None, repeat_watch=value)
    assert store.list_sessions() == []


async def test_a_rotated_harness_session_that_repeats_again_is_ended_too(tmp_path, monkeypatch):
    # Both harness sessions loop: the fresh one must be watched as well, or it would
    # run its 20 calls to `gave up` and the run would complete.
    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "20", "--repeat-turns", "2", state=True)
    hook = _Hook(rotate_once=True)
    store, result, error = await _run(ws, after_turn=hook, repeat_watch=5)
    assert result is None and error is not None and error.evidence["count"] == 5
    assert len(hook.reports) == 2
    assert all(isinstance(r.error, AcpRepeatError) for r in hook.reports)
    assert _meta(store)["error_code"] == "run.repeated_failure"
