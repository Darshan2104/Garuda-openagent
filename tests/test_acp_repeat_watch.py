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
    # Corrected for the review's B1: the wrapper is unwrapped, so the call is the
    # script itself (it used to read "bash -lc ls /x", which hid the program).
    assert evidence["call"] == "bash(ls /x)"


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


# --- the review's counting rules: never end a turn the native guard would allow -----


_TIME_COMMANDS = ["kubectl get pods", "ping -c1 db", "psql -c 'select 1'", "docker ps",
                  "pgrep server", "systemctl status x", "sleep 10; ls out"]


@pytest.mark.parametrize("command", _TIME_COMMANDS)
@pytest.mark.parametrize("shape", ["claude", "codex", "string-wrapper"])
def test_a_time_dependent_script_never_trips_in_any_shape(command, shape):
    import shlex

    raw = {"claude": command, "codex": ["bash", "-lc", command],
           "string-wrapper": f"bash -lc {shlex.quote(command)}"}[shape]
    watch = RepeatWatch()
    assert _repeat(watch, 8, raw_input={"command": raw}) is None


@pytest.mark.parametrize("raw", [["bash", "-lc", "ls /missing-dir"], ["sh", "-c", "ls /missing-dir"],
                                 "bash -lc 'ls /missing-dir'", ["ls", "/missing-dir"]])
def test_a_wrapped_plain_failure_still_trips(raw):
    watch = RepeatWatch()
    assert _repeat(watch, 4, raw_input={"command": raw}) is None
    evidence = _feed(watch, _call(4, raw_input={"command": raw}))
    assert evidence["count"] == 5 and evidence["call"] == "bash(ls /missing-dir)"


def test_an_argv_list_it_cannot_read_is_never_counted():
    assert _repeat(RepeatWatch(), 8, raw_input={"command": ["ls", "my dir"]}) is None


def _edit(i, status="completed"):
    raw = {"file_path": "/w/src/main.rs", "old_string": f"a{i}", "new_string": f"b{i}"}
    return _call(i, kind="edit", raw_input=raw, status=status,
                 text="ok" if status == "completed" else "edit failed")


def test_a_successful_edit_between_failures_resets_every_count():
    control = RepeatWatch()
    assert _repeat(control, 5, command="cargo build", text="error[E0425]")["count"] == 5
    watch = RepeatWatch()
    for i in range(8):
        assert _feed(watch, _call(i, "cargo build", text="error[E0425]")) is None
        assert _feed(watch, _edit(100 + i)) is None


def test_a_successful_install_between_failures_resets_every_count():
    failing = {"command": 'python -c "import app"'}
    error = "ModuleNotFoundError: No module named 'x'"
    control = RepeatWatch()
    assert _repeat(control, 5, raw_input=dict(failing), text=error)["count"] == 5
    watch = RepeatWatch()
    for i in range(8):
        assert _feed(watch, _call(i, raw_input=dict(failing), text=error)) is None
        assert _feed(watch, _call(100 + i, "pip install x", status="completed",
                                  text="Successfully installed x")) is None


def test_a_read_only_success_between_failures_does_not_reset():
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    assert _feed(watch, _call(50, "ls src", status="completed", text="main.rs")) is None
    assert _feed(watch, _call(51))["count"] == 5


def test_a_failed_mutating_call_between_failures_does_not_reset():
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    assert _feed(watch, _edit(50, status="failed")) is None
    assert _feed(watch, _call(51))["count"] == 5


@pytest.mark.parametrize("kind", ["delete", "move", "other", "fetch", "think", "bogus"])
def test_a_success_of_an_uncounted_kind_resets_every_count(kind):
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    assert _feed(watch, _call(50, kind=kind, raw_input={"path": "/x"}, status="completed",
                              text="ok")) is None
    assert _repeat(watch, 4, start=60) is None
    assert _feed(watch, _call(70))["count"] == 5


def test_a_new_turn_resets_every_count():
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    watch.new_turn()
    assert _repeat(watch, 4, start=10) is None
    assert _feed(watch, _call(20))["count"] == 5


def test_a_description_on_the_first_update_is_not_an_outcome():
    watch = RepeatWatch()
    for i in range(8):
        start = {"sessionUpdate": "tool_call", "toolCallId": f"c{i}", "kind": "execute",
                 "status": "pending", "rawInput": {"command": "pytest -q"},
                 "content": _text("Run the tests")}
        end = {"sessionUpdate": "tool_call_update", "toolCallId": f"c{i}", "status": "failed"}
        assert _feed(watch, [start, end]) is None


def test_polling_with_sleeps_never_trips():
    watch = RepeatWatch()
    for i in range(20):
        assert _feed(watch, _call(2 * i, "sleep 20", status="completed", text=None)) is None
        assert _feed(watch, _call(2 * i + 1, "grep -q ready server.log", text=None,
                                  raw_output={"exit_code": 1})) is None


def test_a_failed_time_dependent_call_between_failures_resets_every_count():
    watch = RepeatWatch()
    assert _repeat(watch, 4) is None
    assert _feed(watch, _call(50, "curl http://db.invalid/health", text="refused")) is None
    assert _repeat(watch, 4, start=60) is None
    assert _feed(watch, _call(70))["count"] == 5


def test_the_end_of_a_detached_window_resets_every_count():
    clock = _Clock()
    watch = RepeatWatch(clock=clock)
    assert _repeat(watch, 4) is None
    # A failed launch opens the window without a mutating success's reset.
    assert _feed(watch, _call(50, "nohup srv &", text="nohup: failed")) is None
    clock.now += 301
    assert _repeat(watch, 4, start=60) is None
    assert _feed(watch, _call(70))["count"] == 5


def test_whitespace_and_output_only_redirects_are_one_call():
    watch = RepeatWatch(limit=4)
    spellings = ["ls /x", "ls  /x", "ls /x 2>&1", "ls /x 2>/dev/null"]
    for i, command in enumerate(spellings[:3]):
        assert _feed(watch, _call(i, command)) is None
    assert _feed(watch, _call(3, spellings[3]))["count"] == 4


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


@pytest.fixture
def spy(monkeypatch):
    """Records, per runtime, the lifecycle state at each close/cancel and its maps after a turn."""
    from garuda.acp.adapter import AcpRuntime

    seen = {"close": [], "cancel": [], "after_turn": []}
    close, notify, prompt = (AcpRuntime._close_process, AcpRuntime._notify_cancel,
                             AcpRuntime.prompt)

    async def _close(self):
        seen["close"].append(self._state.value)
        return await close(self)

    async def _notify(self):
        seen["cancel"].append(self._state.value)
        return await notify(self)

    async def _prompt(self, text, **kwargs):
        try:
            return await prompt(self, text, **kwargs)
        finally:
            seen["after_turn"].append((dict(self._pending_approvals),
                                       dict(self._approval_call_ids)))

    monkeypatch.setattr(AcpRuntime, "_close_process", _close)
    monkeypatch.setattr(AcpRuntime, "_notify_cancel", _notify)
    monkeypatch.setattr(AcpRuntime, "prompt", _prompt)
    return seen


async def test_a_trip_cancels_the_turn_and_closes_the_process(tmp_path, monkeypatch, spy):
    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "20")
    _store, _result, error = await _run(ws, repeat_watch=5)
    assert error is not None
    # Both happen on the trip itself, while the turn is still running.
    assert "running" in spy["cancel"]
    assert "running" in spy["close"]


class _NextHook:
    def __init__(self, times):
        self.times = times
        self.reports = []

    def __call__(self, report):
        from garuda.runtime.turn_hook import TurnDecision

        self.reports.append(report)
        if len(self.reports) <= self.times:
            return TurnDecision.next("again")
        return TurnDecision.finish()


async def test_counts_do_not_span_turns_of_one_harness_session(tmp_path, monkeypatch):
    # Two identical failures per turn: across turns of one harness session they
    # would reach 5 on the third turn; per turn they never do.
    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "2", "--repeat-turns", "6")
    hook = _NextHook(6)
    _store, result, error = await _run(ws, after_turn=hook, repeat_watch=5)
    assert error is None, error
    assert all(r.error is None for r in hook.reports)
    assert result["status"] == "completed" and "done" in result["reply"]
    assert result["turns"]["turns"] == 7 and result["turns"]["rotations"] == 0


async def test_a_denied_call_is_never_counted_end_to_end(tmp_path, monkeypatch, spy):
    async def deny(_action):
        return False

    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "8", "--repeat-mode", "denied")
    _store, result, error = await _run(ws, approval=deny, repeat_watch=5)
    assert error is None, error
    assert "gave up" in result["reply"]
    # Every answered ask's id was popped: nothing is left after the turn.
    assert spy["after_turn"] and all(ids == {} for _p, ids in spy["after_turn"])


async def test_an_approval_parked_at_a_trip_is_withdrawn(tmp_path, monkeypatch, spy):
    from tests.test_runtime_cli import _pid_gone

    async def never(_action):
        await asyncio.Event().wait()

    ws = _setup(tmp_path, monkeypatch, "--repeat-count", "8", "--repeat-mode", "approval-after")
    store, result, error = await _run(ws, approval=never, repeat_watch=5)
    assert result is None and error is not None and error.evidence["count"] == 5
    meta = _meta(store)
    outcomes = [v.get("outcome") for k, v in meta.items()
                if k.startswith("approval:") and isinstance(v, dict)]
    assert outcomes == ["cancelled"], outcomes
    # The pending ask and its call id were both dropped with the turn.
    assert spy["after_turn"] == [({}, {})]
    children = meta.get("runtime_children", [])
    assert children and all(_pid_gone(c["pid"]) for c in children)


# --- evidence bounds (#1206 part 4): consumers redact first, so nothing cuts a secret here ---

def test_a_long_call_and_error_come_back_whole_for_the_consumer_to_redact():
    token = "ghp_" + "Ab3" * 12  # built at run time; 36 characters after the prefix
    command = "echo " + "x" * 150 + " " + token + " " + "y" * 400
    text = "z" * 290 + " " + token + " " + "w" * 400
    evidence = _repeat(RepeatWatch(), 5, command=command, text=text)
    assert evidence["call"] == f"bash({command})" and len(evidence["call"]) > 300
    assert evidence["error"] == text and token in evidence["error"]


def test_the_safety_cap_drops_a_cut_word_and_never_counts_differently():
    from garuda.acp import repeat_watch

    cap = repeat_watch._EVIDENCE_CAP
    assert cap >= 8_000
    token = "xoxb-" + "1234567890-" + "abcDEF" * 4
    head = "a " * ((cap - 20) // 2)
    command = head + token + " tail"
    evidence = _repeat(RepeatWatch(), 5, command=command, text=head + token)
    assert evidence is not None and evidence["count"] == 5
    for value in (evidence["call"], evidence["error"]):
        assert len(value) <= cap and token[:8] not in value
        assert value.rstrip().endswith("a")
