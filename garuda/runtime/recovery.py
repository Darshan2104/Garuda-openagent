"""Cancellation boundaries and crash recovery (P0.19, issue #29).

Cancellation lands at turn, switch, or process boundaries — never mid-turn —
and every interrupted session restarts from a classified state, never a guess:

- a crash mid-run resumes from its checkpoints;
- a failed or cancelled switch resumes the retained source;
- a prepared-but-unacknowledged switch rolls back before resuming;
- orphan agent child processes whose persisted identity still matches are
  reaped and verified dead;
- ambiguous terminal state refuses recovery instead of inventing an outcome.

Source state is retained until the target acknowledges (the handoff machine
enforces that); recovery only ever marks the failed attempt, never the source.
A bare process exit is evidence of nothing — only an accepted completion
verdict marks success, so exit codes alone never flip a session to successful.

Process safety is a guardrail, not a sandbox. Recovery signals a process only
when a persisted record says Garuda launched it for this session, the owning
Garuda process is gone, no live workspace lease names the session, and the
PID's current start time and command still equal what was recorded at launch.
Signals go to the child's own process group; descendants that left that group
(`setsid`, daemonised helpers) are outside what recovery can find or kill.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from garuda.runtime.protocol import AgentRuntimeError

#: Upper bound on waiting for a SIGKILLed group leader to disappear. SIGKILL
#: delivery is asynchronous: the leader is routinely still visible (or a
#: zombie awaiting its new parent) for a moment after `killpg` returns.
REAP_TIMEOUT_SEC = 3.0
REAP_POLL_SEC = 0.02
#: Cancellation audit entries kept per session (append-only, oldest dropped).
MAX_CANCELLATIONS = 50

#: A handoff target's child recorded at launch, before ownership moves.
PREPARED_CHILD_STATE = "prepared"
#: Child record states `recover()` may signal after its identity gates.
_SIGNAL_CANDIDATE_STATES = frozenset({"live", PREPARED_CHILD_STATE})

_PS_CANDIDATES = ("/bin/ps", "/usr/bin/ps")


class RecoverySource(Protocol):
    """Read authority retained by the caller; mutation stays with SessionStore."""

    def load_meta(self, session_id: str) -> dict: ...
    def load_unified(self, session_id: str) -> Any: ...
    def load_messages(self, session_id: str) -> list: ...
    def load_event_trail(self, session_id: str) -> str | None: ...


class RestartState(str, Enum):
    RESUMABLE = "resumable"
    ROLLED_BACK = "rolled_back"
    AMBIGUOUS = "ambiguous"
    #: The active segment is an external runtime (an acknowledged handoff or
    #: an ACP run). Its children are recovered like any other, but the native
    #: loop never resumes it: ownership only moves by an explicit handoff.
    EXTERNAL = "external"
    #: A flow parent (``kind: flow``), recovered only by ``garuda runtime
    #: recover``; it continues with ``garuda flow resume``, never a native resume.
    FLOW = "flow"


@dataclass(frozen=True)
class RecoveryReport:
    session_id: str
    state: RestartState
    resume_session_id: str
    reaped_pids: tuple[int, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def success_claim(self) -> bool:
        """Recovery never claims success. Only an accepted completion does."""
        return False


class RecoveryError(Exception):
    """Recovery refused: ambiguous terminal state or an unreapable child."""


class ProcessIdentityUnavailable(RecoveryError):
    """A process identity probe failed; the answer is unknown, not 'gone'."""


class CancellationAuditError(RecoveryError, AgentRuntimeError):
    """The cancellation happened, but its audit record could not be persisted.

    Raised only after the runtime has already cancelled or closed, so an audit
    failure never keeps work running; callers still learn the trail is short.
    """


def _validate_pid(pid: object) -> int:
    """Accept only a safe, concrete child/process-group leader id.

    PID 0 addresses the caller's process group and negative values have
    similarly broad signal semantics. Recovery may only signal an explicitly
    recorded positive child that is not Garuda itself or its current group.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        raise RecoveryError(f"invalid persisted child pid {pid!r}")
    if pid in {os.getpid(), os.getpgrp()}:
        raise RecoveryError(f"refusing to signal Garuda's own pid/process group {pid}")
    return pid


# -- process identity ---------------------------------------------------------


def _linux_stat(pid: int) -> list[str] | None:
    """Fields of /proc/<pid>/stat from field 3 (state) on; None when gone."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError as exc:
        raise ProcessIdentityUnavailable(f"cannot read /proc/{pid}/stat: {exc}") from exc
    open_paren, close_paren = text.find("("), text.rfind(")")
    if open_paren < 0 or close_paren < open_paren:
        raise ProcessIdentityUnavailable(f"unparseable /proc/{pid}/stat")
    return [text[open_paren + 1 : close_paren], *text[close_paren + 2 :].split()]


def _run_ps(pid: int, *columns: str) -> str:
    """Run the system `ps` for one pid with a fixed locale and time zone."""
    ps = next((path for path in _PS_CANDIDATES if os.path.exists(path)), None)
    if ps is None:
        raise ProcessIdentityUnavailable("no system ps to read process identity")
    argv = [ps]
    for column in columns:
        argv += ["-o", f"{column}="]
    argv += ["-p", str(pid)]
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=10,
            env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProcessIdentityUnavailable(f"ps failed for pid {pid}: {exc}") from exc
    return result.stdout.strip()


def _use_proc() -> bool:
    return os.path.isfile("/proc/self/stat")


def _process_identity(pid: int) -> str | None:
    """A PID-reuse-resistant identity: start time plus, where stable, the
    exec-time command name.

    Returns None when no such process exists and raises
    `ProcessIdentityUnavailable` when the probe itself fails (indeterminate).
    Linux reads `/proc/<pid>/stat` (boot id plus starttime in ticks since boot);
    other POSIX hosts use `ps -o lstart= -o ucomm=` under C/UTC. Only names the
    process cannot rewrite are used: `/proc` comm and macOS `comm` follow
    `prctl(PR_SET_NAME)` / argv[0] (Node's `process.title`), so a child that
    renames itself would be misread as a recycled PID and left running. A PID
    the OS recycled — or the same program started later — still yields a
    different start time.
    """
    if _use_proc():
        fields = _linux_stat(pid)
        if fields is None:
            return None
        if len(fields) < 21:
            raise ProcessIdentityUnavailable(f"short /proc/{pid}/stat")
        try:
            boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            boot_id = ""
        # starttime is stat field 22 (fields[20]). comm (fields[0]) is left
        # out: the process can change it with prctl(PR_SET_NAME).
        return f"linux:{boot_id}:{fields[20]}"
    out = _run_ps(pid, "lstart", "ucomm")
    if not out:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except OSError as exc:
            raise ProcessIdentityUnavailable(f"pid {pid} is not inspectable: {exc}") from exc
        raise ProcessIdentityUnavailable(f"ps returned no identity for live pid {pid}")
    return "ps:" + " ".join(out.split())


def same_process(recorded: str | None, current: str | None) -> bool:
    """Whether two identities of one pid name the same process.

    Equal strings do. A ``ps:`` identity ends with the executable's name, which a process can
    legitimately change by re-executing itself without changing pid or start time (macOS's
    ``python3.12`` stub becomes ``Python`` inside the framework), so a launcher that records the
    identity right after spawning would never match the running worker. For those, the start
    time (the first five fields of ``lstart``) decides; Linux identities (boot id plus start
    ticks) are compared exactly."""
    if not recorded or not current:
        return False
    if recorded == current:
        return True
    if recorded.startswith("ps:") and current.startswith("ps:"):
        start = recorded.split()[:5]
        return len(start) == 5 and start == current.split()[:5]
    return False


def _is_zombie(pid: int) -> bool:
    """True for an exited process that only awaits reaping by its parent.

    A zombie can run nothing, and `kill(pid, 0)` still succeeds on it. Probe
    failures answer False, so the caller keeps treating the pid as live (and
    therefore still requires proof of death) rather than assuming it gone.
    """
    try:
        if _use_proc():
            fields = _linux_stat(pid)
            return bool(fields) and len(fields) > 1 and fields[1] == "Z"
        return _run_ps(pid, "stat").startswith("Z")
    except RecoveryError:
        return False


def _process_live(pid: int) -> bool | None:
    """Probe one pid. True = live, False = dead, None = indeterminate.

    `ProcessLookupError` means dead, and so does a zombie. `PermissionError`
    (or any other `OSError`) means the process may be alive under another
    owner — declaring it dead would be a guess, so it is indeterminate and the
    caller must refuse without operator action.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return None
    return not _is_zombie(pid)


def _read_identity(identify: Callable[[int], str | None], pid: int) -> str:
    try:
        identity = identify(pid)
    except RecoveryError as exc:
        raise RecoveryError(f"cannot read identity of pid {pid}: {exc}") from exc
    if not isinstance(identity, str) or not identity:
        raise RecoveryError(f"cannot read identity of pid {pid}; refusing to record it")
    return identity


# -- persisted child records ---------------------------------------------------


def _children(meta: dict) -> list:
    children = meta.get("runtime_children", [])
    if not isinstance(children, list):
        raise RecoveryError("persisted runtime children must be a list")
    return list(children)


def record_child(
    store,
    session_id: str,
    *,
    runtime_id: str,
    pid: int,
    process_group: int | None = None,
    identify: Callable[[int], str | None] = _process_identity,
) -> None:
    """Record a Garuda-launched child bound to this persisted session.

    This is the only source `recover()` consults in production. The record
    binds the runtime identity to a known unified segment, and captures two
    process identities (start time + command): the child's, so a later
    restart never signals a recycled PID, and the owning Garuda process's, so
    recovery refuses while that owner is still alive. A child whose identity
    cannot be read is refused rather than launched unrecoverable.
    """
    pid = _validate_pid(pid)
    process_group = _validate_pid(process_group if process_group is not None else pid)
    if process_group != pid:
        raise RecoveryError("recorded child must lead its own isolated process group")
    unified = store.load_unified(session_id)
    if runtime_id not in {segment.runtime_id for segment in unified.segments}:
        raise RecoveryError(
            f"child runtime {runtime_id!r} is not bound to session {session_id}"
        )
    owner_pid = os.getpid()
    entry = {
        "session_id": session_id,
        "runtime_id": runtime_id,
        "pid": pid,
        "process_group": process_group,
        "identity": _read_identity(identify, pid),
        "owner": {"pid": owner_pid, "identity": _read_identity(identify, owner_pid)},
        "state": "live",
    }

    def _append_or_promote(meta: dict) -> dict:
        children = _children(meta)
        for index, child in enumerate(children):
            if (
                isinstance(child, dict)
                and child.get("state") == PREPARED_CHILD_STATE
                and child.get("pid") == pid
                and child.get("runtime_id") == runtime_id
            ):
                # A handoff target recorded at launch is now bound: promote
                # the same record so one child never has two entries. The
                # identity must still be the one captured at launch.
                if child.get("identity") != entry["identity"]:
                    raise RecoveryError(
                        f"prepared child {pid} changed identity before binding; refusing"
                    )
                children[index] = entry
                return {"runtime_children": children}
        return {"runtime_children": [*children, entry]}

    store.mutate_meta(session_id, _append_or_promote)


def record_prepared_child(
    store,
    session_id: str,
    *,
    runtime_id: str,
    pid: int,
    process_group: int | None = None,
    identify: Callable[[int], str | None] = _process_identity,
) -> None:
    """Record a handoff target's child the moment it is launched.

    A handoff target starts before ownership moves, so it has no segment in
    the session yet and cannot be recorded `live`. Without a record, a Garuda
    crash before the acknowledgement leaves an ACP child that no record
    names. This `prepared` record is bound to the handoff attempt instead:
    it is accepted only while the handoff is `prepared` for exactly this
    target runtime, which is appended to the session's `prepared_targets`.
    `record_child` promotes it to `live` once the target is bound;
    `recover()` reaps it under the same owner, lease, and identity gates as
    a live child.
    """
    pid = _validate_pid(pid)
    process_group = _validate_pid(process_group if process_group is not None else pid)
    if process_group != pid:
        raise RecoveryError("recorded child must lead its own isolated process group")
    owner_pid = os.getpid()
    entry = {
        "session_id": session_id,
        "runtime_id": runtime_id,
        "pid": pid,
        "process_group": process_group,
        "identity": _read_identity(identify, pid),
        "owner": {"pid": owner_pid, "identity": _read_identity(identify, owner_pid)},
        "state": PREPARED_CHILD_STATE,
    }

    def _append(meta: dict) -> dict:
        # Checked inside the locked write so a concurrent handoff write
        # cannot land between the check and the record.
        handoff = meta.get("handoff") or {}
        if handoff.get("state") != "prepared" or handoff.get("target_runtime") != runtime_id:
            raise RecoveryError(
                f"child runtime {runtime_id!r} is not the prepared handoff target of "
                f"session {session_id}"
            )
        targets = _prepared_targets(meta)
        if runtime_id not in targets:
            targets.append(runtime_id)
        # `prepared_targets` is append-only: a later handoff attempt that
        # names another target must not unbind a record still `prepared`.
        return {
            "runtime_children": [*_children(meta), entry],
            "prepared_targets": targets,
        }

    store.mutate_meta(session_id, _append)


def _prepared_targets(meta: dict) -> list:
    targets = meta.get("prepared_targets", [])
    if not isinstance(targets, list) or any(not isinstance(t, str) for t in targets):
        raise RecoveryError("persisted prepared targets must be a list of runtime ids")
    return list(targets)


def refresh_prepared_child(
    store,
    session_id: str,
    *,
    runtime_id: str,
    pid: int,
    identify: Callable[[int], str | None] = _process_identity,
) -> None:
    """Re-capture a prepared child's identity once its agent is running.

    The launch-time identity can be a launcher's: a shebang script or `env`
    wrapper execs the real agent, and the command half of the identity then
    changes. After the ACP handshake the agent itself answered, so its
    identity is the one recovery must match. A crash before this refresh
    leaves a mismatched identity, which recovery treats as a reused PID and
    never signals — safe, though the orphan is not reaped.
    """
    pid = _validate_pid(pid)
    identity = _read_identity(identify, pid)

    def _refresh(meta: dict) -> dict:
        children = _children(meta)
        for index, child in enumerate(children):
            if (
                isinstance(child, dict)
                and child.get("state") == PREPARED_CHILD_STATE
                and child.get("pid") == pid
                and child.get("runtime_id") == runtime_id
            ):
                children[index] = {**child, "identity": identity}
                return {"runtime_children": children}
        raise RecoveryError(f"no prepared child {pid} to refresh")

    store.mutate_meta(session_id, _refresh)


class PreparedChildRecorder:
    """The narrow hook a handoff hands its target before starting it.

    The target calls `launched(pid)` right after its process exists,
    `running(pid)` once the agent has answered its handshake, and
    `exited(pid)` once it has reaped a child that was never bound. It gets
    no store and no other session access.
    """

    def __init__(
        self,
        store,
        session_id: str,
        runtime_id: str,
        *,
        identify: Callable[[int], str | None] = _process_identity,
    ) -> None:
        self._store = store
        self._session_id = session_id
        self._runtime_id = runtime_id
        self._identify = identify

    def launched(self, pid: int) -> None:
        record_prepared_child(
            self._store,
            self._session_id,
            runtime_id=self._runtime_id,
            pid=pid,
            process_group=pid,
            identify=self._identify,
        )

    def running(self, pid: int) -> None:
        refresh_prepared_child(
            self._store,
            self._session_id,
            runtime_id=self._runtime_id,
            pid=pid,
            identify=self._identify,
        )

    def exited(self, pid: int) -> None:
        _retire(self._store, self._session_id, {pid: "exited"})


def _retire(store, session_id: str, outcomes: dict[int, str]) -> None:
    """Flip `live`/`prepared` records for the given pids to their end state."""

    def _flip(meta: dict) -> dict:
        updated = []
        for child in _children(meta):
            if (
                isinstance(child, dict)
                and child.get("state", "live") in _SIGNAL_CANDIDATE_STATES
                and child.get("pid") in outcomes
            ):
                child = {**child, "state": outcomes[child["pid"]]}
            updated.append(child)
        return {"runtime_children": updated}

    store.mutate_meta(session_id, _flip)


def record_child_exit(store, session_id: str, *, pid: int) -> None:
    """Retire a recorded child after Garuda itself reaped it.

    Only `live` records are signal candidates. A record left `live` (Garuda
    crashed between reaping and this write) is safe only because recovery
    re-checks the persisted process identity before any signal.
    """
    _retire(store, session_id, {pid: "exited"})


def _live_children(store, session_id: str) -> list[dict]:
    """Load only well-formed signal candidates recorded by Garuda itself.

    Candidates are `live` children and `prepared` handoff-target children. A
    live child must be bound to a session segment; a prepared child may
    instead be bound to a runtime in the append-only `prepared_targets` list,
    because its segment is appended only when the handoff is acknowledged.
    """
    meta = store.load_meta(session_id)
    children = _children(meta)
    unified = store.load_unified(session_id)
    runtime_ids = {segment.runtime_id for segment in unified.segments}
    prepared_targets = set(_prepared_targets(meta))
    live: list[dict] = []
    for child in children:
        if not isinstance(child, dict):
            raise RecoveryError("persisted runtime child must be a mapping")
        state = child.get("state", "live")
        if state not in _SIGNAL_CANDIDATE_STATES:
            continue
        if child.get("session_id") != session_id:
            raise RecoveryError("persisted runtime child has a mismatched session identity")
        runtime_id = child.get("runtime_id")
        bound = isinstance(runtime_id, str) and (
            runtime_id in runtime_ids
            or (state == PREPARED_CHILD_STATE and runtime_id in prepared_targets)
        )
        if not bound:
            raise RecoveryError("persisted runtime child is not bound to a session runtime")
        pid = _validate_pid(child.get("pid"))
        process_group = _validate_pid(child.get("process_group"))
        if process_group != pid:
            raise RecoveryError("persisted child must lead its isolated process group")
        identity = child.get("identity")
        if not isinstance(identity, str) or not identity:
            raise RecoveryError(f"persisted child {pid} has no process identity; refusing")
        owner = child.get("owner")
        if (
            not isinstance(owner, dict)
            or isinstance(owner.get("pid"), bool)
            or not isinstance(owner.get("pid"), int)
            or owner["pid"] <= 0
            or not isinstance(owner.get("identity"), str)
            or not owner["identity"]
        ):
            raise RecoveryError(f"persisted child {pid} has no owner identity; refusing")
        live.append(child)
    return live


def _recorded_child_pids(store, session_id: str) -> list[int]:
    """PIDs of the well-formed live child records (signal candidates)."""
    return [child["pid"] for child in _live_children(store, session_id)]


def audit_terminal(events: list) -> bool:
    """True when terminal state is unambiguous: at most one terminal event,
    and when present it is the last event in the trail."""
    terminal = [i for i, e in enumerate(events) if e.is_terminal()]
    if not terminal:
        return True
    return len(terminal) == 1 and terminal[0] == len(events) - 1


def _reap_group(pid: int) -> None:
    """SIGKILL a recorded child's process group — only while it still leads it.

    The caller has already matched the pid's persisted start-time/command
    identity; leading its own group is a second, cheap consistency check
    (Garuda launches every ACP child with `start_new_session`).
    """
    try:
        group = os.getpgid(pid)
    except ProcessLookupError:
        return
    except OSError as exc:
        raise RecoveryError(
            f"cannot confirm process group of child {pid}: {exc}; refusing"
        ) from exc
    if group != pid:
        raise RecoveryError(
            f"pid {pid} no longer leads its recorded process group; refusing to signal"
        )
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        raise RecoveryError(f"could not signal child group {pid}: {exc}") from exc


def _await_death(
    pid: int,
    is_alive: Callable[[int], bool | None],
    timeout: float,
) -> None:
    """Poll until `pid` is observed dead; bounded, fail-closed otherwise."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        state = is_alive(pid)
        if state is None:
            raise RecoveryError(
                f"child process {pid} has indeterminate liveness after reaping; "
                "refusing without operator action"
            )
        if not state:
            return
        if time.monotonic() >= deadline:
            raise RecoveryError(f"child process {pid} survived reaping; refusing")
        time.sleep(REAP_POLL_SEC)


def reap_orphans(
    pids: list[int],
    *,
    is_alive: Callable[[int], bool | None],
    reap: Callable[[int], None],
    timeout: float = REAP_TIMEOUT_SEC,
) -> tuple[int, ...]:
    """Kill pids through `reap` and verify each one dead within `timeout`.

    A verification primitive with no identity check of its own, so `reap` has
    no default: production signalling goes through `recover()`, which gates
    every pid on its persisted identity and owner first. Indeterminate
    liveness refuses until an operator confirms the process is gone.
    """
    reaped: list[int] = []
    for pid in pids:
        pid = _validate_pid(pid)
        alive = is_alive(pid)
        if alive is None:
            raise RecoveryError(
                f"child process {pid} has indeterminate liveness; "
                "refusing without operator action"
            )
        if not alive:
            continue
        reap(pid)
        _await_death(pid, is_alive, timeout)
        reaped.append(pid)
    return tuple(reaped)


def audit_core_trail(
    path: str | Path, *, read_text: Callable[[], str | None] | None = None,
) -> bool:
    """True when the persisted core trail is unambiguous: no malformed lines,
    at most one `session_end`, and nothing substantive after it.

    A missing trail is unambiguous (nothing to contradict). A torn or
    foreign line is malformed and blocks recovery. Post-terminal telemetry
    (`turn_metrics`, `budget`) is bookkeeping the loop emits after closing
    the session — allowed. Anything else after the terminal (a second end,
    more model/tool traffic, a new start) is ambiguous and refuses.
    """
    try:
        text = read_text() if read_text is not None else Path(path).read_text(encoding="utf-8")
        if text is None:
            return True
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise RecoveryError(f"unreadable event trail at {path}: {exc}") from exc
    kinds: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return False
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            return False
        kinds.append(event["type"])
    ends = [i for i, kind in enumerate(kinds) if kind == "session_end"]
    if not ends:
        return True
    if len(ends) > 1:
        return False
    return all(kind in ("turn_metrics", "budget") for kind in kinds[ends[0] + 1 :])


def record_cancel(store, session_id: str, *, boundary: str, reason: str = "") -> None:
    """Append a cancellation at a named boundary (turn, switch, or process).

    Audit evidence only: `cancellations` is an append-only list (the newest
    `MAX_CANCELLATIONS` kept) that classification does not yet consume —
    restart state comes from handoff state, checkpoints, and the trail.
    """
    if boundary not in ("turn", "switch", "process"):
        raise RecoveryError(f"unknown cancellation boundary {boundary!r}")
    entry = {
        "boundary": boundary,
        "reason": reason,
        "at": datetime.now(timezone.utc).isoformat(),
    }

    def _append(meta: dict) -> dict:
        history = meta.get("cancellations", [])
        if not isinstance(history, list):
            raise RecoveryError("persisted cancellations must be a list")
        return {"cancellations": [*history, entry][-MAX_CANCELLATIONS:]}

    store.mutate_meta(session_id, _append)


def classify(store, session_id: str) -> RecoveryReport:
    """Classify a session's restart state from its persisted records only."""
    try:
        meta = store.load_meta(session_id)
    except (OSError, ValueError) as exc:
        raise RecoveryError(f"session {session_id} is unreadable: {exc}") from exc
    if not isinstance(meta, dict) or not meta.get("session_id"):
        raise RecoveryError(f"session {session_id} has no identity; refusing")
    try:
        unified = store.load_unified(session_id)
    except Exception as exc:
        raise RecoveryError(f"session {session_id} fails validation: {exc}") from exc
    active = unified.active
    if active.kind == "native":
        # Only a native tenure resumes from Garuda's own transcript; an
        # external runtime's conversation lives in that runtime.
        try:
            store.load_messages(session_id)
        except Exception as exc:
            raise RecoveryError(
                f"session {session_id} has no readable message checkpoint: {exc}"
            ) from exc
        if active.native_session_id != session_id:
            raise RecoveryError("native runtime identity does not match the persisted session")
    if active.kind == "acp":
        try:
            from garuda.runtime.session import validate_authority_snapshot

            validate_authority_snapshot(active.capabilities)
        except Exception as exc:
            raise RecoveryError(
                f"ACP authority snapshot is missing or inconsistent: {exc}"
            ) from exc
    handoff_state = unified.handoff.get("state", "none")
    if handoff_state == "prepared":
        return RecoveryReport(
            session_id=session_id,
            state=RestartState.ROLLED_BACK,
            resume_session_id=session_id,
            notes=("switch prepared but never acknowledged; source retained",),
        )
    if active.kind != "native":
        target_state = unified.handoff.get("target_state")
        detail = f"; last recorded target state {target_state}" if target_state else ""
        return RecoveryReport(
            session_id=session_id,
            state=RestartState.EXTERNAL,
            resume_session_id=session_id,
            notes=(
                f"session is owned by external runtime {active.runtime_id!r} "
                f"(handoff state {handoff_state}{detail}); the native loop will not "
                "resume it — ownership moves only by an explicit new handoff",
            ),
        )
    if handoff_state in ("failed", "none", "acknowledged"):
        return RecoveryReport(
            session_id=session_id,
            state=RestartState.RESUMABLE,
            resume_session_id=session_id,
            notes=(f"handoff state {handoff_state}; checkpoints intact",),
        )
    raise RecoveryError(f"session {session_id} has unknown handoff state {handoff_state!r}")


def _refuse_live_lease(session_id: str, leases) -> None:
    """Refuse while retained workspace ownership still names this session."""
    from garuda.workspace.lease import LeaseError, LeaseStore

    lease_store = leases if leases is not None else LeaseStore()
    try:
        holders = lease_store.live_holders_for_session(session_id)
    except LeaseError as exc:
        raise RecoveryError(f"cannot audit workspace leases: {exc}; refusing") from exc
    if holders:
        holder = holders[0]
        raise RecoveryError(
            f"session {session_id} still holds a retained {holder.mode} workspace lease "
            f"(pid {holder.pid}); descendant cleanup is not proved — refusing until "
            "ownership is explicitly released"
        )


def _settled_check_quarantine(store, session_id: str) -> dict | None:
    """The owner that quarantined a flow only for a check phase with no writer (#772).

    A checked flow's parent quarantines its lease when its check phase did
    not settle in process. Its lease may be released when that phase can
    have no writer left: the flow is ``quarantined`` with no published
    verdict, every launched step attempt has its receipt, the published phase
    is the durable one, and no check of it is uncertain (each is terminal,
    with its subtree's ECHILD proof, or was never launched). Returns the
    phase owner, which must be the quarantined holder; None keeps the refusal.
    """
    from garuda.flows.engine import unsettled_attempts
    from garuda.flows.verification_records import FlowVerificationRecords

    try:
        meta = store.load_meta(session_id)
        policy = meta.get("publication_policy") if isinstance(meta, dict) else None
        if (not isinstance(meta, dict) or meta.get("kind") != "flow"
                or meta.get("flow_state") != "quarantined"
                or not isinstance(policy, dict) or policy.get("kind") != "flow-verification"
                or meta.get("flow_operation") is not None
                or meta.get("flow_verification_commit") is not None
                or unsettled_attempts(store, session_id)):
            return None
        records = FlowVerificationRecords(store.session_dir(session_id), session_id)
        phase, reference = records.current_phase()
        published = meta.get("flow_verification_phase")
        if published != reference and not records.superseded(published):
            return None
        if records.reconcile_unfinished()["classification"] == "uncertain":
            return None
    except Exception:
        return None  # unreadable evidence never releases a quarantine
    return phase["owner"]


def _same_owner(holder, owner: dict | None) -> bool:
    return owner is not None and owner == {"pid": holder.pid, "identity": holder.identity,
                                           "pgid": holder.pgid, "epoch": holder.epoch}


def _dead_owner_leases(session_id: str, leases, settled_owner: dict | None = None) -> list:
    """The session's retained leases, all of whose owners are confirmed dead.

    A live, unknown or quarantining owner refuses, exactly as before (#676).
    The lineage scan for surviving descendants runs later, in
    ``LeaseStore.reclaim_dead``, after recorded children have been reaped.
    """
    from garuda.runtime.ownership import reclaim_refusal
    from garuda.workspace.lease import LeaseError, LeaseStore

    lease_store = leases if leases is not None else LeaseStore()
    try:
        holders = lease_store.live_holders_for_session(session_id)
    except LeaseError as exc:
        raise RecoveryError(f"cannot audit workspace leases: {exc}; refusing") from exc
    for holder in holders:
        refusal = reclaim_refusal(
            {"pid": holder.pid, "identity": holder.identity, "pgid": holder.pgid},
            quarantined=holder.quarantined and not _same_owner(holder, settled_owner),
            scan_descendants=False, liveness=getattr(lease_store, "_liveness", None))
        if refusal is not None:
            raise RecoveryError(
                f"session {session_id} still holds a retained {holder.mode} workspace lease "
                f"on {holder.workspace} (pid {holder.pid}): {refusal} — refusing"
            )
    return holders


def _flow_step_sessions(store, session_id: str) -> list[str]:
    """Step sessions recorded for flow ``session_id`` (``meta.flow_step.flow_session``)."""
    list_sessions = getattr(store, "list_sessions", None)
    if not callable(list_sessions):
        return []
    try:
        metas = list_sessions(limit=None)
    except Exception as exc:
        raise RecoveryError(f"cannot list sessions to find flow steps: {exc}; refusing") from exc
    return [meta["session_id"] for meta in metas
            if isinstance(meta.get("flow_step"), dict)
            and meta["flow_step"].get("flow_session") == session_id
            and isinstance(meta.get("session_id"), str) and meta["session_id"] != session_id]


def _release_dead_owner_holdings(store, session_id: str, holders: list, leases, capacity,
                                  settle: Callable[[str], tuple[list[int], list[str]]],
                                  settled_owner: dict | None = None
                                  ) -> tuple[list[int], list[str]]:
    """Settle flow-step children, then reclaim dead-owner leases and slots (#676, #703).

    Each reclaim re-proves, under its store's lock, that the owner is dead, the
    holding was not quarantined and no live process carries the owner's
    lineage token. A lease that cannot be reclaimed refuses; a capacity slot
    that cannot be reclaimed (live owner, queue/loan-bound, quarantined) is
    left in place and reported.
    """
    from garuda.runtime.capacity import CapacityError, CapacityStore
    from garuda.runtime.ownership import reclaim_refusal
    from garuda.workspace.lease import LeaseError, LeaseStore

    reaped: list[int] = []
    notes: list[str] = []
    capacity_store = capacity if capacity is not None else CapacityStore()
    try:
        slots = capacity_store.slots_for_session(session_id)
    except (CapacityError, OSError) as exc:
        notes.append(f"capacity slots were not inspected: {exc}")
        slots = []
    candidates = []
    for slot in slots:
        refusal = ("it is queue- or loan-bound; its coordinator releases it"
                   if "queue" in slot or "loan" in slot else
                   reclaim_refusal(slot["owner"], quarantined=slot.get("quarantined", False) is not False,
                                   scan_descendants=False))
        if refusal is None:
            candidates.append(slot)
        else:
            notes.append(f"kept {slot['key']} capacity slot {slot['holder']}: {refusal}")
    if not holders and not candidates:
        return reaped, notes
    for step_session in _flow_step_sessions(store, session_id):
        step_reaped, step_notes = settle(step_session)
        reaped += step_reaped
        notes += step_notes
    lease_store = leases if leases is not None else LeaseStore()
    for holder in holders:
        try:
            if lease_store.reclaim_dead(
                    holder, settled_quarantine=_same_owner(holder, settled_owner)):
                notes.append(f"released {holder.mode} workspace lease on {holder.workspace} "
                             f"held by dead owner pid {holder.pid}")
        except LeaseError as exc:
            raise RecoveryError(f"{exc}; refusing") from exc
    for slot in candidates:
        try:
            if capacity_store.reclaim_dead(slot["key"], slot["holder"], slot["owner"]):
                notes.append(f"released {slot['key']} capacity slot {slot['holder']} "
                             f"held by dead owner pid {slot['owner'].get('pid')}")
        except CapacityError as exc:
            notes.append(f"kept {slot['key']} capacity slot {slot['holder']}: {exc}")
    return reaped, notes


def _settle_dead_run(store, session_id: str, leases, capacity) -> list[str]:
    """A plain run whose owner died ``running``: record it interrupted (#807).

    Only when it is still ``running``, its owner is confirmed dead and it holds
    no lease or slot. (Its parked approvals are withdrawn by the CLI's
    ``runtime recover``: the approval channel is not part of this contract.)
    """
    from garuda.runtime.capacity import CapacityError, CapacityStore
    from garuda.runtime.ownership import owner_liveness
    from garuda.runtime.session_state import interrupted
    from garuda.workspace.lease import LeaseError, LeaseStore

    try:
        meta = store.load_meta(session_id)
    except Exception as exc:
        return [f"session {session_id} unreadable; its status was left ({exc})"]
    state = meta.get("state") if isinstance(meta, dict) else None
    owner = state.get("owner") if isinstance(state, dict) else None
    owner_dead = isinstance(owner, dict) and owner_liveness(owner) is False
    notes: list[str] = []
    if meta.get("status") != "running" or not owner_dead:
        return notes
    try:
        if (leases if leases is not None else LeaseStore()).live_holders_for_session(session_id):
            return [*notes, f"session {session_id} is still recorded running: a workspace lease remains"]
        if (capacity if capacity is not None else CapacityStore()).slots_for_session(session_id):
            return [*notes, f"session {session_id} is still recorded running: a capacity slot remains"]
    except (LeaseError, CapacityError, OSError) as exc:
        return [*notes, f"session {session_id} is still recorded running: holdings unreadable ({exc})"]

    def _settle(current: dict) -> dict:
        if current.get("status") != "running" or current.get("state") != state:
            raise RecoveryError(f"session {session_id} changed while recovering; refusing")
        return {"status": "failed", "state": interrupted(), "stop_reason": "owner_lost",
                "error_code": "run.owner_lost",
                "error_detail": "the run's process exited without settling; `garuda runtime "
                                "recover` proved it gone and recorded it interrupted"}

    store.mutate_meta(session_id, _settle)
    return [*notes, f"session {session_id} recorded interrupted: its process is gone"]


def _flow_parent_meta(source, session_id: str) -> dict | None:
    """The meta of a flow parent session (``kind: flow``), else None."""
    try:
        meta = source.load_meta(session_id)
    except Exception as exc:
        raise RecoveryError(f"session {session_id} is unreadable: {exc}") from exc
    if isinstance(meta, dict) and meta.get("kind") == "flow" and isinstance(meta.get("flow"), dict):
        return meta
    return None


def _refuse_flow_step(source, session_id: str, cause: RecoveryError | None = None) -> None:
    """Point a flow step session's recovery at its flow, which owns the holdings."""
    try:
        meta = source.load_meta(session_id)
    except Exception:
        return
    step = meta.get("flow_step") if isinstance(meta, dict) else None
    if not isinstance(step, dict) or not isinstance(step.get("flow_session"), str):
        return
    flow = step["flow_session"]
    raise RecoveryError(
        f"session {session_id} is step {step.get('step')} (attempt {step.get('attempt')}) of "
        f"flow {flow}, which holds the workspace lease and the step's capacity slot; run "
        f"`garuda runtime recover --session {flow}`" + (f" ({cause})" if cause else "")) from cause


def docker_container_exists(name: str) -> bool | None:
    """Whether a Docker container named exactly ``name`` exists; None = cannot tell."""
    import shutil

    from garuda.workspace.confined_acp import _docker_env

    docker = shutil.which("docker")
    if docker is None:
        return None
    try:
        done = subprocess.run(
            [docker, "container", "ls", "--all", "--quiet", "--no-trunc",
             "--filter", f"name=^/{name}$"],
            capture_output=True, text=True, timeout=30, env=_docker_env(), check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    rows = done.stdout.split()
    if any(len(row) != 64 or any(c not in "0123456789abcdef" for c in row) for row in rows):
        return None
    return bool(rows)


def _owned_docker_intents(store, flow_session: str) -> list[dict]:
    """Owned Docker records of the flow's confined steps that never published closure."""
    root = getattr(store, "root", None)
    if root is None:
        return []
    directory = Path(root) / "owned-docker"
    if not directory.is_dir():
        return []
    found = []
    try:
        entries = sorted(directory.iterdir())
    except OSError as exc:
        raise RecoveryError(f"cannot read owned Docker records: {exc}; refusing") from exc
    for entry in entries:
        try:
            intent = json.loads((entry / "intent.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue  # a record directory whose intent never landed created nothing
        except (OSError, ValueError) as exc:
            raise RecoveryError(
                f"owned Docker record {entry.name} is unreadable: {exc}; refusing") from exc
        if not isinstance(intent, dict):
            raise RecoveryError(f"owned Docker record {entry.name} is malformed; refusing")
        if intent.get("parent_id") != flow_session or (entry / "closure.json").exists():
            continue
        names = intent.get("names")
        if (not isinstance(names, dict) or not names
                or any(not isinstance(n, str) or not n for n in names.values())):
            raise RecoveryError(f"owned Docker record {entry.name} is malformed; refusing")
        found.append(intent)
    return found


def _prove_flow_executors_gone(store, flow_session: str, *, docker=None) -> None:
    """Refuse unless every step worker and owned container of the flow is gone (#760).

    Step workers run under their own supervisor in their own session; the
    lineage scan at reclaim covers their descendants, and here each recorded
    step owner must itself be proved dead. Confined steps' containers belong
    to the Docker daemon, outside any lineage, so each recorded one without a
    published closure must be absent by name.
    """
    from garuda.runtime.ownership import owner_liveness

    for step_session in _flow_step_sessions(store, flow_session):
        try:
            meta = store.load_meta(step_session)
        except Exception as exc:
            raise RecoveryError(
                f"flow step session {step_session} is unreadable: {exc}; refusing") from exc
        state = meta.get("state") if isinstance(meta, dict) else None
        owner = state.get("owner") if isinstance(state, dict) else None
        if not isinstance(owner, dict) or state.get("process") != "live":
            continue  # never started, or settled with its process exited
        alive = owner_liveness(owner)
        if alive is not False:
            raise RecoveryError(
                f"flow step session {step_session} worker (pid {owner.get('pid')}) "
                + ("is still running" if alive else "cannot be proved gone")
                + "; refusing")
    exists = docker or docker_container_exists
    for intent in _owned_docker_intents(store, flow_session):
        for name in sorted(intent["names"].values()):
            present = exists(name)
            if present is False:
                continue
            raise RecoveryError(
                f"confined step session {intent.get('session_id')} recorded Docker container "
                f"{name} and its removal was never proved; "
                + (f"it still exists: `docker rm -f {name}`" if present else
                   "Docker cannot confirm it is gone (is the daemon reachable?)")
                + "; refusing")


def _settle_dead_flow(store, flow_session: str, meta: dict, leases, capacity,
                      settled_owner: dict | None = None) -> list[str]:
    """Record a flow whose owner died ``running`` as interrupted, once nothing is held.

    A flow quarantined only by its check phase (#772) is recorded
    ``interrupted`` too once its lease is gone, so ``flow resume`` runs that
    phase again.
    """
    from garuda.runtime.capacity import CapacityError, CapacityStore
    from garuda.runtime.ownership import owner_liveness
    from garuda.runtime.session_state import interrupted
    from garuda.workspace.lease import LeaseError, LeaseStore

    if meta.get("flow_state") == "quarantined" and settled_owner is not None:
        try:
            if (leases if leases is not None else LeaseStore()).live_holders_for_session(flow_session):
                return [f"flow {flow_session} stays quarantined: a workspace lease remains"]
        except (LeaseError, OSError) as exc:
            return [f"flow {flow_session} stays quarantined: leases unreadable ({exc})"]

        def _release(current: dict) -> dict:
            if (current.get("flow_state") != "quarantined"
                    or current.get("flow_verification_commit") is not None):
                raise RecoveryError(f"flow {flow_session} changed while recovering; refusing")
            return {"flow_state": "interrupted", "status": "failed",
                    "flow_stop": {"code": "flow.check_phase_interrupted", "step": None,
                                  "message": "the flow's process stopped during its check phase; "
                                             "`garuda runtime recover` proved it and every check "
                                             "process gone and released its workspace; "
                                             + ("its dashboard Resume" if _operation_managed(meta)
                                                else "`garuda flow resume`")
                                             + " runs the checks again"}}

        store.mutate_meta(flow_session, _release)
        if _operation_managed(meta):
            return [f"flow {flow_session} recorded interrupted in its check phase"]
        return [f"flow {flow_session} recorded interrupted in its check phase; "
                f"`garuda flow resume {flow_session}` runs its checks again"]
    if meta.get("flow_state") != "running":
        return []
    state = meta.get("state")
    owner = state.get("owner") if isinstance(state, dict) else None
    if not isinstance(owner, dict) or owner_liveness(owner) is not False:
        return [f"flow {flow_session} is still recorded running: its owner is not proved dead"]
    try:
        if (leases if leases is not None else LeaseStore()).live_holders_for_session(flow_session):
            return [f"flow {flow_session} is still recorded running: a workspace lease remains"]
        if (capacity if capacity is not None else CapacityStore()).slots_for_session(flow_session):
            return [f"flow {flow_session} is still recorded running: a capacity slot remains"]
    except (LeaseError, CapacityError, OSError) as exc:
        return [f"flow {flow_session} is still recorded running: holdings unreadable ({exc})"]
    from garuda.flows.engine import unsettled_attempts

    pending = unsettled_attempts(store, flow_session)
    step = pending[0][0] if pending else None
    detail = (f" while step {pending[0][0]} (attempt {pending[0][1]}) was running" if pending else "")

    def _settle(current: dict) -> dict:
        if current.get("flow_state") != "running" or current.get("state") != state:
            raise RecoveryError(f"flow {flow_session} changed while recovering; refusing")
        return {"flow_state": "interrupted", "status": "failed", "state": interrupted(),
                "flow_stop": {"code": "flow.owner_lost", "step": step,
                              "message": f"the flow's process died{detail}; its holdings were "
                                         "released by `garuda runtime recover`"}}

    store.mutate_meta(flow_session, _settle)
    for step_session in _flow_step_sessions(store, flow_session):
        try:
            store.mutate_meta(step_session, lambda m: (
                {"status": "failed", "state": interrupted(), "error_code": "flow.owner_lost"}
                if m.get("status") == "running" else {}))
        except Exception:
            pass  # best effort: the flow record is the authority
    return [f"flow {flow_session} recorded interrupted{detail}"]


def _wholly_exited(pid: int) -> bool:
    """Whether ``pid`` is a zombie that runs no code; False when unsure or not present.

    A killed owner stays a zombie until its parent reaps it, and keeps its start
    identity meanwhile; it is dead (as :func:`_process_live` already says), not a
    live instance whose runtime must be left alone (#1222). On Linux every thread
    must have exited too: a zombie leader can still have running threads.
    """
    if not _is_zombie(pid):
        return False
    if not _use_proc():
        return True
    from garuda.runtime.ownership import _exited

    return _exited(pid, _linux_stat)


def _refuse_live_owner(child: dict, identify: Callable[[int], str | None]) -> None:
    """Refuse while the Garuda process that launched `child` is still alive."""
    owner = child["owner"]
    try:
        current = identify(owner["pid"])
    except RecoveryError as exc:
        raise RecoveryError(
            f"cannot confirm owner process {owner['pid']} of child {child['pid']} "
            f"is gone: {exc}; refusing without operator action"
        ) from exc
    if current is not None and current == owner["identity"] and not _wholly_exited(owner["pid"]):
        raise RecoveryError(
            f"child {child['pid']} belongs to live Garuda process {owner['pid']}; "
            "refusing to reap another instance's runtime"
        )


def _settle_children(store, source, session_id: str, children: list[dict], *,
                     is_alive, reap, identify, reap_timeout) -> tuple[list[int], list[str]]:
    """Reap identity-matched live children and retire every handled record."""
    outcomes: dict[int, str] = {}
    reaped: list[int] = []
    notes: list[str] = []
    try:
        for child in children:
            pid = child["pid"]
            alive = is_alive(pid)
            if alive is None:
                raise RecoveryError(
                    f"child process {pid} has indeterminate liveness; "
                    "refusing without operator action"
                )
            if not alive:
                outcomes[pid] = "exited"
                continue
            try:
                current = identify(pid)
            except RecoveryError as exc:
                raise RecoveryError(
                    f"child process {pid} identity is indeterminate: {exc}; "
                    "refusing without operator action"
                ) from exc
            if current is None:
                outcomes[pid] = "exited"
                continue
            if current != child["identity"]:
                outcomes[pid] = "reused"
                notes.append(f"pid {pid} was reused by another process; not signalled")
                continue
            source.load_meta(session_id)  # Recheck retained read authority before signalling.
            reap(pid)
            _await_death(pid, is_alive, reap_timeout)
            outcomes[pid] = "reaped"
            reaped.append(pid)
    except BaseException:
        if outcomes:
            try:
                source.load_meta(session_id)
                _retire(store, session_id, outcomes)
            except Exception:
                pass
        raise
    if outcomes:
        try:
            source.load_meta(session_id)
            _retire(store, session_id, outcomes)
        except Exception as exc:
            raise RecoveryError(
                f"session {session_id} children were handled but could not be "
                f"retired: {exc}"
            ) from exc
    return reaped, notes


def recover(
    store,
    session_id: str,
    *,
    is_alive: Callable[[int], bool | None] = _process_live,
    reap: Callable[[int], None] = _reap_group,
    identify: Callable[[int], str | None] = _process_identity,
    leases=None,
    reap_timeout: float = REAP_TIMEOUT_SEC,
    source_reader: RecoverySource | None = None,
    release_dead_owner: bool = False,
    capacity=None,
    docker: Callable[[str], bool | None] | None = None,
) -> RecoveryReport:
    """Audit, classify, reap identity-matched orphans, and mark rolled-back
    switches. Returns the session to resume; never invents success.

    With ``release_dead_owner`` (``garuda runtime recover``; #676, #703) a
    retained lease no longer refuses by itself: every holder's owner must be
    confirmed dead and not have quarantined it. After the session's recorded
    children (and its flow steps' children) are reaped, the leases and the
    ordinary capacity slots of the session and its steps are reclaimed, each
    re-proving owner death and that no live process carries the owner's
    lineage token. A live owner is never evicted.

    A flow parent (#760) is not classified as a native session. Before its
    holdings are released, every step session's worker must be proved dead
    and every owned Docker container its confined steps recorded must be
    proved absent (``docker`` answers whether a container name still exists;
    ``None`` = cannot tell). A flow whose owner died ``running`` is then
    recorded ``interrupted``. A flow step session is redirected to its flow.
    Docker check containers of the session whose Garuda process is proved gone
    are removed (:func:`garuda.core.acceptance.remove_orphaned_check_containers`).

    Order: refuse while a retained workspace lease or a live owning Garuda
    process names the session; audit the persisted trail and classify (both
    read-only); only then signal. A recorded child is signalled only when it
    is still alive and its start-time/command identity equals the recorded
    one; a gone child is retired `exited`, a recycled PID is retired
    `reused` without a signal, and a signalled child must be observed dead
    within `reap_timeout` before it is retired `reaped`.
    """
    # The session record is the only source of signal targets.  Callers may
    # customise the probes for deterministic tests, but may not smuggle an
    # arbitrary PID into a production recovery operation.
    settled_owner = None
    if release_dead_owner:
        settled_owner = _settled_check_quarantine(store, session_id)
        dead_leases = _dead_owner_leases(session_id, leases, settled_owner)
    else:
        _refuse_live_lease(session_id, leases)
    source = source_reader if source_reader is not None else store
    children = _live_children(source, session_id)
    for child in children:
        _refuse_live_owner(child, identify)
    events_path = getattr(store, "events_path", None)
    if callable(events_path):
        try:
            trail_ok = audit_core_trail(
                events_path(session_id),
                read_text=(lambda: source_reader.load_event_trail(session_id))
                    if source_reader is not None else None,
            )
        except RecoveryError:
            raise
        except Exception as exc:
            raise RecoveryError(
                f"session {session_id} trail audit failed: {exc}"
            ) from exc
        if not trail_ok:
            raise RecoveryError(
                f"session {session_id} has a malformed or ambiguous terminal "
                "trail; refusing without operator action"
            )
    flow_meta = _flow_parent_meta(source, session_id) if release_dead_owner else None
    if flow_meta is not None:
        # Its continue note is written after it settles, from its settled state (#899).
        report = RecoveryReport(
            session_id=session_id, state=RestartState.FLOW, resume_session_id=session_id)
    else:
        if release_dead_owner:
            _refuse_flow_step(source, session_id)  # its flow holds the lease and slot
        try:
            report = classify(source, session_id)
        except RecoveryError as exc:
            _refuse_flow_step(source, session_id, exc)
            raise

    reaped, notes = _settle_children(store, source, session_id, children, is_alive=is_alive,
                                     reap=reap, identify=identify, reap_timeout=reap_timeout)
    if release_dead_owner:
        # A docker check's container outlives a Garuda killed mid-check: remove
        # the session's ones whose launching process is proved gone, never a
        # live process's. Best effort: the container cannot write the workspace.
        from garuda.core.acceptance import remove_orphaned_check_containers

        notes += remove_orphaned_check_containers(session_id)

        def _settle_step(step_session: str) -> tuple[list[int], list[str]]:
            try:
                step_children = _live_children(store, step_session)
            except RecoveryError:
                raise
            except Exception as exc:
                raise RecoveryError(
                    f"flow step session {step_session} children are unreadable: {exc}; refusing"
                ) from exc
            for child in step_children:
                _refuse_live_owner(child, identify)
            return _settle_children(store, store, step_session, step_children, is_alive=is_alive,
                                    reap=reap, identify=identify, reap_timeout=reap_timeout)

        if flow_meta is not None:
            # Every executor of the flow must be gone before its holdings go (#760).
            _prove_flow_executors_gone(store, session_id, docker=docker)
        step_reaped, release_notes = _release_dead_owner_holdings(
            store, session_id, dead_leases, leases, capacity, _settle_step, settled_owner)
        reaped += step_reaped
        notes += release_notes
        if flow_meta is not None:
            notes += _settle_dead_flow(store, session_id, flow_meta, leases, capacity,
                                       settled_owner)
        else:
            notes += _settle_dead_run(store, session_id, leases, capacity)
    if flow_meta is not None:
        report = replace(report, notes=(_flow_continue_note(store, session_id),))
    if report.state is RestartState.ROLLED_BACK:
        # Keep the target id so a prepared child left by a crash in a later
        # recovery attempt still binds to this handoff attempt.
        target = source.load_unified(session_id).handoff.get("target_runtime")
        extra = {"target_runtime": target} if isinstance(target, str) and target else {}
        source.load_meta(session_id)
        store.record_handoff(session_id, state="failed", attempts=1, **extra)
    return RecoveryReport(
        session_id=report.session_id,
        state=report.state,
        resume_session_id=report.resume_session_id,
        reaped_pids=tuple(reaped),
        notes=(*report.notes, *notes, *(f"reaped child {pid}" for pid in reaped)),
    )


def _operation_managed(meta) -> bool:
    """A flow the dashboard started (#889): ``garuda flow resume`` refuses it."""
    policy = meta.get("publication_policy") if isinstance(meta, dict) else None
    return isinstance(meta, dict) and (
        (isinstance(policy, dict) and policy.get("kind") == "owned-flow")
        or isinstance(meta.get("flow_operation"), dict))


def _flow_continue_note(store, session_id: str) -> str:
    """How a recovered flow parent continues, from its settled record (#899).

    A CLI-started flow continues with ``garuda flow resume``. A dashboard-owned
    one is refused there (``flow.operation_managed``), so it is pointed to the
    dashboard's Resume when the owned resume check accepts its state now, and
    told why not (unsettled, quarantined, ...) when it does not.
    """
    try:
        meta = store.load_meta(session_id)
    except Exception:  # noqa: BLE001 - the recover itself already read it
        meta = None
    if not _operation_managed(meta):
        return f"a flow parent; continue it with `garuda flow resume {session_id}`"
    if "background_operation" in meta or meta.get("launch_kind") == "run":
        return ("a role run started from the dashboard; neither `garuda flow resume` nor the "
                "dashboard's Resume continues a role run, so start it again from the dashboard")
    from garuda.flows.engine import FlowStopped, owned_resume_check

    try:
        owned_resume_check(store, session_id, meta)
    except FlowStopped as exc:
        return (f"a flow started from the dashboard; it cannot be resumed now ({exc.code}): "
                f"{exc}")
    except Exception as exc:  # noqa: BLE001 - unknown, never a guess
        return (f"a flow started from the dashboard; whether it can be resumed could not be "
                f"checked ({exc})")
    return ("a flow started from the dashboard, so `garuda flow resume` refuses it: continue "
            "it from the write-mode dashboard that serves its workspace with Resume on its "
            "session page, or POST /api/scenarios/resume with "
            f'{{"operation_id": "<new UUIDv4>", "session_id": "{session_id}"}}')


def require_native_resumable(report: RecoveryReport) -> RecoveryReport:
    """Refuse a native resume of a session another runtime owns.

    The one check every native resume path applies after `recover()`: an
    acknowledged handoff moved the single mutating ownership away, so a
    native continuation would silently take it back.
    """
    if report.state is RestartState.FLOW:
        raise RecoveryError(
            f"session {report.session_id} is a flow; continue it with "
            f"`garuda flow resume {report.session_id}`")
    if report.state is RestartState.EXTERNAL:
        raise RecoveryError(
            f"session {report.session_id} is owned by an external runtime; "
            "native resume refused. " + " ".join(report.notes)
        )
    return report


#: Recorded target states after which an external owner is known to have
#: stopped acting on the session, so ownership may be reclaimed explicitly.
_RECLAIMABLE_TARGET_STATES = frozenset({"closed", "failed"})


def reclaim_native(store, session_id: str, *, leases=None, **recover_kwargs) -> RecoveryReport:
    """Return ownership of a handed-off session to its native tenure.

    The explicit way back from `EXTERNAL` — e.g. after a delivery failure
    (expired vendor login, timeout) or a double fault that could not record
    the return to the source. What must be proven is that the external owner
    has stopped acting, so the evidence is process evidence, not a label:
    recovery runs first (refusing on a live lease or owner, reaping
    identity-matched orphans), and reclaim then requires that no recorded
    child is live and that the external runtime either left at least one
    recorded child (now retired) or has a recorded target state of `closed` /
    `failed`. A native checkpoint must exist. The check is repeated inside the
    one locked meta write that re-appends the native segment, so a concurrent
    reclaim or ownership change cannot slip between check and write.
    """
    report = recover(store, session_id, leases=leases, **recover_kwargs)
    if report.state is not RestartState.EXTERNAL:
        raise RecoveryError(
            f"session {session_id} is {report.state.value}, not externally owned; "
            "nothing to reclaim"
        )
    unified = store.load_unified(session_id)
    external_id = unified.active.runtime_id
    native = next((seg for seg in unified.segments if seg.kind == "native"), None)
    if native is None or native.native_session_id != session_id:
        raise RecoveryError(f"session {session_id} has no native tenure to reclaim")
    try:
        store.load_messages(session_id)
    except Exception as exc:
        raise RecoveryError(
            f"session {session_id} has no readable native checkpoint to resume from: {exc}"
        ) from exc
    target_state = unified.handoff.get("target_state")

    def _reclaim(meta: dict) -> dict:
        segments = list(meta.get("runtime_segments") or [])
        if not segments or segments[-1].get("runtime_id") != external_id:
            raise RecoveryError(
                f"session {session_id} ownership changed while reclaiming; refusing"
            )
        children = [
            child
            for child in _children(meta)
            if isinstance(child, dict) and child.get("runtime_id") == external_id
        ]
        if any(
            child.get("state", "live") in _SIGNAL_CANDIDATE_STATES for child in children
        ):
            raise RecoveryError(
                f"external runtime {external_id!r} still has a live recorded child; "
                "refusing to reclaim"
            )
        if not children and target_state not in _RECLAIMABLE_TARGET_STATES:
            raise RecoveryError(
                f"external runtime {external_id!r} has no retired child and recorded "
                f"target state {target_state!r}; cannot prove it stopped, so reclaim "
                "needs it closed or failed"
            )
        handoff = dict(meta.get("handoff") or {})
        handoff.update(
            {
                "state": "acknowledged",
                "target_runtime": "native",
                "reclaimed_from": external_id,
                "reason": f"reclaim after target {target_state or 'unrecorded'}",
            }
        )
        return {
            "runtime_segments": [*segments, native.to_dict()],
            "handoff": handoff,
        }

    store.mutate_meta(session_id, _reclaim)
    return classify(store, session_id)


def report_to_dict(report: RecoveryReport) -> dict[str, Any]:
    return {
        "session_id": report.session_id,
        "state": report.state.value,
        "resume_session_id": report.resume_session_id,
        "reaped_pids": list(report.reaped_pids),
        "notes": list(report.notes),
        "success_claim": report.success_claim,
    }
