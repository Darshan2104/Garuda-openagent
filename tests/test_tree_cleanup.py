"""runtime.tree_cleanup: stop a step's leftover processes at close (#1055).

Real short-lived ``python -c`` fake agents and children, plus fakes for the
identity probe and ``kill``; no model or network is used.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from garuda.acp.client import AcpProcess
from garuda.runtime import tree_cleanup
from garuda.runtime.recovery import ProcessIdentityUnavailable, _process_identity, _process_live

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")

# A fake ACP agent that leaves a detached child (its own session, so it is
# outside the agent's process group) and then idles until stdin closes.
AGENT = r"""
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         start_new_session=True)
open(sys.argv[1] + ".tmp", "w").write(str(child.pid))
import os; os.replace(sys.argv[1] + ".tmp", sys.argv[1])
sys.stdin.buffer.read()
"""


def _settings(tmp_path, monkeypatch, body: str | None):
    path = tmp_path / "settings.yaml"
    if body is not None:
        path.write_text(body)
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(path))


async def _agent_with_detached_child(tmp_path, **kwargs) -> tuple[AcpProcess, int]:
    pid_file = tmp_path / "child.pid"
    process = AcpProcess([sys.executable, "-c", AGENT, str(pid_file)], **kwargs)
    await process.launch()
    deadline = time.monotonic() + 10
    while not pid_file.exists():
        assert time.monotonic() < deadline, "fake agent never started its child"
        await asyncio.sleep(0.02)
    return process, int(pid_file.read_text())


def _wait_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _process_live(pid) is False:
            return True
        time.sleep(0.02)
    return False


def _kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


# --- settings -------------------------------------------------------------------


def test_setting_is_off_unless_set_true(tmp_path, monkeypatch):
    assert tree_cleanup.parse_settings(None) is False
    assert tree_cleanup.parse_settings({}) is False
    assert tree_cleanup.parse_settings({"tree_cleanup": False}) is False
    assert tree_cleanup.parse_settings({"tree_cleanup": True}) is True
    for bad in ({"tree_cleanup": "yes"}, {"other": True}, ["tree_cleanup"], "on"):
        with pytest.raises(ValueError):
            tree_cleanup.parse_settings(bad)
    _settings(tmp_path, monkeypatch, None)
    assert tree_cleanup.enabled() is False
    _settings(tmp_path, monkeypatch, "runtime:\n  tree_cleanup: true\n")
    assert tree_cleanup.enabled() is True
    _settings(tmp_path, monkeypatch, "runtime:\n  tree_cleanup: maybe\n")
    assert tree_cleanup.enabled() is False


def test_doctor_flags_an_invalid_setting(tmp_path, monkeypatch):
    from garuda.interfaces.onboarding import _global_settings_diagnostics

    _settings(tmp_path, monkeypatch, "runtime:\n  tree_cleanup: yes please\n")
    out = _global_settings_diagnostics()
    assert [(d.code, d.level) for d in out] == [("settings.invalid", "error")]
    assert "runtime" in out[0].message


# --- the detached child --------------------------------------------------------------


def test_detached_child_is_stopped_and_reported(tmp_path):
    async def run():
        process, child = await _agent_with_detached_child(tmp_path, tree_cleanup=True)
        try:
            await process.close()
            return process.tree_cleanup_report, child
        finally:
            _kill(child)

    report, child = asyncio.run(run())
    assert _wait_dead(child)
    assert child in report["stopped"]
    assert report["survivors"] == [] and report["unreadable"] == [] and report["reused"] == []
    assert report["settled"] is True and report["error"] is None


def test_flag_off_leaves_today_behaviour(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(tree_cleanup, "stop_tree", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(tree_cleanup, "process_table", lambda: calls.append("ps") or [])

    async def run():
        process, child = await _agent_with_detached_child(tmp_path)
        try:
            await process.close()
            alive = _process_live(child)
            return process.tree_cleanup_report, alive
        finally:
            _kill(child)

    report, alive = asyncio.run(run())
    assert report is None and calls == []
    assert alive is True  # today's gap: a new-session child outlives close()


def test_adapter_reads_the_setting(tmp_path, monkeypatch):
    from garuda.acp.adapter import AcpRuntime

    runtime = AcpRuntime.__new__(AcpRuntime)
    runtime._argv, runtime._extra_env = [sys.executable], {}
    runtime._handshake_timeout, runtime._handshake_hint = None, ""
    _settings(tmp_path, monkeypatch, None)
    assert runtime._new_process()._tree_cleanup is False
    _settings(tmp_path, monkeypatch, "runtime:\n  tree_cleanup: true\n")
    assert runtime._new_process()._tree_cleanup is True


# --- identity rules (fake identify / kill / table) ------------------------------------

# Fake pids sit above any real pid (Linux caps pid_max at 2**22, macOS at
# 99999), so descendants() never drops one as the test runner's own pid or
# process group (#1184).
FAKE = 1 << 30
ROOT, GROUP_CHILD, DETACHED, OTHER = FAKE + 1000, FAKE + 1001, FAKE + 2000, FAKE + 3000
TABLE = [(ROOT, 1, ROOT, "S"), (GROUP_CHILD, ROOT, ROOT, "S"),
         (DETACHED, ROOT, DETACHED, "S"), (OTHER, 1, OTHER, "S")]


def _stop(identify, kills):
    return tree_cleanup.stop_tree(
        ROOT, "id-root", ROOT, identify=identify,
        kill=lambda pid, sig: kills.append((pid, sig)), table=lambda: list(TABLE),
        confirm_timeout=0.05, poll=0.01)


def test_reused_pid_is_not_killed():
    reads: dict[int, int] = {}

    def identify(pid):
        reads[pid] = reads.get(pid, 0) + 1
        if pid == DETACHED and reads[pid] > 1:
            return "id-someone-else"  # the pid now names another process
        return f"id-{pid}" if pid != ROOT else "id-root"

    kills: list = []
    report = _stop(identify, kills)
    assert (DETACHED, signal.SIGKILL) not in kills
    assert report["reused"] == [DETACHED]
    assert DETACHED not in report["stopped"]
    assert all(pid != OTHER for pid, _ in kills)  # not in the tree
    assert all(sig != signal.SIGKILL for pid, sig in kills if pid in (ROOT, GROUP_CHILD))


def test_unreadable_identity_is_reported_not_killed():
    def identify(pid):
        if pid == DETACHED:
            raise ProcessIdentityUnavailable("probe failed")
        return f"id-{pid}" if pid != ROOT else "id-root"

    kills: list = []
    report = _stop(identify, kills)
    assert all(pid != DETACHED for pid, _ in kills)
    assert report["unreadable"] == [DETACHED]
    assert DETACHED not in report["stopped"]
    assert {"pid": DETACHED, "identity": None, "reason": "unreadable"} in report["survivors"]


def test_alive_after_kill_is_a_survivor_and_table_failure_never_signals(monkeypatch):
    monkeypatch.setattr(tree_cleanup, "_zombie", lambda pid: False)
    kills: list = []
    report = _stop(lambda pid: "id-root" if pid == ROOT else f"id-{pid}", kills)
    assert (DETACHED, signal.SIGSTOP) in kills and (DETACHED, signal.SIGKILL) in kills
    assert report["survivors"] == [{"pid": DETACHED, "identity": f"id-{DETACHED}",
                                    "reason": "alive"}]

    def broken():
        raise OSError("ps is unavailable")

    kills.clear()
    report = tree_cleanup.stop_tree(ROOT, "id-root", ROOT, identify=lambda pid: "x",
                                    kill=lambda *a: kills.append(a), table=broken)
    assert kills == [] and "ps is unavailable" in report["error"]


# --- receipt and doctor ---------------------------------------------------------------


class _Store:
    def __init__(self):
        self.meta: dict = {}

    def update_meta(self, session_id, updates):
        self.meta.setdefault(session_id, {}).update(updates)

    def load_meta(self, session_id):
        return self.meta[session_id]


def _adapter(store, session_id="step-1"):
    from garuda.acp.adapter import AcpRuntime

    runtime = AcpRuntime.__new__(AcpRuntime)
    runtime._store, runtime._garuda_session_id = store, session_id
    return runtime


def test_report_reaches_the_receipt_and_doctor(tmp_path, monkeypatch):
    from garuda.flows.engine import _tree_cleanup_record
    from garuda.interfaces.onboarding import _tree_cleanup_diagnostics

    _settings(tmp_path, monkeypatch, "runtime:\n  tree_cleanup: true\n")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             start_new_session=True)
    try:
        identity = _process_identity(child.pid)
        report = {"version": 1, "root": 1, "stopped": [], "reused": [], "unreadable": [],
                  "survivors": [{"pid": child.pid, "identity": identity, "reason": "alive"}],
                  "settled": True, "error": None}
        store = _Store()
        _adapter(store)._record_tree_cleanup(report)
        assert _tree_cleanup_record(store, "step-1") == report
        out = _tree_cleanup_diagnostics()
        assert [(d.code, d.level) for d in out] == [("tree_cleanup.survivor", "warning")]
        assert str(child.pid) in out[0].message
    finally:
        child.kill()
        child.wait()
    assert _tree_cleanup_diagnostics() == []
    # A later close of the same session with nothing left clears the record.
    clean = {**report, "survivors": []}
    _adapter(store)._record_tree_cleanup(clean)
    assert not list((tmp_path / "tree-cleanup").glob("*.json"))


def test_unreadable_survivor_is_reported_by_doctor(tmp_path, monkeypatch):
    from garuda.interfaces.onboarding import _tree_cleanup_diagnostics

    _settings(tmp_path, monkeypatch, None)
    tree_cleanup.record_survivors("step-2", {"survivors": [
        {"pid": os.getppid(), "identity": None, "reason": "unreadable"}]})
    out = _tree_cleanup_diagnostics()
    assert [d.code for d in out] == ["tree_cleanup.unreadable"]
    record = tmp_path / "tree-cleanup" / "step-2.json"
    assert oct(record.stat().st_mode & 0o777) == "0o600"
    assert json.loads(record.read_text())["session_id"] == "step-2"


def test_nothing_recorded_or_on_the_receipt_when_off(tmp_path, monkeypatch):
    from garuda.flows.engine import _tree_cleanup_record

    _settings(tmp_path, monkeypatch, None)
    store = _Store()
    _adapter(store)._record_tree_cleanup(None)
    assert store.meta == {}
    store.update_meta("step-1", {"tree_cleanup": {"stopped": [1]}})
    assert _tree_cleanup_record(store, "step-1") is None
    assert not (tmp_path / "tree-cleanup").exists()


# --- review round 2 -------------------------------------------------------------------


@pytest.mark.parametrize("leader", ["reused", "unreadable"])
def test_a_reused_or_unreadable_leader_signals_nothing(leader):
    def identify(pid):
        if pid == ROOT:
            if leader == "unreadable":
                raise ProcessIdentityUnavailable("probe failed")
            return "id-someone-else"  # the leader pid (and so its group id) was reused
        return f"id-{pid}"

    kills: list = []
    report = _stop(identify, kills)
    assert kills == []
    assert report["stopped"] == [] and report["error"]
    assert report["reused"] == ([ROOT] if leader == "reused" else [])


def test_a_gone_leader_still_cleans_its_live_group():
    table = [(GROUP_CHILD, 1, ROOT, "S"), (DETACHED, GROUP_CHILD, DETACHED, "S"),
             (OTHER, 1, OTHER, "S")]
    gone: set[int] = set()
    kills: list = []

    def kill(pid, sig):
        kills.append((pid, sig))
        if sig == signal.SIGKILL:
            gone.add(pid)

    report = tree_cleanup.stop_tree(
        ROOT, "id-root", ROOT, identify=lambda pid: None if pid in gone | {ROOT} else f"id-{pid}",
        kill=kill, table=lambda: list(table), confirm_timeout=0.05, poll=0.01)
    assert (DETACHED, signal.SIGKILL) in kills and report["stopped"] == [DETACHED]
    assert all(pid != OTHER for pid, _ in kills)


def test_an_unreadable_group_member_is_left_to_the_group_close():
    def identify(pid):
        if pid == GROUP_CHILD:
            raise ProcessIdentityUnavailable("probe failed")
        return "id-root" if pid == ROOT else f"id-{pid}"

    kills: list = []
    report = _stop(identify, kills)
    assert all(pid != GROUP_CHILD for pid, _ in kills)
    assert report["unreadable"] == []
    assert all(item["pid"] != GROUP_CHILD for item in report["survivors"])


def test_a_second_close_replaces_the_report_and_keeps_live_survivors(tmp_path, monkeypatch):
    _settings(tmp_path, monkeypatch, None)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             start_new_session=True)
    try:
        first = {"version": 1, "root": 1, "stopped": [5], "reused": [], "unreadable": [],
                 "survivors": [{"pid": child.pid, "identity": _process_identity(child.pid),
                                "reason": "alive"}], "settled": True, "error": None}
        clean = {**first, "stopped": [], "survivors": []}
        store = _Store()
        _adapter(store)._record_tree_cleanup(first)
        _adapter(store)._record_tree_cleanup(clean)
        assert store.meta["step-1"]["tree_cleanup"] is None  # no stale report
        survivors, bad = tree_cleanup.load_survivors()
        assert [s["pid"] for s in survivors] == [child.pid] and bad == []  # still running
    finally:
        child.kill()
        child.wait()
    _adapter(store)._record_tree_cleanup(clean)
    assert tree_cleanup.load_survivors() == ([], [])


def test_one_corrupt_record_does_not_hide_the_others(tmp_path, monkeypatch):
    from garuda.interfaces.onboarding import _tree_cleanup_diagnostics

    _settings(tmp_path, monkeypatch, None)
    tree_cleanup.record_survivors("step-3", {"survivors": [
        {"pid": os.getppid(), "identity": _process_identity(os.getppid()), "reason": "alive"}]})
    (tmp_path / "tree-cleanup" / "broken.json").write_text("{not json")
    codes = sorted(d.code for d in _tree_cleanup_diagnostics())
    assert codes == ["tree_cleanup.survivor", "tree_cleanup.unreadable"]


async def test_the_step_receipt_carries_the_adapter_report(tmp_path, monkeypatch):
    """Through a real FlowRunner and SessionStore: the meta the adapter writes
    for a step session is what lands on that step's receipt."""
    import uuid

    from garuda.core.sessions import SessionStore
    from garuda.flows.engine import StepResult
    from tests.test_flows import Fake, _block, _git, _plan, _runner

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _settings(tmp_path, monkeypatch, "runtime:\n  tree_cleanup: true\n")
    report = {"version": 1, "root": 1, "stopped": [4242], "reused": [], "unreadable": [],
              "survivors": [], "settled": True, "error": None}

    async def build(launch):
        session = str(uuid.uuid4())
        _adapter(SessionStore(), session)._record_tree_cleanup(report)
        (repo / "a.txt").write_text("b\n")
        return StepResult(session, True, _block("patch", "a.txt"))

    result = await _runner(repo, Fake(repo, {"plan": _plan, "build": build})).run()
    assert result.completed
    plan_receipt, build_receipt = result.receipts
    assert build_receipt["tree_cleanup"] == report
    assert "tree_cleanup" not in plan_receipt
