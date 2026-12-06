"""Background sessions: ``garuda run --bg`` and its detached worker (plan task D.2, #167).

``run --bg`` does four things and returns: it creates the session (state
``queued``), writes the launch description beside it, adds an entry to the durable
queue (D.1), and starts a hidden worker as a detached process. Then it prints the
session id. Nothing else about the run happens in the caller.

The **worker** (``garuda __worker SESSION``):

1. verifies the canonical lane, session and serialized launch receipt against
   its queued admission, then records its pid, process start identity and command
   identity — before it claims anything or can change the workspace;
2. waits for its turn in the queue **without holding a workspace lease** (so a
   waiting worker never blocks the workspace it will use), polling with bounded
   backoff, and noticing a queued cancellation;
3. claims capacity (the queue takes the slot from the shared capacity store),
   marks the session working, and runs the ordinary ``garuda run`` path with the
   preassigned session id;
4. on ordinary owner-controlled exits releases its queue claim and capacity
   slot, stops its heartbeat and leaves the session in a terminal state. A worker
   killed outright cannot do that. Confirmed-dead pre-activation work can reconcile;
   activated or ambiguous dispatch stays quarantined, and a dead session reads
   ``crashed`` (derived, never stored). Full supervision and descendant cleanup
   receipts remain separate D.2 requirements.

**Cancellation.** A queued session is removed from the queue and marked cancelled.
A running one is sent SIGTERM through its process group — but only after its
recorded process identity is checked against the live process, so a recycled pid
is never signalled.

**Logs** are bounded: the worker writes ``worker.log`` in the session directory
and stops at a fixed size, noting the cut.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import traceback
from pathlib import Path

LAUNCH_FILE = "launch.json"
LOG_FILE = "worker.log"
LOG_LIMIT = 1_000_000
POLL_MAX = 2.0
HEARTBEAT_EVERY = 10.0
WORKER_COMMAND = "__worker"


class BackgroundRefused(Exception):
    """A background request that cannot be honoured; nothing was started."""


class BoundedLog:
    """A text stream that keeps the first ``limit`` bytes and says so once."""

    def __init__(self, path: Path, limit: int = LOG_LIMIT):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        self._fd = os.open(path, flags, 0o600)
        self._limit = limit
        self._written = os.fstat(self._fd).st_size
        self._cut = False

    def write(self, text: str) -> int:
        if not text:
            return 0
        data = text.encode("utf-8", errors="replace")
        room = self._limit - self._written
        if room <= 0:
            self._mark_cut()
            return len(text)
        os.write(self._fd, data[:room])
        self._written += min(len(data), room)
        if len(data) > room:
            self._mark_cut()
        return len(text)

    def _mark_cut(self) -> None:
        if not self._cut:
            self._cut = True
            os.write(self._fd, f"\n[log cut at {self._limit} bytes]\n".encode())

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._fd)


# --- launching ---------------------------------------------------------------------------


def _jsonable(args: argparse.Namespace) -> dict:
    out = {}
    for key, value in vars(args).items():
        if key.startswith("_") or key in ("bg",):
            continue
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            continue
        out[key] = value
    return out


def _digest(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def _write_private(path: Path, data: dict) -> None:
    from garuda.runtime.strict_store import write_document

    write_document(path, data)


def _runtime_binding(args):
    from garuda.acp.catalog import RuntimeSettingsError
    from garuda.agents.setup import prepare_background_runtime
    from garuda.config.garuda_yaml import GarudaConfigError
    from garuda.runtime.registry import RegistryError
    from garuda.runtime.roles import RoleRefused
    from garuda.workspace.confined_acp import ConfinementRefused

    try:
        return prepare_background_runtime(args)
    except RoleRefused as exc:
        raise BackgroundRefused(str(exc)) from exc
    except (RegistryError, GarudaConfigError, RuntimeSettingsError, ConfinementRefused) as exc:
        raise BackgroundRefused(f"background runtime refused: {exc}") from exc


def harness_of(args) -> str:
    return _runtime_binding(args).runtime_id


def _admission_digest(description: dict, configuration_digest: str | None) -> str:
    return (_digest(description) if configuration_digest is None else
            _digest({"args": description, "configuration": configuration_digest}))


def scope_of(args) -> str:
    from garuda.runtime.queue import scope_for

    return scope_for(harness_of(args))


def _refuse_acp_limits(args, task: str, binding) -> None:
    """Refuse at admission an ACP-unenforceable limit the worker would refuse.

    The foreground run's message and exit status, before any session or worker
    exists (#712). A run that names no runtime or role is resolved through the
    same trusted routing and selection the worker uses (#724); only when an
    enabled classifier would choose is the runtime unknowable here, and then
    the worker's refusal settles the session as ``refused`` instead.
    """
    from garuda.interfaces.role_execution import acp_limit_refusal

    if acp_limit_refusal(args, binding.runtime_id) is None:
        return  # no limit an ACP runtime would refuse; nothing to predict
    runtime_id = binding.runtime_id if binding.acp else None
    if not binding.acp and binding.runtime_reference is None:
        from garuda.agents.setup import predict_routed_runtime, prepare_runtime_catalog
        from garuda.runtime.protocol import RuntimeKind
        from garuda.runtime.registry import RegistryError
        from garuda.runtime.selection import SelectionError

        try:
            catalog = prepare_runtime_catalog(args.workspace)
            predicted = predict_routed_runtime(args, task, catalog)
        except (RegistryError, SelectionError, ValueError) as exc:
            raise BackgroundRefused(f"background runtime refused: {exc}") from exc
        if predicted is not None and catalog.registry.get(predicted).kind is RuntimeKind.ACP:
            runtime_id = predicted
    if runtime_id is not None:
        raise BackgroundRefused(acp_limit_refusal(args, runtime_id))


def _refuse_logged_out(args, binding) -> None:
    """Refuse at admission a run on a harness whose login check says logged out.

    The worker would refuse it with ``harness.logged_out`` (#739); refusing
    here gives the foreground's message and exit status before any session,
    queue entry or worker exists. Only the documented logged-out answer
    refuses; the worker still settles a harness logged out after admission.
    """
    if not binding.acp:
        return
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.interfaces.role_execution import login_refusal

    refusal = login_refusal(prepare_runtime_catalog(args.workspace), binding.runtime_id,
                            binding.role)
    if refusal is not None:
        raise BackgroundRefused(refusal)


def launch(args: argparse.Namespace | None = None, *, store=None, queue=None, spawn=None,
           reserved_session=None, operation_binding=None, owned_request=None) -> str:
    """Create the session and its queue entry, start the worker, return the session id."""
    import uuid

    from garuda.core.sessions import SessionStore
    from garuda.runtime import session_state
    from garuda.runtime.queue import QueueStore, scope_for

    if any(value is not None for value in (reserved_session, operation_binding, owned_request)):
        from garuda.scenarios.background import launch_owned

        if any(value is None for value in (reserved_session, operation_binding, owned_request)):
            raise BackgroundRefused("owned background launch requires its complete binding")
        return launch_owned(store=store or SessionStore(), queue=queue or QueueStore(), spawn=spawn,
                            reserved_session=reserved_session, operation_binding=operation_binding,
                            request=owned_request)
    if args is None:
        raise BackgroundRefused("background launch requires arguments")
    from garuda.interfaces.main import TASK_REQUIRED, task_text

    task = task_text(args)
    if task is None:
        raise BackgroundRefused(TASK_REQUIRED)
    for flag in ("resume", "trajectory", "fork", "fork_at"):
        if getattr(args, flag, None) or (flag == "fork_at" and getattr(args, flag, None) is not None):
            raise BackgroundRefused(f"--bg does not combine with --{flag.replace('_', '-')}")
    spend_caps = (getattr(args, "max_run_tokens", None), getattr(args, "max_run_cost_usd", None))
    if spend_caps != (None, None):
        # Refused at launch rather than only when the queued worker reaches run_task.
        from garuda.core.spend import SpendGate

        try:
            SpendGate(max_tokens=spend_caps[0], max_cost_usd=spend_caps[1])
        except ValueError as exc:
            raise BackgroundRefused(str(exc)) from exc
    binding = _runtime_binding(args)
    _refuse_acp_limits(args, task, binding)
    _refuse_logged_out(args, binding)
    harness = binding.runtime_id
    store = store or SessionStore()
    queue = queue or QueueStore()
    description = _jsonable(args)
    description.update({"task": task, "file": None, "json": False})
    if binding.role is not None:
        # Naming the admitted role keeps its permissions/model/profile when
        # the original default is later bypassed by the frozen runtime flag.
        description.update({"role": binding.role, "runtime": binding.runtime_reference})
    session_id = str(uuid.uuid4())
    store.begin(session_id, task=task, model=str(getattr(args, "model", None) or ""),
                agent=str(getattr(args, "agent", None) or "build"),
                workspace=os.path.realpath(args.workspace),
                name=getattr(args, "name", None))
    directory = store.session_dir(session_id)
    if getattr(args, "starter_record", None) is not None:
        store.update_meta(session_id, {"starter": args.starter_record})
    digest = _admission_digest(description, binding.config_digest)
    _write_private(directory / LAUNCH_FILE, {"version": 1, "args": description,
                                             "config_digest": digest,
                                             "configuration_digest": binding.config_digest})
    store.update_meta(session_id, {"status": "queued", "state": session_state.queued(),
                                   "background": True, "config_digest": digest})
    scope = scope_for(harness)
    queue.enqueue(scope, session_id, harness=harness, session_id=session_id,
                  config_digest=digest)
    try:
        process = (spawn(session_id) if spawn is not None else
                   _spawn_worker(session_id, store_root=store.root))
    except BaseException:
        queue.cancel(scope, session_id)
        store.update_meta(session_id, {"status": "failed", "state": session_state.interrupted()})
        raise
    record = worker_record(process)
    store.update_meta(session_id, {"worker": record})
    return session_id


def worker_record(process) -> dict:
    """What identifies the worker process: pid, start identity, group, command."""
    from garuda.runtime.recovery import _process_identity

    identity = getattr(process, "garuda_start_identity", _UNREAD)
    if identity is _UNREAD:
        try:
            identity = _process_identity(process.pid)
        except Exception:
            identity = None
    command = hashlib.sha256(" ".join(process.args).encode()).hexdigest() \
        if isinstance(getattr(process, "args", None), list) else None
    return {"pid": process.pid, "identity": identity, "pgid": process.pid, "command": command}


_UNREAD = object()


def _worker_argv(session_id: str) -> list[str]:
    return [sys.executable, "-m", "garuda.interfaces.main", WORKER_COMMAND, session_id]


def _spawn_worker(session_id: str, *, store_root: Path | None = None) -> subprocess.Popen:
    env = dict(os.environ)
    if store_root is not None:
        env["GARUDA_SESSIONS_DIR"] = str(store_root.resolve())
    process = subprocess.Popen(
        _worker_argv(session_id), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True, env=env)
    reap_detached(process)
    return process


def reap_detached(process: subprocess.Popen) -> None:
    """Wait on a detached, long-lived child from a daemon thread, so it never lingers
    as a zombie of this (dashboard or CLI) process after it exits (#884).

    Nothing else waits on such a child: without this it stays ``Z`` until
    :mod:`subprocess` happens to collect it at the next spawn. Its start identity is
    read first, while the pid still names it (an unreaped child cannot be recycled),
    and kept for :func:`worker_record`, so a worker that exits at once is identified
    exactly as one that runs. The caller is never blocked.
    """
    from garuda.runtime.recovery import _process_identity

    try:
        process.garuda_start_identity = _process_identity(process.pid)
    except Exception:
        process.garuda_start_identity = None
    threading.Thread(target=_wait_quietly, args=(process,), daemon=True,
                     name=f"garuda-reap-{process.pid}").start()


def _wait_quietly(process: subprocess.Popen) -> None:
    with contextlib.suppress(Exception):
        process.wait()


# --- the worker --------------------------------------------------------------------------


def _load_launch(store, session_id: str) -> dict:
    from garuda.runtime.private_records import open_directory, read_record

    path = store.session_dir(session_id) / LAUNCH_FILE
    from garuda.runtime.strict_store import StorageError

    directory = None
    try:
        directory = open_directory(path.parent.absolute())
        document = read_record(directory, LAUNCH_FILE, versions=(1, 2), limit=2_097_152)
    except (StorageError, OSError) as exc:
        raise BackgroundRefused("background launch description is not privately readable") from exc
    finally:
        if directory is not None:
            os.close(directory)
    if document and document.get("version") == 2:
        from garuda.scenarios.background import checked_request

        checked_request(document)
        return document
    if not document or not isinstance(document.get("args"), dict):
        raise BackgroundRefused(f"{path} is not a launch description")
    return document


def _state_of(store, session_id: str) -> dict:
    from garuda.runtime.session_state import effective_state

    return effective_state(store.load_meta(session_id), liveness=lambda owner: True)


def _terminal(store, session_id: str) -> bool:
    from garuda.runtime.session_state import ACTIVE_WORK

    return _state_of(store, session_id).get("work") not in ACTIVE_WORK


async def _heartbeat(queue, scope, session_id, owner, interval):
    while True:
        await asyncio.sleep(interval)
        queue.heartbeat(scope, session_id, owner)


async def _retire_refused_admission(store, queue, session_id: str, document: dict, admission: dict) -> None:
    from garuda.runtime import session_state
    from garuda.runtime.queue import current_user, scope_for
    from garuda.runtime.recovery import ProcessIdentityUnavailable, _process_identity, same_process

    digest = admission.get("config_digest")
    if (admission["state"] != "queued" or admission.get("quarantined")
            or admission.get("session_id") != session_id or admission.get("user") != current_user()
            or admission["scope"] != scope_for(admission["harness"])
            or digest != document.get("config_digest")
            or digest != _admission_digest(document["args"], document.get("configuration_digest"))):
        return
    pid = os.getpid()
    try:
        identity = _process_identity(pid)
    except ProcessIdentityUnavailable:
        return
    if not identity:
        return

    def queued_for_this_launch(meta):
        state = meta.get("state")
        return (meta.get("background") is True and meta.get("config_digest") == digest
                and isinstance(state, dict) and state.get("work") == "queued")

    try:
        # The launcher records the process after spawn. A fast worker may
        # detect drift before that record is visible.
        async with asyncio.timeout(2):
            while True:
                meta = store.load_meta(session_id)
                if not queued_for_this_launch(meta):
                    return
                if meta.get("worker") is not None:
                    break
                await asyncio.sleep(0.05)
    except TimeoutError:
        return

    def settle(meta):
        worker = meta.get("worker")
        recorded = worker.get("identity") if isinstance(worker, dict) else None
        if (not queued_for_this_launch(meta) or not isinstance(worker, dict)
                or worker.get("pid") != pid or not isinstance(recorded, str) or not recorded
                or not same_process(recorded, identity)
                or not queue.retire_waiting(admission)):
            raise BackgroundRefused("the refused admission no longer belongs to this waiting worker")
        state = {**session_state.interrupted(), "work": "stopped", "outcome": "refused"}
        return {"status": "refused", "state": session_state.validate(state),
                "background_refusal": "background.admission_changed"}

    try:
        store.mutate_meta(session_id, settle)
    except BackgroundRefused:
        return


#: How long a failed run's worker lets a pending cancel signal arrive before settling.
CANCEL_SETTLE_SEC = 0.05


async def run_worker_async(session_id: str, *, store=None, queue=None, runner=None,
                           poll_max: float = POLL_MAX) -> int:
    from garuda.core.sessions import SessionStore
    from garuda.runtime import session_state
    from garuda.runtime.ownership import current_owner
    from garuda.runtime.queue import QueueStore
    from garuda.runtime.recovery import _process_identity

    store = store or SessionStore()
    document = _load_launch(store, session_id)
    if document["version"] == 2:
        from garuda.scenarios.background_worker import run

        return await run(session_id, document, store=store, queue=queue, poll_max=poll_max)
    queue = queue or QueueStore()
    args = argparse.Namespace(**document["args"])
    args.bg = False
    args._session_id = session_id
    args._queue_claim = True
    args._store = store
    admission = next((entry for entry in queue.entries() if entry["id"] == session_id), None)
    if admission is None:
        return 0  # A queued cancellation removed the admission before this worker started.
    from garuda.runtime.queue import scope_for

    try:
        binding = _runtime_binding(args)
        scope = scope_for(binding.runtime_id)
        if (admission["scope"] != scope or admission.get("session_id") != session_id
                or admission.get("config_digest") != _admission_digest(document["args"], binding.config_digest)
                or document.get("config_digest") != admission.get("config_digest")):
            raise BackgroundRefused("background launch disagrees with its frozen queue admission")
        args._background_agent_digest = binding.agent_digest
    except BackgroundRefused:
        try:
            await _retire_refused_admission(store, queue, session_id, document, admission)
        except Exception:
            # The refusal is the outcome; a failed retirement keeps the queue
            # entry for recovery and must not replace the refusal reason.
            print("could not retire the refused admission; its queue entry is kept:\n"
                  + traceback.format_exc(), file=sys.stderr)
        raise
    owner = current_owner()

    # 1. Identity first: before the queue, a lease, or any change to the workspace.
    try:
        identity = _process_identity(os.getpid())
    except Exception:
        identity = None
    store.update_meta(session_id, {
        "worker": {"pid": os.getpid(), "identity": identity, "pgid": os.getpgid(0),
                   "command": hashlib.sha256(" ".join(sys.argv).encode()).hexdigest()},
        "state": {**session_state.queued(owner.to_dict())}})

    claimed = False
    heartbeat = None
    try:
        # 2. Wait for the turn — holding no workspace lease.
        delay = 0.05
        while True:
            if _terminal(store, session_id):
                return 0  # cancelled (or otherwise ended) while queued
            if queue.try_claim(scope, session_id, owner):
                claimed = True
                break
            if not any(e["id"] == session_id for e in queue.entries(scope)):
                store.update_meta(session_id, {"status": "cancelled",
                                               "state": session_state.interrupted(cancelled=True)})
                return 0
            await asyncio.sleep(delay)
            delay = min(delay * 2, poll_max)
        if getattr(args, "starter_record", None) is not None:
            from garuda.scenarios.service import StarterService

            # A source may change while capacity is unavailable. This runs
            # after waiting, before dispatch intent or any runtime exists.
            StarterService(store).validate_record(args.starter_record, args.task, args.workspace)
        # Persist launch intent before any runtime can start, including an
        # unlimited harness. Death after this point quarantines the slot.
        queue.begin_dispatch(scope, session_id, owner)
        # 3. Working.
        store.update_meta(session_id, {"status": "running",
                                       "state": session_state.started(owner.to_dict())})
        heartbeat = asyncio.ensure_future(
            _heartbeat(queue, scope, session_id, owner, HEARTBEAT_EVERY))
        if runner is None:
            from garuda.interfaces.main import run_task_guarded as runner
        code = await runner(args)
        if code != 0:
            # `sessions cancel` signals the worker's process group, so a subprocess the
            # run waits on synchronously (for example git, taking the workspace baseline)
            # dies of the same signal and the run returns an error first. The loop runs
            # the signal's cancel only on a later iteration: give it that chance, so the
            # run settles as the cancel it was, not as a failure.
            await asyncio.sleep(CANCEL_SETTLE_SEC)
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise asyncio.CancelledError
        if not _terminal(store, session_id):
            store.update_meta(session_id, {
                "status": "success" if code == 0 else "failed",
                "state": session_state.finished(success=code == 0)})
        return code
    except asyncio.CancelledError:
        store.update_meta(session_id, {"status": "cancelled",
                                       "state": session_state.interrupted(cancelled=True)})
        return 130
    except BaseException:
        print(traceback.format_exc(), file=sys.stderr)
        if not _terminal(store, session_id):
            store.update_meta(session_id, {"status": "failed",
                                           "state": session_state.interrupted()})
        return 1
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
        if claimed:
            queue.release(scope, session_id, owner)
        else:
            queue.cancel(scope, session_id)


def run_worker(session_id: str) -> int:
    """Entry point of the hidden ``__worker`` command."""
    from garuda.core.sessions import SessionStore

    store = SessionStore()
    log = BoundedLog(store.session_dir(session_id) / LOG_FILE)
    sys.stdout = sys.stderr = log  # type: ignore[assignment]

    async def main() -> int:
        task = asyncio.ensure_future(run_worker_async(session_id, store=store))
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, task.cancel)
        try:
            return await task
        except asyncio.CancelledError:
            return 130

    try:
        return asyncio.run(main())
    finally:
        log.close()


# --- cancelling --------------------------------------------------------------------------


def cancel(store, session_id: str, *, queue=None, kill=os.killpg) -> str:
    """Cancel a background session; returns what was done."""
    from garuda.runtime import session_state
    from garuda.runtime.queue import QueueStore
    from garuda.runtime.recovery import ProcessIdentityUnavailable, _process_identity, same_process

    meta = store.load_meta(session_id)
    if meta.get("quota_recovery"):
        from garuda.flows.quota_recovery import RecoveryStore, project

        records = RecoveryStore(meta.get("quota_recovery_root"))
        row = records.get(session_id)
        if row and row.get("state") in {"waiting-for-quota", "blocked", "uncertain", "cancelled"}:
            row = records.cancel(session_id)
            store.update_meta(session_id, {"quota_recovery": project(row)})
            return "cancelled quota continuation"
    if queue is None and meta.get("background_operation") is not None:
        queue = QueueStore(meta["background_operation"]["queue"]["queue_root"])
    queue = queue or QueueStore()
    if not meta.get("background"):
        raise BackgroundRefused("not a background session")
    state = session_state.effective_state(meta)
    if state.get("work") not in session_state.ACTIVE_WORK:
        return "already finished"
    scope = None
    for entry in queue.entries():
        if entry["id"] == session_id:
            scope = entry["scope"]
            queued = entry["state"] == "queued"
            break
    else:
        queued = False
    if scope is not None and queued and queue.cancel(scope, session_id):
        store.update_meta(session_id, {"status": "cancelled",
                                       "state": session_state.interrupted(cancelled=True),
                                       **({"background_cancelled_before_dispatch": True,
                                           "flow_state": "interrupted"}
                                          if meta.get("background_operation") else {})})
        return "removed from the queue before it started"
    worker = meta.get("worker") or {}
    pid, recorded = worker.get("pid"), worker.get("identity")
    if not isinstance(pid, int) or not recorded:
        return "no worker identity is recorded; nothing was signalled"
    try:
        live = _process_identity(pid)
    except ProcessIdentityUnavailable:
        return "the worker's identity cannot be checked; nothing was signalled"
    if live is None:
        store.update_meta(session_id, {"status": "failed", "state": session_state.interrupted()})
        return "the worker is not running"
    if not same_process(recorded, live):
        # The pid now belongs to another process. Never signal it.
        store.update_meta(session_id, {"status": "failed", "state": session_state.interrupted()})
        return "the worker's pid was reused by another process; nothing was signalled"
    from garuda.runtime.ownership import group_running
    from garuda.runtime.recovery import _is_zombie

    if _is_zombie(pid):
        # It has exited and only awaits its parent's reap (#884): a zombie keeps its
        # identity and still answers kill(pid, 0). Its unreaped pid pins its group, so
        # signalling that group reaches only the worker's own descendants.
        if worker.get("pgid") in (None, pid) and group_running(pid):
            kill(pid, signal.SIGTERM)
        store.update_meta(session_id, {"status": "failed", "state": session_state.interrupted()})
        return "the worker is not running"
    kill(worker.get("pgid") or pid, signal.SIGTERM)
    return "asked the running worker to stop"
