"""Run, follow and resume ``garuda.yaml`` flows from Python (#996).

:class:`Flows` is the SDK face of ``garuda flow run|resume|show``. It calls the
same :class:`~garuda.flows.service.FlowExecutionService` and the same flow
lookups the CLI does, so a flow started here is a normal flow session: ``garuda
flow show`` and ``garuda flow resume`` see it, and a flow the CLI started can be
read and resumed here. Results are plain, typed snapshots of what the engine
recorded (receipts, stop, review, verification); nothing is inferred.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from garuda.sdk.errors import (
    FlowConfigInvalid,
    FlowNotFound,
    FlowNotResumable,
    FlowRefused,
)

__all__ = ["FlowEvent", "FlowResult", "FlowRun", "FlowStep", "FlowStop", "FlowSummary", "Flows"]

_log = logging.getLogger(__name__)

#: How often a running flow's journal is read for step events, in seconds.
POLL_INTERVAL = 0.2

#: Flow tasks still running, held strongly until they finish.
_RUNNING: set[asyncio.Task] = set()

FlowEventCallback = Callable[["FlowEvent"], "Awaitable[None] | None"]


@dataclass(frozen=True)
class FlowStop:
    """Why a flow (or one step attempt) stopped, as the engine recorded it."""

    code: str
    message: str
    step: str | None = None
    cause: dict | None = None

    @classmethod
    def _from_record(cls, record) -> FlowStop | None:
        if not isinstance(record, dict) or not isinstance(record.get("code"), str):
            return None
        code = record["code"]
        message = str(record.get("message") or "").removeprefix(f"{code}:").strip()
        cause = record.get("cause") if isinstance(record.get("cause"), dict) else None
        step = record.get("step") if isinstance(record.get("step"), str) else None
        return cls(code, message, step, cause)

    @classmethod
    def _from_stopped(cls, stopped) -> FlowStop:
        code = str(stopped.code)
        return cls(code, str(stopped).removeprefix(f"{code}:").strip(), stopped.step,
                   stopped.cause if isinstance(stopped.cause, dict) else None)


@dataclass(frozen=True)
class FlowStep:
    """One step attempt, from its receipt. ``receipt`` is the whole record."""

    step: str
    attempt: int
    status: str
    role: str | None
    runtime: str | None
    model: str | None
    session_id: str | None
    started_at: str | None
    finished_at: str | None
    duration_ms: int | None
    outputs: tuple[str, ...]
    stop: FlowStop | None
    receipt: dict = field(repr=False, compare=False)

    @classmethod
    def _from_receipt(cls, receipt: dict) -> FlowStep:
        plan = receipt.get("role_plan") if isinstance(receipt.get("role_plan"), dict) else {}
        outputs = receipt.get("outputs") if isinstance(receipt.get("outputs"), list) else []
        took = receipt.get("duration_ms")
        return cls(
            step=str(receipt.get("step")), attempt=int(receipt.get("attempt") or 0),
            status=str(receipt.get("status")),
            role=receipt.get("role") if isinstance(receipt.get("role"), str) else None,
            runtime=plan.get("runtime_id"), model=plan.get("model_id"),
            session_id=receipt.get("session_id"), started_at=receipt.get("started_at"),
            finished_at=receipt.get("finished_at"),
            duration_ms=took if type(took) is int else None,
            outputs=tuple(str(o.get("type")) for o in outputs if isinstance(o, dict)),
            stop=FlowStop._from_record(receipt.get("stop")), receipt=receipt)


@dataclass(frozen=True)
class FlowResult:
    """A flow session as recorded: its steps, stop, review and verification.

    ``state`` is the flow's recorded state (``completed``, ``stopped``,
    ``running``, ``interrupted``, ...). A ``review`` is advice, not verification;
    ``verification["status"]`` is ``unavailable`` for a flow without checks.
    """

    flow_id: str
    name: str | None
    task: str | None
    workspace: str | None
    state: str | None
    stop: FlowStop | None
    steps: tuple[FlowStep, ...]
    review: dict | None
    verification: dict

    @property
    def completed(self) -> bool:
        return self.state == "completed" and self.stop is None

    @property
    def receipts(self) -> list[dict]:
        """The raw step receipts, in order."""
        return [step.receipt for step in self.steps]


@dataclass(frozen=True)
class FlowSummary:
    """One row of :meth:`Flows.list_flows`, as ``garuda flow show --json`` lists it.

    ``state`` is the session state ``garuda sessions`` reports (``working``,
    ``crashed``, ...); ``flow_state`` is the flow's own.
    """

    flow_id: str
    name: str | None
    state: str
    flow_state: str | None
    updated_at: str | None
    task: str | None


@dataclass(frozen=True)
class FlowEvent:
    """Progress of a running flow.

    ``kind`` is ``started`` (the flow was admitted; ``flow_id`` is final),
    ``step_started`` and ``step_finished`` (one step attempt; ``status`` is the
    receipt's, ``code`` its stop code), ``paused`` (a checked flow waits out a
    Claude usage limit until ``reset_at``, or, with ``code`` ``flow.infra_wait``,
    a flow with ``infra_wait`` waits out an infrastructure failure until then) or ``finished`` (``status`` is the
    flow's ``completed`` or ``stopped``, ``code`` its stop code).
    """

    kind: str
    flow_id: str
    step: str | None = None
    attempt: int | None = None
    status: str | None = None
    code: str | None = None
    at: str | None = None
    reset_at: float | None = None


def _refusal(exc: BaseException) -> FlowRefused:
    """The typed SDK error for what the CLI reports as ``Error: CODE: ...`` (exit 2)."""
    from garuda.config.garuda_yaml import GarudaConfigError
    from garuda.core.acceptance_work import AcceptanceWorkError
    from garuda.flows import engine
    from garuda.flows.lookup import FlowLookupError
    from garuda.runtime.process_supervision import CleanupUncertain
    from garuda.runtime.strict_store import StorageError
    from garuda.workspace.lease import LeaseError

    if isinstance(exc, GarudaConfigError):
        refused: FlowRefused = FlowConfigInvalid(exc.code, str(exc).removeprefix(f"{exc.code}: "))
    elif isinstance(exc, FlowLookupError):
        kind = FlowNotFound if exc.code in FlowNotFound.CODES else FlowRefused
        refused = kind(exc.code, exc.message)
    elif isinstance(exc, engine.FlowStopped):
        kind = FlowNotResumable if exc.code in FlowNotResumable.CODES else FlowRefused
        refused = kind(exc.code, str(exc).removeprefix(f"{exc.code}:").strip())
    elif isinstance(exc, (AcceptanceWorkError, StorageError)):
        refused = FlowRefused("flow.verification_reconciliation_required",
                              "protected flow evidence is unavailable")
    elif isinstance(exc, CleanupUncertain):
        stop = getattr(exc, "stop", None)
        refused = FlowRefused("flow.cleanup_unproved",
                              stop["message"] if isinstance(stop, dict)
                              else "owned flow work did not settle")
    elif isinstance(exc, LeaseError):
        refused = FlowRefused(getattr(exc, "code", None) or "flow.workspace_lease", str(exc))
    else:  # OSError, ValueError, KeyError: what the CLI reports as a refusal too
        refused = FlowRefused(getattr(exc, "code", None) or "flow.refused", str(exc))
    refused.__cause__ = exc
    return refused


#: What the CLI catches around a flow run or resume and reports as a refusal.
def _refusable() -> tuple[type[BaseException], ...]:
    from garuda.config.garuda_yaml import GarudaConfigError
    from garuda.core.acceptance_work import AcceptanceWorkError
    from garuda.flows import engine
    from garuda.runtime.process_supervision import CleanupUncertain
    from garuda.runtime.strict_store import StorageError
    from garuda.workspace.lease import LeaseError

    return (GarudaConfigError, LeaseError, engine.FlowStopped, OSError, ValueError, KeyError,
            AcceptanceWorkError, StorageError, CleanupUncertain)


def _recorded(store, flow_id: str, stopped=None) -> FlowResult:
    """The flow as its session records it; ``stopped`` is a run's own stop, if any."""
    from garuda.flows import engine

    meta = store.load_meta(flow_id)
    state = meta.get("flow_state")
    if stopped is not None:
        stop = FlowStop._from_stopped(stopped)
    else:
        stop = FlowStop._from_record(meta.get("flow_stop")) if state != "completed" else None
    flow = meta.get("flow") if isinstance(meta.get("flow"), dict) else {}
    state_record = meta.get("state") if isinstance(meta.get("state"), dict) else {}
    return FlowResult(
        flow_id=flow_id, name=flow.get("name"), task=meta.get("task"),
        workspace=meta.get("workspace"), state=state, stop=stop,
        steps=tuple(FlowStep._from_receipt(r) for r in engine.receipts(store, flow_id)),
        review=meta.get("review") if isinstance(meta.get("review"), dict) else None,
        verification=state_record.get("verification") or {"status": "unavailable"})


class FlowRun:
    """A flow started (or resumed) by :meth:`Flows.start` or :meth:`Flows.resume`.

    ``flow_id`` is known as soon as the flow is admitted, before its first step.
    Iterate :meth:`events` to follow it and await :meth:`wait` for the result.
    The flow runs as a task on the caller's event loop: cancelling :meth:`wait`
    (or calling :meth:`cancel`) cancels the flow, which the engine records as
    interrupted, as SIGTERM does for ``garuda flow run``. Cancelling
    :meth:`Flows.start`, :meth:`Flows.run` or :meth:`Flows.resume` before it
    returns cancels the flow it was starting too.

    An async ``on_event`` callback is awaited one event at a time, in event
    order; a flow that ends returns from :meth:`wait` only once its callback
    has been given every event, ``finished`` included.
    """

    def __init__(self, store, on_event: FlowEventCallback | None = None, *,
                 skip_journal: int = 0):
        self._store = store
        self._on_event = on_event
        self._skip = skip_journal
        self._events: list[FlowEvent] = []
        self._changed = asyncio.Event()
        self._closed = False
        self._task: asyncio.Task | None = None
        self._admitted: asyncio.Future | None = None
        self._outcome: FlowResult | None = None
        self._announced = False
        self._callbacks: set[asyncio.Future] = set()
        self._last_callback: asyncio.Future | None = None
        self.flow_id: str | None = None

    # -- launching ------------------------------------------------------------

    async def _launch(self, start: Callable[[], Awaitable[Any]]) -> FlowRun:
        loop = asyncio.get_running_loop()
        self._admitted = loop.create_future()
        self._task = asyncio.ensure_future(self._drive(start))
        # The loop holds tasks weakly: keep a running flow alive even if its
        # FlowRun is dropped (`await flows.start(...)` without keeping the result).
        _RUNNING.add(self._task)
        self._task.add_done_callback(_RUNNING.discard)
        try:
            await asyncio.wait({self._task, self._admitted},
                               return_when=asyncio.FIRST_COMPLETED)
            if not self._admitted.done():
                # Ended before admission: a refusal, or a flow with nothing left to run.
                await self._task
        except asyncio.CancelledError:
            # The caller gets no FlowRun, so the flow it was starting must not
            # run on (#1035): cancel it and let the engine settle it (an admitted
            # flow is recorded interrupted and its lease released) before re-raising.
            self._task.cancel()
            while not self._task.done():
                try:
                    await asyncio.wait({self._task})
                except asyncio.CancelledError:
                    pass  # a second cancel: still settle the flow before raising
            if not self._task.cancelled():
                self._task.exception()  # retrieved: a refusal that raced the cancel
            raise
        return self

    def _started(self, flow_id: str) -> None:
        # FlowExecutionService.on_started: once per admission, again after a quota wait.
        if not self._announced:
            self._announced = True
            self.flow_id = self.flow_id or flow_id
            self._emit(FlowEvent("started", self.flow_id))
        if self._admitted is not None and not self._admitted.done():
            self._admitted.set_result(flow_id)

    def _quota_wait(self, pause) -> None:
        if getattr(pause, "kind", None) == "infra":
            # An infrastructure wait (#1051): ``reset_at`` is when the step runs again.
            self._emit(FlowEvent("paused", pause.flow_session, step=pause.step,
                                 attempt=pause.attempt, code="flow.infra_wait",
                                 reset_at=pause.resume_at))
            return
        self._emit(FlowEvent("paused", pause.flow_session, step=pause.step,
                             attempt=pause.attempt, code="flow.quota_wait",
                             reset_at=pause.reset_at))

    async def _drive(self, start: Callable[[], Awaitable[Any]]) -> None:
        work = asyncio.ensure_future(start())
        watcher = asyncio.ensure_future(self._watch(work))
        try:
            try:
                outcome = await work
            except _refusable() as exc:
                raise _refusal(exc) from exc
            finally:
                await watcher
            self.flow_id = self.flow_id or outcome.flow.flow_session
            self._started(self.flow_id)
            await self._poll_quietly()
            self._outcome = await asyncio.to_thread(_recorded, self._store, self.flow_id,
                                                    outcome.flow.stopped)
            stop = self._outcome.stop
            self._emit(FlowEvent("finished", self.flow_id,
                                 status="stopped" if outcome.flow.stopped else "completed",
                                 code=stop.code if stop is not None else None))
            await self._delivered()
        finally:
            if not work.done():
                work.cancel()
            self._closed = True
            self._changed.set()

    async def _watch(self, work: asyncio.Future) -> None:
        """Turn the flow journal's new entries into step events while the flow runs."""
        while not work.done():
            await asyncio.wait({work}, timeout=POLL_INTERVAL)
            await self._poll_quietly()

    async def _poll_quietly(self) -> None:
        try:
            await self._poll()
        except Exception:  # noqa: BLE001 - progress is best-effort; the result is not
            _log.debug("flow %s: progress read failed", self.flow_id, exc_info=True)

    async def _poll(self) -> None:
        if self.flow_id is None:
            return
        from garuda.flows import engine

        entries = await asyncio.to_thread(engine.journal, self._store, self.flow_id)
        fresh, self._skip = entries[self._skip:], max(self._skip, len(entries))
        receipts = None
        for entry in fresh:
            step, attempt, at = entry.get("step"), entry.get("attempt"), entry.get("at")
            if entry.get("event") == "intent":
                self._emit(FlowEvent("step_started", self.flow_id, step=step, attempt=attempt,
                                     at=at))
            elif entry.get("event") == "receipt":
                if receipts is None:
                    receipts = await asyncio.to_thread(engine.receipts, self._store, self.flow_id)
                receipt = next((r for r in receipts
                                if r.get("step") == step and r.get("attempt") == attempt), {})
                stop = receipt.get("stop") if isinstance(receipt.get("stop"), dict) else {}
                self._emit(FlowEvent("step_finished", self.flow_id, step=step, attempt=attempt,
                                     status=receipt.get("status"), code=stop.get("code"), at=at))

    def _emit(self, event: FlowEvent) -> None:
        self._events.append(event)
        self._changed.set()
        callback = self._on_event
        if callback is None:
            return
        try:
            produced = callback(event)
            if inspect.isawaitable(produced):
                # Chained after the previous delivery, so events arrive in order.
                pending = asyncio.ensure_future(self._deliver(self._last_callback, produced))
                self._last_callback = pending
                self._callbacks.add(pending)  # held until done: a bare task may be collected
                pending.add_done_callback(self._callbacks.discard)
        except Exception:  # noqa: BLE001 - a consumer that raises is detached, never the flow
            self._detach()

    async def _deliver(self, previous: asyncio.Future | None, produced: Awaitable[Any]) -> None:
        if previous is not None:
            await asyncio.wait({previous})
        if self._on_event is None:  # an earlier event's callback raised: detached
            if inspect.iscoroutine(produced):
                produced.close()
            return
        try:
            await produced
        except Exception:  # noqa: BLE001 - a consumer that raises is detached, never the flow
            self._detach()

    async def _delivered(self) -> None:
        """Wait until the async callback has been given every event emitted so far."""
        while self._callbacks:
            await asyncio.wait(set(self._callbacks))

    def _detach(self) -> None:
        _log.warning("flow %s: on_event callback raised; it is detached", self.flow_id,
                     exc_info=True)
        self._on_event = None

    # -- public -----------------------------------------------------------------

    @property
    def done(self) -> bool:
        return self._task is not None and self._task.done()

    async def events(self) -> AsyncIterator[FlowEvent]:
        """Every event of this run from the start, then new ones until it ends."""
        index = 0
        while True:
            while index < len(self._events):
                yield self._events[index]
                index += 1
            if self._closed:
                return
            self._changed.clear()
            if index < len(self._events) or self._closed:
                continue
            await self._changed.wait()

    async def wait(self) -> FlowResult:
        """Wait for the flow to complete or stop and return its recorded result.

        A stopped flow is a result, not an error (``result.stop`` says why);
        a refusal raises a :class:`~garuda.sdk.errors.FlowRefused`.
        """
        assert self._task is not None
        await self._task
        assert self._outcome is not None
        return self._outcome

    def cancel(self) -> None:
        """Cancel the running flow; the engine records it as interrupted."""
        if self._task is not None:
            self._task.cancel()


class Flows:
    """Run and resume the ``garuda.yaml`` flows of one project.

    ``workspace`` is the project directory (its project is discovered as the CLI
    discovers it) or the path of the project's ``garuda.yaml``. Flows, roles
    and checks come from that project's and the user's ``garuda.yaml``, layered
    and validated exactly as for ``garuda flow run``.
    """

    def __init__(self, workspace: str | Path = ".", *, store=None):
        path = Path(workspace).expanduser()
        if path.is_file():
            from garuda.config.garuda_yaml import project_path

            if path.name != "garuda.yaml" or project_path(path.parent) != path.resolve():
                raise FlowConfigInvalid(
                    "config.not_project_file",
                    f"{workspace} is not the project garuda.yaml of {path.parent}; pass the "
                    "project directory, or the garuda.yaml at its root")
            path = path.parent
        self.workspace = str(path)
        self._store_value = store

    @property
    def _store(self):
        if self._store_value is None:
            from garuda.core.sessions import SessionStore

            self._store_value = SessionStore()
        return self._store_value

    def _service(self, run: FlowRun):
        from garuda.flows.service import FlowExecutionService

        service = FlowExecutionService(self._store)
        service.on_started = run._started
        return service

    async def start(self, name: str, task: str, *, checks: Iterable[str] = (),
                    isolation: str | None = None,
                    on_event: FlowEventCallback | None = None) -> FlowRun:
        """Start flow ``name`` on ``task``; return once it is admitted.

        ``checks`` are acceptance checks (``garuda flow run --check``; Linux
        only), ``isolation`` is ``shared`` or ``worktree`` (default: the flow's
        own). ``on_event`` receives each :class:`FlowEvent` (sync or async; an
        async one is awaited in event order, and the run returns only after
        it got ``finished``; a callback that raises is detached). Refusals raise before anything runs:
        ``FlowConfigInvalid`` for an invalid ``garuda.yaml``, ``FlowRefused``
        (``flow.unknown``, ``flow.missing_roles``, ``task.missing``, a busy
        workspace, ...) and the workspace errors.
        """
        from garuda.sdk.errors import require_local_workspace

        if not isinstance(task, str) or not task.strip():
            raise FlowRefused("task.missing", "provide a non-empty task")
        require_local_workspace(self.workspace, "local")
        checks = tuple(checks)
        run = FlowRun(self._store, on_event)
        service = self._service(run)
        options = {"isolation": isolation} if isolation else {}
        return await run._launch(lambda: service.run(
            name, task, self.workspace, checks=checks, wait_for_quota=True,
            on_quota_wait=run._quota_wait, **options))

    async def run(self, name: str, task: str, *, checks: Iterable[str] = (),
                  isolation: str | None = None,
                  on_event: FlowEventCallback | None = None) -> FlowResult:
        """:meth:`start` the flow and wait for its result."""
        flow = await self.start(name, task, checks=checks, isolation=isolation,
                                on_event=on_event)
        return await flow.wait()

    async def resume(self, flow_id: str, *,
                     on_event: FlowEventCallback | None = None) -> FlowRun:
        """Continue a stopped flow after its last receipted step (never replays one).

        ``flow_id`` is an id, unique prefix, name or ``latest`` in this project.
        Raises ``FlowNotFound`` for an unknown flow and ``FlowNotResumable`` for
        a flow that is never resumed (completed, an unresumable stop, or a step
        that never settled); other ``FlowRefused`` codes mean act or wait, then
        resume again.
        """
        from garuda.flows import engine, lookup

        try:
            flow_id, meta = await asyncio.to_thread(
                lookup.resolve, self._store, flow_id, self.workspace, protected_meta=True)
        except lookup.FlowLookupError as exc:
            raise _refusal(exc) from exc
        if meta is not None and meta.get("flow_state") == "completed":
            raise FlowNotResumable("flow.already_completed",
                                   f"flow {flow_id} already completed; there is nothing to resume")
        try:
            known = len(await asyncio.to_thread(engine.journal, self._store, flow_id))
        except (OSError, ValueError):
            known = 0
        run = FlowRun(self._store, on_event, skip_journal=known)
        run.flow_id = flow_id
        service = self._service(run)
        return await run._launch(lambda: service.resume(
            flow_id, wait_for_quota=True, on_quota_wait=run._quota_wait))

    def get(self, flow_id: str) -> FlowResult:
        """A flow's recorded result (also while it runs). Raises ``FlowNotFound``."""
        from garuda.flows import lookup

        try:
            flow_id, _meta = lookup.resolve(self._store, flow_id, self.workspace)
        except lookup.FlowLookupError as exc:
            raise _refusal(exc) from exc
        return _recorded(self._store, flow_id)

    def trajectory(self, flow_id: str) -> dict:
        """The whole trajectory, exactly as ``garuda flow show FLOW --json`` prints it."""
        from garuda.flows import lookup

        try:
            flow_id, meta = lookup.resolve(self._store, flow_id, self.workspace)
        except lookup.FlowLookupError as exc:
            raise _refusal(exc) from exc
        return lookup.shown(self._store, flow_id, meta)

    def list_flows(self, limit: int | None = 20) -> list[FlowSummary]:
        """This project's recent flow sessions, newest first."""
        from garuda.flows import lookup

        try:
            rows = lookup.recent(self._store, self.workspace, limit)
        except lookup.FlowLookupError as exc:
            raise _refusal(exc) from exc
        return [FlowSummary(row["flow_session"], row["flow"], row["state"], row["flow_state"],
                            row["updated_at"], row["task"]) for row in rows]
