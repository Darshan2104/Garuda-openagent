"""Fake-agent conformance tests for issue #24 (P0.15).

The generic adapter runs the shared lifecycle suite against the fake server;
capability profiles negotiate to the expected authority; malformed, slow,
exiting, approval, resume, and version-mismatch behaviors are pinned. No
network, no subscription — every process here is spawned locally.
"""

import asyncio
import os
import sys

import pytest

from garuda.acp.adapter import AcpRuntime
from garuda.acp.authority import AuthorityOwner
from garuda.acp.protocol import (
    AcpCancelledError,
    AcpError,
    AcpExitError,
    AcpProtocolError,
    AcpTimeoutError,
)
from garuda.core.sessions import SessionStore
from garuda.runtime import HealthStatus, LifecycleState, RuntimeClosedError
from garuda.runtime.protocol import RuntimeProtocolError, RuntimeStartError
from garuda.runtime.session import RuntimeSegment
from tests.test_runtime_conformance import run_conformance_suite

FAKE = [sys.executable, "-m", "garuda.acp.fake_agent"]


def test_public_profile_sets_are_pinned():
    """Set equality over the fake's contract cases.

    A renamed or silently removed profile must fail here by name — not slip
    through because no test happened to exercise that scenario.
    """
    from garuda.acp.fake_agent import BASE_PROFILES, CAPABILITY_PROFILES, PROFILES

    assert set(CAPABILITY_PROFILES) == {"full", "sandbox-only", "read-only"}
    assert set(BASE_PROFILES) == {
        "success",
        "streaming",
        "approval",
        "diff",
        "malformed",
        "slow",
        "slow-initialize",
        "logged-out",
        "exit-early",
        "resume",
        "version-mismatch",
        "remote-error",
        "usage-limit",
        "claude-usage-limit",
        "claude-usage-limit-legacy",
        "claude-usage",
        "stop-reason",
        "malformed-result",
        "odd-stop",
        "cancel-stop",
        "strict-v1",
        "config-options",
        "write-anyway",
        "artifacts",
        "edits-unless-read-only",
        "probe-writes",
        "plan-exit",
        "silent",
        "long-tool",
        "parked-approval",
        "multi-turn",
        "no-progress",
        "max-tokens-then-done",
        "max-tokens-always",
        "max-tokens-with-blocks",
        "deny-end-turn",
        "cancel-then-done",
        "transient-then-done",
        "missing-then-repair",
        "malformed-on-repair",
        "usage-rising",
        "repeat-fail",
        "fault",
        "scripted",
    }
    assert set(PROFILES) == set(BASE_PROFILES) | {
        "capabilities-full",
        "capabilities-sandbox-only",
        "capabilities-read-only",
    }


def _adapter(profile: str, **kwargs) -> AcpRuntime:
    return AcpRuntime([*FAKE, "--profile", profile], runtime_id=f"fake-{profile}", **kwargs)


async def test_adapter_passes_the_shared_conformance_suite():
    await run_conformance_suite(lambda: _adapter("success"))


async def test_capability_profiles_negotiate_expected_authority():
    full = _adapter("capabilities-full")
    await full.start(task="t", session_id="c1")
    assert full.authority is not None
    assert full.authority.owner_of("terminal") is AuthorityOwner.AGENT
    await full.close()

    sandbox_only = _adapter("capabilities-sandbox-only")
    await sandbox_only.start(task="t", session_id="c2")
    assert sandbox_only.authority is not None
    assert sandbox_only.authority.owner_of("edit") is AuthorityOwner.AGENT
    await sandbox_only.close()

    read_only = _adapter("capabilities-read-only")
    await read_only.start(task="t", session_id="c3")
    assert read_only.authority is not None
    assert read_only.authority.owner_of("terminal") is AuthorityOwner.GARUDA
    await read_only.close()


async def test_streaming_diff_and_resume_profiles(tmp_path):
    streaming = _adapter("streaming")
    await streaming.start(task="t", session_id="st1")
    await streaming.prompt("stream it")
    events, _ = await streaming.poll_events(0)
    chunks = [e for e in events if e.payload.get("chunk")]
    assert "".join(c.payload["chunk"] for c in chunks) == "hello, world"
    await streaming.close()

    diff = _adapter("diff")
    await diff.start(task="t", session_id="d1")
    await diff.prompt("change a.py")
    events, _ = await diff.poll_events(0)
    assert any(e.payload.get("path") == "a.py" for e in events)
    await diff.close()

    state_file = str(tmp_path / "fake-state.json")
    first = AcpRuntime(
        [*FAKE, "--profile", "resume", "--state-file", state_file],
        runtime_id="fake-resume",
    )
    await first.start(task="t", session_id="r1")
    first_id = first.native_session_id
    await first.close()
    second = AcpRuntime(
        [*FAKE, "--profile", "resume", "--state-file", state_file],
        runtime_id="fake-resume",
    )
    await second.start(task="t", session_id="r2")
    assert second.native_session_id == first_id
    await second.close()


async def test_malformed_slow_exit_and_version_pinned():
    malformed = _adapter("malformed")
    await malformed.start(task="t", session_id="m1")
    with pytest.raises(AcpProtocolError):
        await malformed.prompt("x")
    assert await malformed.health() is HealthStatus.UNAVAILABLE
    await malformed.close()

    slow = _adapter("slow")
    await slow.start(task="t", session_id="s1")
    with pytest.raises(AcpTimeoutError):
        await slow.prompt("x", timeout=3)
    assert slow.state is LifecycleState.FAILED
    await slow.close()

    exiting = _adapter("exit-early")
    await exiting.start(task="t", session_id="e1")
    with pytest.raises(AcpError):
        await asyncio.wait_for(exiting.prompt("x"), 15)
    await exiting.close()

    mismatch = _adapter("version-mismatch")
    with pytest.raises(AcpProtocolError, match="got 99"):
        await mismatch.start(task="t", session_id="v1")
    await mismatch.close()


async def test_a_timed_out_prompt_is_cancelled_over_acp_before_the_reap():
    """#701: the agent is told `session/cancel` before its process is reaped."""
    slow = _adapter("slow")
    await slow.start(task="t", session_id="s2")
    process = slow._process
    sent = []
    original = process.session_cancel

    async def recording(session_id):
        sent.append(session_id)
        await original(session_id)

    process.session_cancel = recording
    with pytest.raises(AcpTimeoutError):
        await slow.prompt("x", timeout=1)
    assert sent == [slow.native_session_id]
    assert slow.state is LifecycleState.FAILED and not process.is_running
    await slow.close()


async def test_cancelling_the_awaiting_task_cancels_the_turn_over_acp():
    """#803: a cancelled prompt task tells the agent `session/cancel`, records
    the turn cancelled and closes like `cancel()`, never left RUNNING."""
    slow = _adapter("slow")
    await slow.start(task="t", session_id="s3")
    process = slow._process
    sent = []
    original = process.session_cancel

    async def recording(session_id):
        sent.append(session_id)
        await original(session_id)

    process.session_cancel = recording
    prompting = asyncio.ensure_future(slow.prompt("slow work"))
    await asyncio.sleep(0.5)
    prompting.cancel()
    # The `slow` agent never reads the notification: the wait is bounded.
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(prompting, 15)
    assert sent == [slow.native_session_id]
    assert slow.state is LifecycleState.CLOSED and not process.is_running
    events, _ = await slow.poll_events(0)
    assert any(e.kind.value == "lifecycle" and e.payload.get("stop_reason") == "cancelled"
               for e in events)
    with pytest.raises(RuntimeClosedError):
        await slow.prompt("next turn")
    await slow.close()


# A v1 agent that answers the handshake and then never reads stdin again.
_DEAF_AGENT = r"""
import json, sys, time
def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()
while True:
    message = json.loads(sys.stdin.readline())
    if "id" not in message or "method" not in message:
        continue
    if message["method"] == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"],
              "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif message["method"] == "session/new":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s1"}})
        break
time.sleep(120)
"""


@pytest.mark.parametrize("how", ["cancel", "close"])
async def test_cancel_and_close_are_bounded_when_the_agent_stops_reading_stdin(how):
    """#1031: with a prompt larger than the pipe stuck in stdin, `session/cancel`
    can never drain; cancel() and close() still return and reap the child."""
    runtime = AcpRuntime([sys.executable, "-c", _DEAF_AGENT], runtime_id="deaf-acp",
                         permission="yolo")
    await runtime.start(task="t", session_id=f"deaf-{how}")
    process = runtime._process
    pid = process.pid
    prompting = asyncio.ensure_future(runtime.prompt("x" * 400_000))
    try:
        await asyncio.sleep(0.5)
        assert runtime.state is LifecycleState.RUNNING
        if how == "cancel":
            await asyncio.wait_for(runtime.cancel(reason="stop"), 15)
        else:
            await asyncio.wait_for(runtime.close(), 15)
        # The requested cancel, not the broken pipe, is what ends the turn.
        with pytest.raises(AcpCancelledError):
            await asyncio.wait_for(prompting, 15)
        assert not process.is_running
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert runtime.state is LifecycleState.CLOSED
    finally:
        prompting.cancel()
        await asyncio.wait_for(runtime.close(), 15)


async def test_approval_flow_and_cancel_paths():
    approval = _adapter("approval")
    await approval.start(task="t", session_id="a1")
    prompting = asyncio.ensure_future(approval.prompt("delete it"))
    for _ in range(100):
        await asyncio.sleep(0.05)
        events, _ = await approval.poll_events(0)
        requests = [e for e in events if e.kind.value == "approval_request"]
        if requests:
            break
    assert requests, "fake agent must request approval"
    request = requests[0].payload
    assert request["tool_call_id"] == "c-apr"
    assert {o["kind"] for o in request["options"]} == {"allow_once", "allow_always", "reject_once"}
    await approval.permission_response(approval_id=request["approval_id"], allow=True)
    await asyncio.wait_for(prompting, 15)
    assert approval.state is LifecycleState.IDLE
    events, _ = await approval.poll_events(0)
    [result] = [e for e in events if e.kind.value == "tool_result"]
    # `allow_once` was selected — never the wider `allow_always`.
    assert (result.payload["status"], result.payload["content"]) == ("completed", "approved")
    with pytest.raises(RuntimeProtocolError):
        await approval.permission_response(approval_id=request["approval_id"], allow=True)
    await approval.close()

    cancelling = _adapter("slow")
    await cancelling.start(task="t", session_id="a2")
    prompting = asyncio.ensure_future(cancelling.prompt("slow work"))
    await asyncio.sleep(0.5)
    await cancelling.cancel(reason="user stopped")
    with pytest.raises(AcpCancelledError):
        await asyncio.wait_for(prompting, 15)
    assert cancelling.state is LifecycleState.CLOSED
    assert await cancelling.health() is HealthStatus.UNAVAILABLE
    with pytest.raises(RuntimeClosedError):
        await cancelling.prompt("too late")
    with pytest.raises(RuntimeStartError):
        await cancelling.resume(native_session_id="elsewhere")


async def test_approval_handler_answers_v1_permission_requests():
    """An injected handler answers `session/request_permission` exactly once;
    a denial selects a reject option and the agent reports the call failed."""
    asked: list[str] = []

    async def deny(action: str) -> bool:
        asked.append(action)
        return False

    runtime = _adapter("approval", approval_handler=deny)
    await runtime.start(task="t", session_id="h1")
    await asyncio.wait_for(runtime.prompt("drop the table"), 15)
    [action] = asked
    # The title the user reads, bound to this exact ACP request (#375).
    assert action.startswith("drop the table [acp perm-")
    assert "request=" in action and "kind=" in action
    events, _ = await runtime.poll_events(0)
    [result] = [e for e in events if e.kind.value == "tool_result"]
    assert (result.payload["status"], result.payload["content"]) == ("failed", "denied")
    await runtime.close()


async def test_a_turn_the_agent_ends_after_a_denial_names_what_was_denied():
    async def deny(action: str) -> bool:
        return False

    runtime = _adapter("approval", approval_handler=deny)
    await runtime.start(task="t", session_id="d1")
    with pytest.raises(AcpCancelledError, match="after Garuda denied: abort: run pytest"):
        await asyncio.wait_for(runtime.prompt("abort: run pytest"), 15)


async def test_cancel_answers_open_permission_requests_cancelled():
    runtime = _adapter("approval")
    await runtime.start(task="t", session_id="c1")
    prompting = asyncio.ensure_future(runtime.prompt("wait for me"))
    for _ in range(100):
        await asyncio.sleep(0.05)
        events, _ = await runtime.poll_events(0)
        if any(e.kind.value == "approval_request" for e in events):
            break
    await runtime.cancel(reason="user stopped")
    with pytest.raises(AcpCancelledError):
        await asyncio.wait_for(prompting, 15)
    assert runtime.state is LifecycleState.CLOSED


async def test_unknown_stop_reason_fails_and_reaps():
    """A stop the normalizer cannot close truthfully fails the runtime and
    reaps the process instead of leaving it RUNNING."""
    runtime = _adapter("odd-stop")
    await runtime.start(task="t", session_id="o1")
    with pytest.raises(AcpProtocolError, match="mystery"):
        await asyncio.wait_for(runtime.prompt("go"), 15)
    assert runtime.state is LifecycleState.FAILED
    assert await runtime.health() is HealthStatus.UNAVAILABLE


async def test_agent_returned_cancelled_closes_the_runtime():
    """A v1 agent may end a turn `cancelled` on its own; the session is over,
    so the runtime closes and reaps instead of idling on a dead trail."""
    runtime = _adapter("cancel-stop")
    await runtime.start(task="t", session_id="cs1")
    with pytest.raises(AcpCancelledError):
        await asyncio.wait_for(runtime.prompt("go"), 15)
    assert runtime.state is LifecycleState.CLOSED
    assert await runtime.health() is HealthStatus.UNAVAILABLE
    with pytest.raises(RuntimeClosedError):
        await runtime.prompt("again")


# A minimal v1 agent whose `session/prompt` misbehaves as argv[1] says.
_ODD_AGENT = r"""
import json, sys
mode = sys.argv[1]
def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message or "method" not in message:
        continue
    method = message["method"]
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"],
              "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s1"}})
    elif method == "session/prompt":
        if mode == "params-not-object":
            send({"jsonrpc": "2.0", "method": "session/update", "params": "oops"})
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
        if mode == "garbage-after-turn":
            sys.stdout.write("not json\n")
            sys.stdout.flush()
"""


def _odd_adapter(mode: str) -> AcpRuntime:
    return AcpRuntime([sys.executable, "-c", _ODD_AGENT, mode], runtime_id="odd-acp",
                      permission="yolo")


async def test_a_session_update_whose_params_is_not_an_object_fails_the_turn():
    """A non-object `params` once raised a bare AttributeError out of the
    drain, leaving the runtime RUNNING with a live child."""
    runtime = _odd_adapter("params-not-object")
    await runtime.start(task="t", session_id="p1")
    try:
        with pytest.raises(AcpProtocolError, match="params must be an object"):
            await asyncio.wait_for(runtime.prompt("go"), 15)
        assert runtime.state is LifecycleState.FAILED
        assert await runtime.health() is HealthStatus.UNAVAILABLE
    finally:
        await runtime.close()


async def test_a_prompt_after_the_reader_stopped_fails_instead_of_hanging():
    """A broken frame between turns stops the reader; the next prompt (which
    has no deadline of its own) once waited forever for a reply."""
    runtime = _odd_adapter("garbage-after-turn")
    await runtime.start(task="t", session_id="g1")
    try:
        await asyncio.wait_for(runtime.prompt("first"), 15)
        reader = runtime._process._reader_task
        for _ in range(100):
            if reader.done():
                break
            await asyncio.sleep(0.05)
        assert reader.done()
        with pytest.raises(AcpProtocolError, match="output stream is closed or broken"):
            await asyncio.wait_for(runtime.prompt("second"), 10)
        assert runtime.state is LifecycleState.FAILED
    finally:
        await runtime.close()


# Answers the handshake, then on `session/prompt` leaves a child holding
# stderr and exits 3 (issue #1029).
_HELD_STDERR_AGENT = r"""
import json, subprocess, sys
def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message or "method" not in message:
        continue
    method = message["method"]
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"],
              "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s1"}})
    elif method == "session/prompt":
        sys.stderr.write("fatal: harness crashed\n")
        sys.stderr.flush()
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        sys.exit(3)
"""


async def test_a_harness_exit_with_a_child_holding_stderr_fails_the_turn():
    """A leftover child holding stderr once kept the turn RUNNING forever."""
    runtime = AcpRuntime([sys.executable, "-c", _HELD_STDERR_AGENT],
                         runtime_id="held-acp", permission="yolo")
    await runtime.start(task="t", session_id="h1")
    try:
        with pytest.raises(AcpExitError) as info:
            await asyncio.wait_for(runtime.prompt("go"), 15)
        assert info.value.exit_code == 3
        assert runtime.state is LifecycleState.FAILED
    finally:
        await asyncio.wait_for(runtime.close(), 30)


async def test_acp_process_identity_and_cancel_are_persisted(tmp_path):
    """A real spawned ACP child is recoverable only through its stored identity."""
    store = SessionStore(tmp_path / "sessions")
    store.begin("persisted-acp", task="t", model="m", agent="a", workspace="w")
    store.checkpoint_messages("persisted-acp", [])
    store.ensure_unified("persisted-acp")
    store.attach_runtime_segment(
        "persisted-acp",
        RuntimeSegment(runtime_id="fake-slow", kind="acp", native_session_id="pending"),
    )
    runtime = _adapter("slow", store=store)
    await runtime.start(task="t", session_id="persisted-acp")
    child = store.load_meta("persisted-acp")["runtime_children"][0]
    assert child["runtime_id"] == "fake-slow"
    assert child["pid"] > 1
    assert child["process_group"] == child["pid"]
    assert child["identity"] and child["owner"]["pid"] == os.getpid()
    from garuda.runtime.recovery import RecoveryError, recover

    # This process launched the child and is alive: recovery must refuse
    # rather than reap a live instance's runtime.
    with pytest.raises(RecoveryError, match="belongs to live Garuda process"):
        await asyncio.to_thread(recover, store, "persisted-acp")
    assert await runtime.health() is HealthStatus.OK

    prompting = asyncio.ensure_future(runtime.prompt("slow work"))
    await asyncio.sleep(0.2)
    await runtime.cancel(reason="operator stop")
    with pytest.raises(AcpCancelledError):
        await asyncio.wait_for(prompting, 15)
    (entry,) = store.load_meta("persisted-acp")["cancellations"]
    assert (entry["boundary"], entry["reason"]) == ("process", "operator stop")
    await runtime.close()
    # A clean close retires the record, so a restart never probes a PID the
    # OS may since have handed to an unrelated process.
    assert store.load_meta("persisted-acp")["runtime_children"][0]["state"] == "exited"
    # The stored authority snapshot and child identity are sufficient for the
    # production recovery path; a dead child is observed, not re-signalled.
    # The ACP segment is still the active owner, so recovery reports it
    # external rather than natively resumable.
    assert (await asyncio.to_thread(recover, store, "persisted-acp")).state.value == "external"


def _acp_session(store: SessionStore, session_id: str, runtime_id: str) -> None:
    store.begin(session_id, task="t", model="m", agent="a", workspace="w")
    store.checkpoint_messages(session_id, [])
    store.ensure_unified(session_id)
    store.attach_runtime_segment(
        session_id,
        RuntimeSegment(runtime_id=runtime_id, kind="acp", native_session_id="pending"),
    )


async def test_acp_cancel_and_close_survive_an_audit_failure(tmp_path):
    """A store outage never blocks cancellation or leaves the child running."""
    from garuda.runtime.recovery import CancellationAuditError

    store = SessionStore(tmp_path / "sessions")
    _acp_session(store, "audit-fail", "fake-slow")
    runtime = _adapter("slow", store=store)
    await runtime.start(task="t", session_id="audit-fail")
    prompting = asyncio.ensure_future(runtime.prompt("slow work"))
    await asyncio.sleep(0.2)

    def _broken(*_a, **_k):
        raise OSError("disk full")

    store.mutate_meta = _broken
    with pytest.raises(CancellationAuditError, match="disk full"):
        await runtime.cancel(reason="operator stop")
    # session/cancel still reached the agent: the prompt ends cancelled.
    with pytest.raises(AcpCancelledError):
        await asyncio.wait_for(prompting, 15)
    await runtime.close()

    second = _adapter("slow", store=store)
    _acp_session(store, "audit-fail-close", "fake-slow")
    del store.mutate_meta
    await second.start(task="t", session_id="audit-fail-close")
    prompting = asyncio.ensure_future(second.prompt("slow work"))
    await asyncio.sleep(0.2)
    store.mutate_meta = _broken
    with pytest.raises(CancellationAuditError):
        await second.close()
    assert await second.health() is HealthStatus.UNAVAILABLE
    with pytest.raises(AcpError):
        await asyncio.wait_for(prompting, 15)


_CRASH_CHILD = (
    "import time\n"
    "from garuda.acp.fake_agent import main\n"
    "main(['--profile', 'success'])\n"
    # Outlive stdin EOF, as a wedged agent would after its owner dies.
    "time.sleep(120)\n"
)

_CRASH_OWNER = """
import asyncio, sys
from garuda.acp.adapter import AcpRuntime
from garuda.core.sessions import SessionStore

async def main():
    store = SessionStore(sys.argv[1])
    runtime = AcpRuntime([sys.executable, '-c', sys.argv[3]], runtime_id='crash-acp', store=store)
    await runtime.start(task='t', session_id=sys.argv[2])
    print('ready', flush=True)
    await asyncio.sleep(120)

asyncio.run(main())
"""


async def test_crashed_owner_leaves_an_orphan_that_recovery_reaps(tmp_path):
    """A real crash: the Garuda-side owner is SIGKILLed with its ACP child
    running; restart recovery with the default probes reaps that child by
    its persisted identity."""
    import subprocess
    from pathlib import Path

    from garuda.runtime.recovery import _process_live, recover

    store = SessionStore(tmp_path / "sessions")
    _acp_session(store, "crash", "crash-acp")
    repo = Path(__file__).resolve().parents[1]
    owner = subprocess.Popen(
        [sys.executable, "-c", _CRASH_OWNER, str(tmp_path / "sessions"), "crash", _CRASH_CHILD],
        cwd=repo,
        stdout=subprocess.PIPE,
        text=True,
    )
    pid = None
    try:
        line = await asyncio.wait_for(asyncio.to_thread(owner.stdout.readline), 60)
        assert line.strip() == "ready"
        (record,) = store.load_meta("crash")["runtime_children"]
        assert record["owner"]["pid"] == owner.pid
        pid = record["pid"]
        owner.kill()  # the crash: no close(), no record retirement
        owner.wait()
        assert _process_live(pid) is True
        report = await asyncio.to_thread(recover, store, "crash")
        assert report.reaped_pids == (pid,)
        assert _process_live(pid) is False
        assert store.load_meta("crash")["runtime_children"][0]["state"] == "reaped"
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait()
        if pid is not None:
            try:
                os.killpg(pid, 9)
            except OSError:
                pass


async def test_closing_a_never_started_adapter_is_quiet():
    """#671: a run refused before `start` (a missing workspace) closes its ACP
    runtime without the `RuntimeEvent requires a session_id` traceback."""
    runtime = _adapter("success")
    await runtime.close()
    await runtime.close()
    assert await runtime.poll_events(0) == ([], 0)


# --- the `fault` profile (#1209) -------------------------------------------------

ASK = 'Do it.\n<garuda-artifact type="patch">\n...your patch...\n</garuda-artifact>'


def _raw_turn(args: list[str], cwd, *, allow: bool = False, timeout: float = 20,
              ask: str = ASK) -> dict:
    """One prompt to a fresh fake process over raw stdio JSON-RPC.

    Returns the reply (`result` or `error`), the text chunks, the update kinds, the exit code
    when the process ended without answering, and whether it asked to edit.
    """
    import json
    import subprocess
    import threading

    proc = subprocess.Popen([*FAKE, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    out: dict = {"text": "", "updates": [], "asked_edit": False, "reply": None, "exit": None}

    expired = threading.Event()

    def expire() -> None:
        expired.set()
        proc.kill()

    timer = threading.Timer(timeout, expire)  # readline blocks; the timer ends a silent turn
    timer.start()

    def send(message: dict) -> None:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        proc.stdout.readline()
        send({"jsonrpc": "2.0", "id": 2, "method": "session/new",
              "params": {"cwd": str(cwd), "mcpServers": []}})
        proc.stdout.readline()
        send({"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
              "params": {"sessionId": "x", "prompt": [{"type": "text", "text": ask}]}})
        while True:
            line = proc.stdout.readline()
            if not line:
                if expired.is_set():
                    raise AssertionError("the fake neither answered nor exited in time")
                out["exit"] = proc.wait(timeout=10)
                return out
            message = json.loads(line)
            if message.get("method") == "session/update":
                update = message["params"]["update"]
                out["updates"].append(update["sessionUpdate"])
                if update["sessionUpdate"] == "agent_message_chunk":
                    out["text"] += update["content"]["text"]
            elif message.get("method") == "session/request_permission":
                out["asked_edit"] = True
                option = "allow" if allow else "reject"
                send({"jsonrpc": "2.0", "id": message["id"],
                      "result": {"outcome": {"outcome": "selected", "optionId": option}}})
            elif message.get("id") == 3:
                out["reply"] = message
                return out
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()


def _fault_args(kind: str, state_file=None, times: int | None = None) -> list[str]:
    args = ["--profile", "fault", "--fault", kind]
    if state_file is not None:
        args += ["--state-file", str(state_file)]
    if times is not None:
        args += ["--fault-times", str(times)]
    return args


def _stop(turn: dict) -> str:
    return turn["reply"]["result"]["stopReason"]


def _answers_like_artifacts(turn: dict) -> bool:
    return (turn["reply"] is not None and _stop(turn) == "end_turn"
            and '<garuda-artifact type="patch">\npatch for: Do it.\n</garuda-artifact>'
            in turn["text"])


@pytest.mark.parametrize("kind", ["connection-drop", "cut-off", "missing", "malformed",
                                  "too-large", "refusal", "usage-limit", "exit-mid-turn",
                                  "silent", "denied-action"])
def test_fault_kind_faults_once_then_answers_like_artifacts(kind, tmp_path):
    state = tmp_path / "state.json"
    if kind == "silent":
        # Alive and silent: the turn never ends, so it is cut off by the reader's deadline.
        with pytest.raises(AssertionError, match="neither answered"):
            _raw_turn(_fault_args(kind, state), tmp_path, timeout=2)
    else:
        first = _raw_turn(_fault_args(kind, state), tmp_path)
        _check_fault(kind, first, tmp_path)
    second = _raw_turn(_fault_args(kind, state), tmp_path)
    assert _answers_like_artifacts(second)
    log = __import__("json").loads(state.read_text())["log"]
    assert [entry["faulted"] for entry in log] == [True, False]
    assert all(isinstance(entry["pid"], int) for entry in log)


def _check_fault(kind: str, turn: dict, cwd) -> None:
    blocks = '<garuda-artifact type="patch">'
    if kind == "exit-mid-turn":
        assert turn["reply"] is None and turn["exit"] == 3
        assert "tool_call" in turn["updates"] and turn["text"]
    elif kind == "connection-drop":
        error = turn["reply"]["error"]
        assert error["code"] == -32603 and "connection reset by peer" in error["message"]
    elif kind == "cut-off":
        assert _stop(turn) == "max_tokens" and turn["text"] and blocks not in turn["text"]
    elif kind == "missing":
        assert _stop(turn) == "end_turn" and blocks not in turn["text"]
        assert "Do it" not in turn["text"]
    elif kind == "malformed":
        assert _stop(turn) == "end_turn"
        assert blocks in turn["text"] and "</garuda-artifact>" not in turn["text"]
    elif kind == "too-large":
        assert _stop(turn) == "end_turn" and turn["text"].count("</garuda-artifact>") == 1
        from garuda.flows.artifacts import MAX_ARTIFACT_CHARS

        assert len(turn["text"]) > 2 * MAX_ARTIFACT_CHARS
    elif kind == "refusal":
        assert _stop(turn) == "refusal" and turn["text"] and blocks not in turn["text"]
    elif kind == "usage-limit":
        error = turn["reply"]["error"]
        assert error["code"] == -32603 and error["data"]["errorKind"] == "rate_limit"
        assert "usage_update" in turn["updates"]
    elif kind == "denied-action":
        assert turn["asked_edit"] and _answers_like_artifacts(turn)
        assert (cwd / "sneaky.txt").read_text() == "written despite the denial\n"


def test_fault_denied_action_writes_nothing_when_allowed(tmp_path):
    turn = _raw_turn(_fault_args("denied-action"), tmp_path, allow=True)
    assert turn["asked_edit"] and _answers_like_artifacts(turn)
    assert not (tmp_path / "sneaky.txt").exists()


def test_fault_times_counts_prompts_and_no_state_file_faults_every_prompt(tmp_path):
    state = tmp_path / "state.json"
    results = [_stop(_raw_turn(_fault_args("refusal", state, times=2), tmp_path))
               for _ in range(3)]
    assert results == ["refusal", "refusal", "end_turn"]
    assert [_stop(_raw_turn(_fault_args("refusal"), tmp_path)) for _ in range(2)] == [
        "refusal", "refusal"]


def test_fault_profile_needs_a_kind():
    import subprocess

    done = subprocess.run([*FAKE, "--profile", "fault"], capture_output=True, text=True,
                          timeout=30)
    assert done.returncode != 0 and "--fault" in done.stderr


def test_delegate_flag_plays_a_lead_and_a_worker(tmp_path):
    import json
    import re

    from garuda.flows import delegate, prompting

    def lead(**kw):
        return _raw_turn(["--profile", "artifacts", "--delegate"], tmp_path,
                         ask=prompting.lead_instructions(max_workers=2, **kw))["text"]

    def blocks(text):
        return {kind: body for kind, body in re.findall(
            r'<garuda-artifact type="(\w+)">\n(.*?)\n</garuda-artifact>', text,
            flags=re.M | re.S)}

    first = blocks(lead(first=True, last=False))
    assert "summary" not in first
    tasks, why = delegate.validate_tasks(first["tasks"], 2)
    assert why is None and len(tasks) == 1
    last = blocks(lead(first=False, last=True))
    assert "tasks" not in last and "summary" in last
    notes = blocks(_raw_turn(["--profile", "artifacts", "--delegate"], tmp_path,
                             ask=prompting.worker_instructions())["text"])["notes"]
    assert "Sources:\nhttps://" in notes
    # Without the flag a tasks block is the plain placeholder text.
    plain = blocks(_raw_turn(["--profile", "artifacts"], tmp_path,
                             ask=prompting.lead_instructions(first=True, last=False,
                                                             max_workers=2))["text"])
    assert not plain["tasks"].startswith("[")
    assert json.loads(first["tasks"])[0]["id"] == "t1"


def test_fault_for_faults_only_the_prompt_asking_for_that_block(tmp_path):
    from garuda.flows import prompting

    args = ["--profile", "fault", "--fault", "refusal", "--delegate", "--fault-for", "notes"]
    lead = _raw_turn(args, tmp_path, ask=prompting.lead_instructions(
        first=True, last=False, max_workers=2))
    assert lead["reply"]["result"]["stopReason"] == "end_turn" and "tasks" in lead["text"]
    worker = _raw_turn(args, tmp_path, ask=prompting.worker_instructions())
    assert worker["reply"]["result"]["stopReason"] == "refusal"


def test_delegate_worker_writes_the_file_its_assignment_names(tmp_path):
    ask = 'paths: ["w.txt"]\n<garuda-artifact type="notes">\n...your notes...\n</garuda-artifact>'
    _raw_turn(["--profile", "artifacts", "--delegate"], tmp_path, ask=ask)
    assert (tmp_path / "w.txt").read_text().startswith("written by")
