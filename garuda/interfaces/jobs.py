"""In-process job queue for the JSON-RPC server.

Turns the one-shot ``run`` (which holds the connection for the whole agent run)
into submit → poll/stream → result/cancel. Each job runs as a background asyncio
task on the server's loop, gated by a concurrency semaphore so a burst of
submissions doesn't launch unbounded agents at once.

``SUCCEEDED`` means the run finished and reported success. ``FAILED`` means the
runner raised (``result`` is None) or returned an unsuccessful result (``result``
is kept and ``error`` carries the stop reason). ``CANCELLED`` has no verdict:
``Job.success`` is None for it, as while the job is queued or running (#933).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from garuda.core.events import EventStore, EventType
from garuda.types import AgentResult

logger = logging.getLogger(__name__)


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL = {JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED}


@dataclass
class Job:
    id: str
    task: str
    events: EventStore
    state: JobState = JobState.QUEUED
    result: AgentResult | None = None
    error: str | None = None
    # Monotonic time the job reached a terminal state; None while it can still
    # run. Drives TTL eviction — a job's *age* is only meaningful once finished.
    finished_at: float | None = None
    _task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def done(self) -> bool:
        return self.state in _TERMINAL

    @property
    def success(self) -> bool | None:
        """The run's verdict, shared by serve ``status`` and the dashboard (#933).

        None while queued/running and for a cancelled job (stopped before it
        produced a verdict); True for SUCCEEDED; False for FAILED, whether the
        runner raised or returned an unsuccessful result.
        """
        if self.state is JobState.SUCCEEDED:
            return True
        if self.state is JobState.FAILED:
            return False
        return None

    @property
    def session_id(self) -> str:
        return self.events.session_id


# A factory that, given the job, produces the awaitable performing the run.
JobRunner = Callable[[Job], Awaitable[AgentResult]]

_REASON_FALLBACK = "run finished unsuccessfully"
# A provider error body can be long and span lines; ``error`` is one bounded line.
_REASON_LIMIT = 500


def _unsuccessful_reason(result: AgentResult, events: list[dict[str, Any]]) -> str:
    """A non-empty stop reason for a run that returned ``success=False``.

    Prefers this run's ``SESSION_END`` reason, then result metadata, then the
    first line of the final message (for ``max_turns`` that is agent text, so it
    is only the last resort before a fixed string).
    """
    for event in reversed(events):
        if event.get("type") != EventType.SESSION_END.value:
            continue
        payload = event.get("payload") or {}
        if payload.get("success") is False and payload.get("reason"):
            reason = str(payload["reason"])
            error = payload.get("error")
            text = f"{reason}: {error}" if error else reason
            return " ".join(text.split())[:_REASON_LIMIT] or _REASON_FALLBACK
        break
    metadata = getattr(result, "metadata", None) or {}
    if metadata.get("error_code"):
        return str(metadata["error_code"])
    if metadata.get("spend_limit"):
        return f"spend_limit: {metadata['spend_limit']}"
    for line in (result.final_message or "").splitlines():
        if line.strip():
            return line.strip()[:200]
    return _REASON_FALLBACK


class JobManager:
    """Owns submitted jobs and caps how many run concurrently.

    Retention is bounded on two axes because either alone leaks. A count cap
    applied only at submit time is unbounded in wall-clock: a server that takes
    ten jobs and then goes quiet holds ten full event histories forever, and on a
    long-lived server "then goes quiet" is the normal case, not the edge one. So
    the cap is also enforced when a job finishes, and terminal jobs additionally
    expire — a result nobody has collected in an hour is not being collected.
    """

    def __init__(
        self, max_jobs: int = 4, max_retained: int = 200, retain_seconds: float = 3600.0
    ):
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._sem = asyncio.Semaphore(max(1, max_jobs))
        self._max_retained = max_retained
        self._retain_seconds = retain_seconds

    def submit(self, runner: JobRunner, *, task: str, events: EventStore) -> Job:
        job = Job(id=uuid.uuid4().hex, task=task, events=events)
        self._jobs[job.id] = job
        self._order.append(job.id)
        job._task = asyncio.create_task(self._run_job(job, runner))
        job._task.add_done_callback(lambda task: self._settle_unstarted_cancel(job, task))
        self._prune()
        return job

    def _settle_unstarted_cancel(self, job: Job, task: asyncio.Task) -> None:
        # Cancelling before the first coroutine step bypasses its try/finally.
        # Started jobs already settle in _run_job, after runner cleanup finishes.
        if task.cancelled() and job.finished_at is None:
            job.state = JobState.CANCELLED
            job.finished_at = time.monotonic()
            self._prune()

    async def _run_job(self, job: Job, runner: JobRunner) -> None:
        try:
            # Stays QUEUED until a concurrency slot frees. A cancel while queued
            # raises CancelledError right at this await (before the body below
            # ever runs) -> handled by the except clause as CANCELLED.
            async with self._sem:
                job.state = JobState.RUNNING
                # Chat-turn jobs share one store across turns; only this run's
                # events may explain why it stopped.
                start = job.events.count()
                job.result = await runner(job)
                if job.result.success:
                    job.state = JobState.SUCCEEDED
                else:
                    # The run finished but did not succeed (budget, model error,
                    # spend limit, invalid output): FAILED, result kept (#657).
                    job.error = _unsuccessful_reason(job.result, job.events.get_since(start))
                    job.state = JobState.FAILED
                    logger.info("Job %s finished unsuccessfully: %s", job.id, job.error)
        except asyncio.CancelledError:
            job.state = JobState.CANCELLED
            raise
        except Exception as exc:  # the runner raised; job.result stays None
            job.state = JobState.FAILED
            job.error = f"{type(exc).__name__}: {exc}"
            logger.warning("Job %s failed", job.id, exc_info=True)
        finally:
            # Reached on the cancel path too, before CancelledError propagates.
            job.finished_at = time.monotonic()
            self._prune()

    def get(self, job_id: str) -> Job | None:
        self._prune()
        return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        self._prune()
        return [self._jobs[j] for j in self._order if j in self._jobs]

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.done:
            return False
        if job._task is not None:
            job._task.cancel()
        return True

    def _prune(self) -> None:
        """Evict expired and surplus terminal jobs. Running jobs are never evicted."""
        to_remove = self._expired()
        surplus = len(self._order) - len(to_remove) - self._max_retained
        if surplus > 0:
            removable = [
                jid
                for jid in self._order
                if jid not in to_remove and jid in self._jobs and self._jobs[jid].done
            ]
            to_remove.update(removable[:surplus])
        if not to_remove:
            return
        keep: list[str] = []
        for jid in self._order:
            if jid in to_remove:
                self._jobs.pop(jid, None)
            else:
                keep.append(jid)
        self._order = keep

    def _expired(self) -> set[str]:
        """Terminal jobs whose results have gone uncollected past the TTL."""
        if not self._retain_seconds:
            return set()
        cutoff = time.monotonic() - self._retain_seconds
        return {
            jid
            for jid in self._order
            if (job := self._jobs.get(jid)) is not None
            and job.finished_at is not None
            and job.finished_at < cutoff
        }
