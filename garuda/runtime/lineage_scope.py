"""The lineage token of one unchecked flow run (#1218).

``garuda flow run`` without ``--check`` runs each step in-process. While a
run scope is active (:func:`run_scope`, entered by the flow engine), every ACP
harness a step starts gets the run's token appended to its
``GARUDA_OWNER_LINEAGE`` (:func:`garuda.acp.client.child_environment`), and
every descendant inherits it. After a cancellation has run every launcher's
cleanup, :mod:`garuda.flows.interruption` scans for live processes that carry
the token (:func:`garuda.runtime.ownership.token_scan`).

Each launch records itself (:func:`launch_scope`) before anything starts. A
launch whose processes cannot carry the token (a Docker container, a native
step's tools) marks itself :func:`note_unscanned`, so its attempt is never
proved by the scan.

Outside a run scope nothing here changes an environment or records anything.
Stdlib only, so the ACP client can import it without a cycle.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field


@dataclass
class RunLineage:
    """One flow run's lineage token and the launches made under it."""

    token: str
    launches: list[dict] = field(default_factory=list)

    def for_attempt(self, step: str, attempt: int) -> list[dict]:
        """The launches of ``step``'s ``attempt`` (parallel members and delegate sessions included)."""
        return [launch for launch in self.launches
                if launch.get("step") == step and launch.get("attempt") == attempt]


#: The run whose step is launching (set by :func:`run_scope`).
_RUN: contextvars.ContextVar[RunLineage | None] = contextvars.ContextVar(
    "garuda_run_lineage", default=None)
#: The launch record of the step launching now (set by :func:`launch_scope`).
_LAUNCH: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "garuda_run_lineage_launch", default=None)


@contextlib.contextmanager
def run_scope(flow_session: str) -> Iterator[RunLineage]:
    """Mint a lineage token for one flow run and make it current for the block."""
    token = hashlib.sha256(f"{flow_session}\0{uuid.uuid4().hex}".encode()).hexdigest()[:24]
    lineage = RunLineage(token=token, launches=[])
    reset = _RUN.set(lineage)
    try:
        yield lineage
    finally:
        _RUN.reset(reset)


def current_token() -> str | None:
    """The current run's lineage token, or None outside a run scope."""
    lineage = _RUN.get()
    return lineage.token if lineage is not None else None


@contextlib.contextmanager
def launch_scope(step_id: str, attempt: int, harness: str) -> Iterator[dict | None]:
    """Record one launch of the current run before anything is started.

    Outside a run scope it records nothing and yields None.
    """
    lineage = _RUN.get()
    if lineage is None:
        yield None
        return
    record = {"step": step_id.split(":", 1)[0], "launch": step_id, "attempt": attempt,
              "harness": harness, "unscanned": None}
    lineage.launches.append(record)
    reset = _LAUNCH.set(record)
    try:
        yield record
    finally:
        _LAUNCH.reset(reset)


def note_unscanned(why: str) -> None:
    """Mark the current launch as outside the lineage scan (the first reason wins)."""
    record = _LAUNCH.get()
    if record is not None and not record.get("unscanned"):
        record["unscanned"] = why
