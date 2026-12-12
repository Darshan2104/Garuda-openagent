"""On a host without /proc (macOS), recover proves a dead owner's descendants gone with ps (#1157).

Simulated on any host: ``_use_proc`` answers False and the ``ps`` snapshot is a
fake table, so no real ps output, model or provider is involved.
"""

import calendar
import os
import subprocess
import sys
import time
from dataclasses import replace

import pytest

from garuda.runtime import ownership, recovery
from garuda.runtime.capacity import CapacityError, CapacityStore
from garuda.runtime.ownership import LINEAGE_ENV, Owner, descendant_scan, lineage_token
from garuda.workspace.lease import LeaseConflictError, LeaseStore, workspace_key

START = "Sat Dec 12 10:00:00 2026"
EARLIER, SAME_SECOND = "Sat Dec 12 09:59:59 2026", START


def _secs(lstart):
    return calendar.timegm(time.strptime(" ".join(lstart.split()), "%a %b %d %H:%M:%S %Y"))


@pytest.fixture
def mac(monkeypatch):
    """No /proc; ``table`` is what the fake ``ps -A -E`` lists."""
    monkeypatch.setattr(recovery, "_use_proc", lambda: False)
    state = {"rows": [], "error": None}

    def snapshot():
        if state["error"]:
            return None, state["error"]
        return list(state["rows"]), None

    # raising=False: the seam is absent before #1157, so those tests fail, not error.
    monkeypatch.setattr(ownership, "_ps_snapshot", snapshot, raising=False)
    return state


@pytest.fixture
def dead_owner():
    child = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    child.wait()
    return Owner(pid=child.pid, identity=f"ps:{START} python3.12", pgid=child.pid,
                 epoch="e" * 32)


def _row(pid, command, *, ppid=1, uid=None, stat="S", start=SAME_SECOND):
    return (pid, ppid, os.getuid() if uid is None else uid, stat, _secs(start), command)


def _carrier(owner, pid, **kw):
    token = lineage_token(owner.pid, owner.identity)
    return _row(pid, f"python3 worker.py HOME=/x {LINEAGE_ENV}=abc {token} PATH=/bin", **kw)


def _hold(tmp_path, owner, monkeypatch, session="crashed"):
    """A lease and a native slot as a run killed in its first turn leaves them."""
    me = Owner(pid=os.getpid(), identity=owner.identity, pgid=os.getpgid(0), epoch=owner.epoch)
    with monkeypatch.context() as patch:
        patch.setattr(ownership, "owner_liveness", lambda who: True)
        leases = LeaseStore(tmp_path / "leases", owner_factory=lambda: me)
        workspace = tmp_path / "ws"
        workspace.mkdir()
        leases.acquire(workspace, session, ttl_sec=1)
    # Then that run was killed: the record names its (now dead) pid.
    path = leases._path_for(workspace_key(workspace))
    leases._publish_all(path, [replace(h, pid=owner.pid, pgid=owner.pgid)
                               for h in leases._read_all(path)])
    leases = LeaseStore(tmp_path / "leases")
    capacity = CapacityStore(tmp_path / "capacity")
    capacity.reserve("native", session, 1, owner=owner)
    return leases, capacity, workspace


def _session(tmp_path, session_id="crashed"):
    from garuda.core.sessions import SessionStore

    sessions = SessionStore(tmp_path / "sessions")
    sessions.begin(session_id, task="t", model="m", agent="a", workspace=str(tmp_path))
    sessions.checkpoint_messages(session_id, [])
    sessions.ensure_unified(session_id)
    return sessions


def test_recover_releases_a_dead_ps_owners_lease_and_slot(mac, dead_owner, tmp_path, monkeypatch):
    from garuda.interfaces.runtime_cli import cmd_recover
    from garuda.runtime import capacity as capacity_module

    mac["rows"] = [_row(10, "(launchd)", uid=0, start=EARLIER),
                   _row(500, "-zsh TERM=xterm", start=EARLIER),
                   _row(600, "<defunct>", stat="Z"),
                   _row(700, "(loginwindow)", ppid=1, start=EARLIER)]
    sessions = _session(tmp_path)
    leases, capacity, workspace = _hold(tmp_path, dead_owner, monkeypatch)
    assert descendant_scan(dead_owner.to_dict()) == ([], None)
    monkeypatch.setenv("GARUDA_LEASES_DIR", str(tmp_path / "leases"))
    monkeypatch.setattr(capacity_module, "default_capacity_root", lambda: tmp_path / "capacity")
    assert "session crashed:" in cmd_recover(sessions, "crashed")
    assert leases.holders_of(workspace) == []
    assert capacity.all_slots() == []


def test_a_live_carrier_of_the_token_keeps_both(mac, dead_owner, tmp_path, monkeypatch):
    mac["rows"] = [_carrier(dead_owner, 4242)]
    leases, capacity, workspace = _hold(tmp_path, dead_owner, monkeypatch)
    with pytest.raises(LeaseConflictError, match="descendant process.*4242"):
        leases.reclaim_dead(leases.holders_of(workspace)[0])
    with pytest.raises(CapacityError, match="4242"):
        capacity.reclaim_dead("native", "crashed", dead_owner.to_dict())
    assert len(leases.holders_of(workspace)) == 1
    assert capacity.holders("native") == ["crashed"]


@pytest.mark.parametrize("rows, error, why", [
    (None, "no system ps to list processes", "no system ps"),
    # same second as the owner: not provably older
    ([_row(900, "(secret)", start=SAME_SECOND)], None, "live process 900 has an unreadable"),
    ([_row(901, "(child)", ppid=902), _row(902, "(parent)", ppid=1)], None, "live process 901"),
])
def test_an_unproved_scan_refuses_and_names_the_next_step(mac, dead_owner, rows, error, why):
    mac["rows"], mac["error"] = rows or [], error
    survivors, reason = descendant_scan(dead_owner.to_dict())
    assert survivors is None
    assert why in reason and "garuda runtime recover" in reason
    assert "by hand" in reason


def test_scan_ignores_other_users_zombies_and_older_hidden_processes(mac, dead_owner):
    mac["rows"] = [_carrier(dead_owner, 11, uid=os.getuid() + 1),
                   _carrier(dead_owner, 12, stat="Z+"),
                   _row(13, "(hidden)", ppid=14), _row(14, "(older)", start=EARLIER),
                   _row(15, f"python3 echo {LINEAGE_ENV} not-a-token")]
    assert descendant_scan(dead_owner.to_dict()) == ([], None)


def test_an_unreadable_owner_start_or_a_foreign_identity_refuses(mac, monkeypatch):
    survivors, reason = descendant_scan({"pid": 4321, "identity": "ps:garbage py", "pgid": 4321})
    assert survivors is None and "garuda runtime recover" in reason
    # A ps identity read on a /proc host (another host's record) is not scanned with /proc.
    monkeypatch.setattr(recovery, "_use_proc", lambda: True)
    survivors, reason = descendant_scan({"pid": 4321, "identity": f"ps:{START} py", "pgid": 4321})
    assert survivors is None and "garuda runtime recover" in reason


def test_snapshot_refuses_off_macos_and_parses_ps_output(monkeypatch):
    monkeypatch.setattr(sys, "platform", "freebsd14")
    assert ownership._ps_snapshot()[0] is None
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ownership.os.path, "exists", lambda path: path == "/bin/ps")
    out = ("    1     0     0 Ss   Sat Dec 12 09:00:00 2026     /sbin/launchd\n"
           "  501   400   501 S+   Sat Dec  5 10:00:00 2026     python3 a.py HOME=/u\n")
    seen = {}

    def run(argv, **kw):
        seen["argv"], seen["env"] = argv, kw["env"]
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(subprocess, "run", run)
    rows, why = ownership._ps_snapshot()
    assert why is None
    assert rows[1][:4] == (501, 400, 501, "S+")
    assert rows[1][5] == "python3 a.py HOME=/u"
    assert rows[1][4] == _secs("Sat Dec 5 10:00:00 2026")
    assert seen["argv"][:4] == ["/bin/ps", "-A", "-E", "-ww"]
    assert seen["env"]["TZ"] == "UTC" and seen["env"]["LC_ALL"] == "C"
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "junk line\n", ""))
    rows, why = ownership._ps_snapshot()
    assert rows is None and "line 1" in why
    # A value with a newline continues the previous row, so a token after it is still seen.
    wrapped = out + "  print('x')\n   GARUDA_OWNER_LINEAGE=abc HOME=/u\n"
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, wrapped, ""))
    rows, why = ownership._ps_snapshot()
    assert why is None and len(rows) == 2
    assert rows[1][5] == "python3 a.py HOME=/u print('x') GARUDA_OWNER_LINEAGE=abc HOME=/u"
    twice = out + out.splitlines()[1] + "\n"
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, twice, ""))
    rows, why = ownership._ps_snapshot()
    assert rows is None and "twice" in why
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "err"))
    assert ownership._ps_snapshot()[0] is None


def test_doctor_hint_and_recover_refusal_name_the_same_step():
    from garuda.diagnostics import diagnostic

    for code in ("lease.stale", "capacity.stale"):
        fix = diagnostic(code, "x", session="crashed").fix
        assert "garuda runtime recover --session crashed" in fix
        assert "stop the process it names" in fix and "restore `ps`" in fix
    assert "stop any process left from that run" in ownership._NEXT


def _failed_ps_keeps_the_lease(root):
    """A ps that cannot list processes is not proof: recover keeps the lease."""
    from garuda.runtime.recovery import RecoveryError, recover

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recovery, "_use_proc", lambda: False)
        mp.setattr(sys, "platform", "darwin")
        mp.setattr(subprocess, "run",
                   lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "ps: error"))
        child = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        child.wait()
        owner = Owner(pid=child.pid, identity=f"ps:{START} python3.12", pgid=child.pid,
                      epoch="f" * 32)
        sessions = _session(root)
        leases, capacity, workspace = _hold(root, owner, mp)
        try:
            recover(sessions, "crashed", leases=leases, capacity=capacity,
                    release_dead_owner=True)
            refused = None
        except RecoveryError as exc:
            refused = str(exc)
        assert refused and "ps could not list processes" in refused, \
            f"recover with a failed ps: {refused!r}"
        assert len(leases.holders_of(workspace)) == 1, "lease released without proof"


def _failed_ps_reads_as_empty(mp):
    mp.setattr(ownership, "_ps_snapshot", lambda: ([], None))


def test_a_failed_ps_listing_never_proves_descendants_gone(tmp_path):
    from tests.planted_bugs import Fault, assert_catches

    assert_catches(_failed_ps_keeps_the_lease,
                   Fault("failed-ps-reads-as-empty", _failed_ps_reads_as_empty,
                         r"recover with a failed ps: None"), tmp_path)
