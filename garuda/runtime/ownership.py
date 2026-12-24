"""Who owns a lease or a capacity slot, and whether that owner is still alive.

Shared by workspace leases, capacity reservations and the queue (plan task B.0,
issue #157). An owner is a process identified by:

- ``pid``;
- ``identity`` — its start identity from :func:`garuda.runtime.recovery._process_identity`
  (boot id plus start time on Linux, ``ps -o lstart=`` elsewhere), so a reused
  pid is never mistaken for the owner;
- ``pgid`` — its process group; when the owner leads it, a live descendant
  keeps the owner alive;
- ``epoch`` — a random token minted when ownership is taken, so a superseded
  owner's late write can be told apart from the current owner's.

Liveness is three-valued: ``True`` (alive), ``False`` (confirmed dead) and
``None`` (cannot tell). Only ``False`` ever permits taking something over.

Owner death alone does not prove that the owner's descendants are gone: a
child that started its own session survives the owner and may still write.
So an owner stamps a lineage token into its environment (``GARUDA_OWNER_LINEAGE``)
the moment it takes ownership, every process it launches afterwards inherits
it, and :func:`reclaim_refusal` refuses while any live process still carries
the dead owner's token (#676). Linux reads each process's start-time
environment from ``/proc``; a host without ``/proc`` (macOS) reads it from one
``ps -E`` snapshot, so an owner with a ``ps:`` identity can be proved gone there
too (#1157). A process launched with a scrubbed environment is outside that
scan; Garuda's own ACP launches pass the token on explicitly.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from typing import Callable

Liveness = Callable[[dict], "bool | None"]

#: Space-separated lineage tokens of every owner this process descends from.
LINEAGE_ENV = "GARUDA_OWNER_LINEAGE"


@dataclass(frozen=True)
class Owner:
    pid: int
    identity: str
    pgid: int
    epoch: str

    def to_dict(self) -> dict:
        return {"pid": self.pid, "identity": self.identity, "pgid": self.pgid, "epoch": self.epoch}


def current_owner() -> Owner:
    """This process as an owner, with a fresh epoch."""
    from garuda.runtime.recovery import _process_identity

    pid = os.getpid()
    try:
        identity = _process_identity(pid) or "unknown"
    except Exception:
        identity = "unknown"
    _stamp_lineage(pid, identity)
    return Owner(pid=pid, identity=identity, pgid=os.getpgid(pid), epoch=uuid.uuid4().hex)


def host_identity() -> dict | None:
    """This process's host: boot id, pid namespace, machine id and hostname; None off Linux.

    Recorded beside an owner's identity so a later proof can tell "this owner's
    pid is absent here" (dead) from "this owner ran on another host or in another
    pid namespace sharing the store" (unknown): pids, start identities and
    ``/proc`` scans only describe processes of this kernel and pid namespace.
    """
    import socket

    try:
        with open("/proc/sys/kernel/random/boot_id") as handle:
            boot = handle.read().strip()
        pid_ns = os.readlink("/proc/self/ns/pid")
    except OSError:
        return None
    try:
        with open("/etc/machine-id") as handle:
            machine = handle.read().strip() or None
    except OSError:
        machine = None
    if not boot or not pid_ns:
        return None
    return {"boot_id": boot, "pid_ns": pid_ns, "machine_id": machine,
            "hostname": socket.gethostname() or None}


def same_host_refusal(recorded, identities: list) -> str | None:
    """Why ``identities`` cannot be proved processes of this host's pid namespace, or None.

    ``recorded`` is the :func:`host_identity` written when they ran. The same
    boot id is the same running kernel; with the same pid namespace too, an
    absent pid there is an absent process here. A different boot id is this
    host after a reboot only when the machine id and hostname both match (and
    the pid namespace, which only the initial namespace keeps across boots);
    anything else, or anything unrecorded, is unproved. Every identity must be a
    Linux start identity under the recorded boot.
    """
    here = host_identity()
    if here is None:
        return "this host's boot id and pid namespace cannot be read"
    if (not isinstance(recorded, dict)
            or not all(isinstance(recorded.get(key), str) and recorded[key]
                       for key in ("boot_id", "pid_ns"))):
        return "no record names the host and pid namespace it ran in (an older Garuda wrote it)"
    if recorded["pid_ns"] != here["pid_ns"]:
        return (f"it ran in pid namespace {recorded['pid_ns']}, not this one ({here['pid_ns']}), "
                "so its processes cannot be seen from here")
    if recorded["boot_id"] != here["boot_id"] and (
            not here["machine_id"] or recorded.get("machine_id") != here["machine_id"]
            or not here["hostname"] or recorded.get("hostname") != here["hostname"]):
        return ("it ran under another boot of a host that cannot be proved to be this one "
                "(its machine id or hostname differs or is unknown)")
    for who in identities:
        identity = who.get("identity") if isinstance(who, dict) else None
        parts = identity.split(":") if isinstance(identity, str) else []
        if len(parts) != 3 or parts[0] != "linux" or parts[1] != recorded["boot_id"]:
            return (f"process {who.get('pid') if isinstance(who, dict) else '?'} has no Linux "
                    "start identity under that host's boot")
    return None


def lineage_token(pid: object, identity: object) -> str | None:
    """The token an owner's descendants inherit, or None without a usable identity."""
    if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
            or not isinstance(identity, str) or identity in ("", "unknown")):
        return None
    return hashlib.sha256(f"{pid}\0{identity}".encode()).hexdigest()[:24]


def _stamp_lineage(pid: int, identity: str) -> None:
    token = lineage_token(pid, identity)
    if token is None:
        return
    tokens = os.environ.get(LINEAGE_ENV, "").split()
    if token not in tokens:
        os.environ[LINEAGE_ENV] = " ".join([*tokens, token])


#: ``/proc/<pid>/stat`` states of a process that has exited and runs no code.
_EXITED_STATES = frozenset({"Z", "X", "x"})

#: Every refusal of the descendant scan names what to do next (#1157).
_NEXT = ("stop any process left from that run yourself, then run "
         "`garuda runtime recover` again; don't delete lease or capacity records by hand")
_NO_SCAN_WHY = ("its owner has no recorded start identity this host can scan for "
                "(a /proc identity on Linux, a ps identity elsewhere)")
_NO_SCAN = f"{_NO_SCAN_WHY}; {_NEXT}"


def _then(why: str, next_step: str | None) -> str:
    return f"{why}; {next_step}" if next_step else why


def surviving_descendants(owner: dict) -> list[int] | None:
    """Live processes that inherited ``owner``'s lineage token.

    Reads each same-user process's start-time environment from ``/proc``.
    An owner from an earlier boot has none. A process that has exited (a
    zombie, state ``Z``, or ``X``) runs no code and is skipped: its
    ``environ`` is unreadable, and any live child of it is a separate process
    that is scanned on its own. A live same-user process whose environment is
    unreadable (a non-dumpable one, such as an sshd session) is ruled out
    only when it, or a live ancestor of it below init, started before the
    owner; an orphan reparented to init has no such ancestor. (A non-dumpable
    orphan reparented to an older subreaper, such as ``systemd --user``, is
    outside the scan.) A process caught inside ``execve`` is read once its new
    environment is in place (:func:`_start_environ`). ``None`` means the scan is impossible or inconclusive
    (no ``/proc``, no Linux owner identity, or an unexplained unreadable live
    process), so descendant cleanup stays unproved; :func:`descendant_scan`
    also says why.
    """
    return descendant_scan(owner)[0]


def descendant_scan(owner: dict) -> tuple[list[int] | None, str | None]:
    """:func:`surviving_descendants` plus, when it is ``None``, the reason."""
    return _scan(lineage_token(owner.get("pid"), owner.get("identity")),
                 owner.get("identity"), _NEXT)


def token_scan(token: str, identity: str) -> tuple[list[int] | None, str | None]:
    """Live same-user processes whose start environment carries ``token``, or None and why.

    ``identity`` is a start identity (``linux:`` or ``ps:``) that floors the
    "started before" rule for a process whose environment is unreadable. A
    flow run scans its own lineage token with Garuda's own identity (#1218);
    :func:`descendant_scan` scans a dead owner's. A reason names no next step:
    the caller says what to do (:func:`descendant_scan` adds ``garuda runtime
    recover``'s).
    """
    return _scan(token, identity, None)


def _scan(token, identity, next_step: str | None) -> tuple[list[int] | None, str | None]:
    """:func:`token_scan`, with ``next_step`` appended to the reasons that name one."""
    from garuda.runtime.recovery import _linux_stat, _use_proc

    if token is not None and identity.startswith("ps:") and not _use_proc():
        return _ps_descendant_scan(identity, token, next_step)
    if (token is None or not os.path.isfile("/proc/self/environ")
            or not identity.startswith("linux:") or identity.count(":") != 2):
        return None, _then(_NO_SCAN_WHY, next_step)
    _, boot_id, start = identity.split(":")
    try:
        owner_start = int(start)
        with open("/proc/sys/kernel/random/boot_id") as handle:
            current_boot = handle.read().strip()
    except (OSError, ValueError):
        return None, _then(_NO_SCAN_WHY, next_step)
    if boot_id and current_boot and boot_id != current_boot:
        return [], None  # nothing started before this boot is still running
    uid = os.getuid()
    needle = f"{LINEAGE_ENV}=".encode()
    found = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return None, "cannot list /proc"
    for name in entries:
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            if _exited(pid, _linux_stat):
                continue  # a zombie runs no code and cannot write (#731)
            environ = _start_environ(pid, _linux_stat)
        except (FileNotFoundError, ProcessLookupError):
            continue  # exited while scanning
        except OSError:
            # A non-dumpable process: its environment is private even to
            # its own user. It is ruled out when it, or a live ancestor below
            # init, started before the owner (every live ancestor of an
            # orphaned descendant below its reaper started after the owner),
            # or when it has exited meanwhile. A process inside ``execve`` is
            # non-dumpable for a moment, so it is read again.
            if _older_lineage(pid, owner_start, _linux_stat):
                continue
            try:
                environ = _reread_environ(pid, _linux_stat)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                if _exited(pid, _linux_stat):
                    continue
                return None, (f"live process {pid} has an unreadable environment and "
                              "cannot be ruled out as a descendant")
        for entry in environ.split(b"\0"):
            if entry.startswith(needle) and token in entry[len(needle):].decode(
                    "utf-8", "replace").split():
                found.append(pid)
                break
    return sorted(found), None


#: How long an empty ``/proc/<pid>/environ`` of a live process is re-read
#: before it is believed (#1176).
_EXEC_SETTLE_SEC = 2.0
#: ``PF_KTHREAD`` in the flags field of ``/proc/<pid>/stat``.
_PF_KTHREAD = 0x00200000


def _start_environ(pid: int, stat) -> bytes:
    """``/proc/<pid>/environ``, waiting out an ``execve`` still in progress (#1176).

    Until ``execve`` has laid out the new image's stack, the kernel serves an
    empty environment for it, so a descendant launched a moment ago reads as
    one without the lineage token and a dead owner's lease or slot could be
    reclaimed under it. (Before the new image is installed the process still
    shows its parent's start-time environment, which carries the token
    whenever that parent was launched with it.) A running user process almost
    never has an empty environment, so an empty read is re-read until it is
    not, the process has exited, or it is a kernel thread (which has none);
    only after :data:`_EXEC_SETTLE_SEC` is an empty environment believed.
    Errors reading the file propagate to the caller.
    """
    import time

    deadline = time.monotonic() + _EXEC_SETTLE_SEC
    delay = 0.001
    while True:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            environ = handle.read()
        if environ or _without_environ(pid, stat) or time.monotonic() >= deadline:
            return environ
        time.sleep(delay)
        delay = min(delay * 2, 0.05)


def _reread_environ(pid: int, stat) -> bytes:
    """:func:`_start_environ` of a live process whose environment read was refused.

    While ``execve`` installs a new image the process is non-dumpable, so a
    read of its ``/proc/<pid>/environ`` fails with ``EACCES`` until the kernel
    marks the new image dumpable again. A scan that met any same-user
    ``execve`` (another test, a CI runner step) took that as an unreadable
    process and was inconclusive. The read is retried until it succeeds, the
    process exits, or :data:`_EXEC_SETTLE_SEC` passes; then the last error
    propagates, so a process that stays non-dumpable is still reported.
    """
    import time

    deadline = time.monotonic() + _EXEC_SETTLE_SEC
    delay = 0.001
    while True:
        time.sleep(delay)
        try:
            return _start_environ(pid, stat)
        except (FileNotFoundError, ProcessLookupError):
            raise
        except OSError:
            if _exited(pid, stat) or time.monotonic() >= deadline:
                raise
        delay = min(delay * 2, 0.05)


def _without_environ(pid: int, stat) -> bool:
    """Whether ``pid`` has no environment to wait for: it exited, or is a kernel thread."""
    from garuda.runtime.recovery import RecoveryError

    if _exited(pid, stat):
        return True
    try:
        return bool(int(stat(pid)[7]) & _PF_KTHREAD)
    except (RecoveryError, OSError, TypeError, ValueError, IndexError):
        return False


def _ps_start(fields: list[str]) -> int | None:
    """Seconds since the epoch of a C-locale, UTC ``ps -o lstart`` value, or None."""
    import calendar
    import time

    if len(fields) != 5:
        return None
    try:
        return calendar.timegm(time.strptime(" ".join(fields), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def _ps_snapshot() -> tuple[list[tuple[int, int, int, str, int, str]] | None, str | None]:
    """Every process as ``(pid, ppid, uid, stat, start, command)``, or None and why.

    One macOS ``ps -A -E -ww`` run under C/UTC, so ``command`` is the process's
    arguments followed by its start-time environment. BSD ``ps`` prints
    ``(name)`` instead when it cannot read them; :func:`_ps_descendant_scan`
    treats that as unreadable. A line that is not a process row continues the
    previous row's command (a value with a newline in it); one before any row,
    or a pid listed twice, refuses. Other platforms' ``ps`` spell the
    environment flag differently, so they are not scanned. Any failure is
    None, never an empty table.
    """
    import subprocess
    import sys

    from garuda.runtime.recovery import _PS_CANDIDATES

    if sys.platform != "darwin":
        return None, f"this platform ({sys.platform}) has neither /proc nor a known ps environment listing"
    ps = next((path for path in _PS_CANDIDATES if os.path.exists(path)), None)
    if ps is None:
        return None, "no system ps to list processes"
    argv = [ps, "-A", "-E", "-ww"]
    for column in ("pid", "ppid", "uid", "stat", "lstart", "command"):
        argv += ["-o", f"{column}="]
    try:
        result = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                                timeout=30,
                                env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"ps could not list processes: {exc}"
    if result.returncode != 0 or not result.stdout.strip():
        return None, f"ps could not list processes (exit {result.returncode})"
    rows: list[tuple[int, int, int, str, int, str]] = []
    for number, line in enumerate(result.stdout.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split(None, 9)
        start = _ps_start(parts[4:9]) if len(parts) >= 9 else None
        try:
            pid, ppid, uid = int(parts[0]), int(parts[1]), int(parts[2])
        except (ValueError, IndexError):
            start = None
        if start is None:
            if not rows:
                return None, (f"ps output line {number} is not a process row Garuda can "
                              f"parse: {line[:80]!r}")
            # An argument or environment value with a newline in it: the rest
            # of the previous process's command, so its token is still seen.
            *head, command = rows[-1]
            rows[-1] = (*head, f"{command} {line.strip()}")
            continue
        if any(row[0] == pid for row in rows):
            return None, f"ps listed process {pid} twice (output line {number})"
        rows.append((pid, ppid, uid, parts[3], start, parts[9] if len(parts) > 9 else ""))
    return rows, None


def _ps_descendant_scan(identity: str, token: str,
                        next_step: str | None = _NEXT) -> tuple[list[int] | None, str | None]:
    """:func:`descendant_scan` from one ``ps`` snapshot, on a host without ``/proc`` (#1157).

    Mirrors the ``/proc`` scan: same-user processes only, exited (zombie)
    ones skipped, a process whose environment carries the owner's lineage
    token is a survivor. A live same-user process whose arguments and
    environment ps cannot show is ruled out only when it, or a live ancestor
    of it below launchd, started strictly before the owner (``lstart`` has
    one-second resolution, so the same second is not "before").
    """
    owner_start = _ps_start(identity[len("ps:"):].split()[:5])
    if owner_start is None:
        return None, _then("its owner's recorded start time cannot be read", next_step)
    rows, why = _ps_snapshot()
    if rows is None:
        return None, _then(why, next_step)
    table = {pid: (ppid, start) for pid, ppid, _uid, _stat, start, _command in rows}

    def older(pid: int) -> bool:
        for _depth in range(256):
            if pid <= 1 or pid not in table:
                return False
            ppid, start = table[pid]
            if start < owner_start:
                return True
            pid = ppid
        return False

    uid = os.getuid()
    needle = f"{LINEAGE_ENV}="
    found = []
    for pid, _ppid, row_uid, stat, _start, command in rows:
        if row_uid != uid or stat.startswith("Z"):
            continue
        text = command.strip()
        if not text or (text.startswith("(") and text.endswith(")")):
            if older(pid):
                continue
            return None, _then(f"live process {pid} has an unreadable environment and "
                               "cannot be ruled out as a descendant", next_step)
        at = text.find(needle)
        if at >= 0 and token in text[at + len(needle):].split():
            found.append(pid)
    return sorted(found), None


def _exited(pid: int, stat) -> bool:
    """Whether ``pid`` is gone or has wholly exited; False when unsure.

    A zombie thread-group leader can still have running threads (its main
    thread called ``pthread_exit``), so every thread must have exited too.
    """
    from garuda.runtime.recovery import RecoveryError

    try:
        fields = stat(pid)
    except (RecoveryError, OSError):
        return False
    if fields is None:
        return True
    if len(fields) < 2 or fields[1] not in _EXITED_STATES:
        return False
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except FileNotFoundError:
        return True  # reaped meanwhile
    except OSError:
        return False
    for tid in tids:
        try:
            with open(f"/proc/{pid}/task/{tid}/stat", encoding="utf-8",
                      errors="replace") as handle:
                text = handle.read()
        except FileNotFoundError:
            continue  # that thread is gone
        except OSError:
            return False
        state = text[text.rfind(")") + 2:].split()[:1]
        if not state or state[0] not in _EXITED_STATES:
            return False
    return True


def _older_lineage(pid: int, owner_start: int, stat) -> bool:
    """Whether ``pid`` or a live ancestor of it below init started before ``owner_start``."""
    from garuda.runtime.recovery import RecoveryError

    for _depth in range(256):
        if pid <= 1:
            return False
        try:
            fields = stat(pid)
            if fields is None:
                return False
            if int(fields[20]) < owner_start:
                return True
            pid = int(fields[2])
        except (RecoveryError, OSError, ValueError, IndexError):
            return False
    return False


def reclaim_refusal(owner: dict, *, quarantined: bool = False,
                    liveness: Liveness | None = None,
                    scan_descendants: bool = True) -> str | None:
    """Why a lease or slot held by ``owner`` cannot be reclaimed, or None if it can.

    Reclaim needs proof, never a guess: the holder was not quarantined by its
    owner, the owner is confirmed dead by identity (pid gone, or reused by
    another process; a group it led is empty) and no live process still
    carries its lineage token. A live owner is never evicted.
    ``scan_descendants=False`` is only a pre-check; reclaim always scans.
    """
    if quarantined:
        return ("its owner quarantined it because cleanup or a recorded phase was "
                "not reconciled")
    state = (liveness or owner_liveness)(owner)
    if state is True:
        return f"its owner (pid {owner.get('pid')}) or its process group is still running"
    if state is not False:
        return f"its owner's (pid {owner.get('pid')}) liveness cannot be determined"
    if not scan_descendants:
        return None
    survivors, why = descendant_scan(owner)
    if survivors is None:
        return f"its owner is dead but its descendants cannot be inspected ({why})"
    if survivors:
        return ("its owner is dead but descendant process(es) "
                f"{', '.join(map(str, survivors))} are still running")
    return None


def owner_liveness(owner: dict) -> bool | None:
    """True = alive, False = confirmed dead, None = unknown.

    A live pid whose start identity differs from the recorded one has been
    reused by another process, so the recorded owner is dead. A record
    without an identity (written before identities were kept) can only be
    proven dead, never proven alive.
    """
    from garuda.runtime.recovery import _process_identity, _process_live, same_process

    pid = owner.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    recorded = owner.get("identity")
    try:
        live = _process_live(pid)
    except Exception:
        return None
    if live is None:
        return None
    if live:
        if not isinstance(recorded, str) or recorded in ("", "unknown"):
            return None
        try:
            current = _process_identity(pid)
        except Exception:
            return None
        if current is None:
            return None
        return same_process(recorded, current)
    # The leader is gone. Its process group says something about its
    # descendants only when it led that group; otherwise the group is shared
    # with unrelated processes (a shell, a test runner) and proves nothing.
    pgid = owner.get("pgid")
    if isinstance(pgid, int) and not isinstance(pgid, bool) and pgid == pid and pgid > 1:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return None
        # A zombie leader (exited, not yet reaped by its parent, #884) keeps its
        # group in existence; only a member still running keeps the owner alive.
        return group_running(pgid)
    return False


def group_running(pgid: int) -> bool:
    """Whether process group ``pgid`` has a member that has not wholly exited.

    ``killpg(pgid, 0)`` also succeeds on a group whose only members are zombies.
    True when the group cannot be inspected, so a caller never evicts on a guess.
    """
    from garuda.runtime.recovery import RecoveryError, _linux_stat, _use_proc

    if not _use_proc():
        return _ps_group_running(pgid)
    try:
        entries = os.listdir("/proc")
    except OSError:
        return True
    for name in entries:
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            fields = _linux_stat(pid)
        except (RecoveryError, OSError):
            return True
        if fields is None or len(fields) < 4:
            continue  # exited while scanning
        if fields[3] == str(pgid) and not _exited(pid, _linux_stat):
            return True
    return False


def _ps_group_running(pgid: int) -> bool:
    import subprocess

    try:
        result = subprocess.run(["ps", "-A", "-o", "pgid=", "-o", "stat="], capture_output=True,
                                text=True, timeout=10, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return True
    if result.returncode != 0:
        return True
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == str(pgid) and not parts[1].startswith("Z"):
            return True
    return False
