"""`garuda flow resume` never decides anything about a flow that is still running.

The flow parent is a real `garuda flow run` subprocess (no checks) whose step runs
the fake ACP agent (`slow`: it never answers its prompt). A second process that
resumes it while it runs must refuse with ``flow.resume_in_progress`` and write
nothing: the running attempt is neither quarantined nor replayed, and the flow
settles its own step afterwards. A flow whose owner really died (SIGKILL) is still
quarantined by the resume, as before: uncertain state is never replayed.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from tests.test_flow_sigterm_recover import FLOW, _cli, _shim
from tests.test_roles import REPO, _repo

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="process facts read /proc")


@pytest.fixture
def unchecked_owner(tmp_path, monkeypatch):
    """Start `garuda flow run one` (no checks) as a real subprocess on a slow agent."""
    from pathlib import Path

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "agent-started"
    _shim(bin_dir / "slow-shim", "slow", marker)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])  # per test (conftest)
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        "runtimes:\n"
        "  - {runtime_id: fakeslow, kind: acp, command: [slow-shim], version: '1', setup: shim,\n"
        "     modes: {ask: readonly, edit: smart, judge: auto, everything: yolo}}\n"
        "capacity: {fakeslow: 2}\n")
    gy.user_path().write_text(FLOW)
    workspace = _repo(tmp_path / "ws")
    proc = subprocess.Popen(
        [sys.executable, "-c",
         "import sys; sys.argv = ['garuda', *sys.argv[1:]]; "
         "from garuda.interfaces.main import main; main()",
         "flow", "run", "one", "-t", "say hi", "--workspace", str(workspace)],
        cwd=str(workspace), env=dict(os.environ, PYTHONPATH=str(REPO)),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=True)
    try:
        deadline = time.monotonic() + 60
        while not marker.exists():
            assert proc.poll() is None, proc.stdout.read()
            assert time.monotonic() < deadline, "the step agent never started"
            time.sleep(0.1)
        time.sleep(1.5)  # the prompt is now in flight
        flow_id = next(m["session_id"] for m in SessionStore().list_sessions(limit=None)
                       if m.get("kind") == "flow")
        yield proc, flow_id, workspace
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=30)


def test_resuming_a_running_flow_refuses_and_leaves_it_untouched(unchecked_owner):
    proc, flow_id, workspace = unchecked_owner
    store = SessionStore()
    before = store.load_meta(flow_id)
    assert before["flow_state"] == "running"

    rc, out = _cli(workspace, "flow", "resume", flow_id)

    assert rc == 2, out
    assert "flow.resume_in_progress" in out and f"pid {proc.pid}" in out, out
    assert "flow.quarantined" not in out, out
    # Nothing was decided: no receipt, the journal still ends with the live intent,
    # and the flow is still recorded running under its own owner.
    assert engine.receipts(store, flow_id) == []
    assert [(e["step"], e["attempt"], e["event"]) for e in engine.journal(store, flow_id)] == [
        ("only", 1, "intent")]
    after = store.load_meta(flow_id)
    assert after["flow_state"] == "running"
    assert after["state"]["owner"] == before["state"]["owner"]
    assert proc.poll() is None  # the running flow was never disturbed

    # The flow still settles its own attempt: stopped by its owner, not quarantined.
    proc.send_signal(signal.SIGTERM)
    out = proc.communicate(timeout=120)[0]
    assert proc.returncode == 143, out
    stopped = json.loads(next(line for line in out.splitlines() if line.startswith("{")))
    assert stopped == {"flow_session": flow_id, "state": "stopped", "code": "flow.interrupted"}
    (receipt,) = engine.receipts(store, flow_id)
    assert receipt["status"] != "quarantined", receipt
    assert len(engine.journal(store, flow_id)) == 2  # one intent and one receipt


def test_a_flow_whose_owner_died_is_still_quarantined_on_resume(unchecked_owner):
    proc, flow_id, workspace = unchecked_owner
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=30)
    store = SessionStore()

    rc, out = _cli(workspace, "flow", "resume", flow_id)

    assert rc == 2, out
    assert "flow.quarantined" in out and "flow.resume_in_progress" not in out, out
    (receipt,) = engine.receipts(store, flow_id)
    assert (receipt["step"], receipt["attempt"], receipt["status"]) == ("only", 1, "quarantined")
    assert store.load_meta(flow_id)["flow_state"] == "quarantined"
    # Sticky: a second resume refuses again and never replays the step.
    rc, out = _cli(workspace, "flow", "resume", flow_id)
    assert rc == 2 and "flow.quarantined" in out, out
    assert [(e["step"], e["attempt"]) for e in engine.journal(store, flow_id)
            if e["event"] == "intent"] == [("only", 1)]
