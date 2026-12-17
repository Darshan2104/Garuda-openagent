"""A flow waits out a network, provider or harness-crash failure instead of failing (#1051).

Off unless the flow sets ``infra_wait: true`` in ``garuda.yaml``. With it, a plain
step, a reviewed step or its reviewer, a parallel group whose failed members all
failed so, or a delegate step's lead, citer or wholly failed worker round, whose
session failed with what :func:`transient_cause` reads as an infrastructure error
stops with the resumable ``flow.infra_wait`` instead of ``flow.step_failed``. That
attempt does not count against the step's ``retries``.

What counts (:func:`transient_cause`) is the long-step loop's own rule
(:func:`garuda.flows.long_step.transient`), read from the recorded cause: the
harness exited mid-turn (``AcpExitError``), or its agent error names an overload,
a 5xx or a dropped connection (``AcpRemoteError`` whose detail matches). A usage
limit, timeout, silence, cancel, refusal, guard stop or any other cause keeps
today's stop.

Bounded (:func:`plan`): the step's trailing run of ``flow.infra_wait`` receipts
sets the next delay from :data:`BACKOFF_SEC` (its last value repeats) and their
total may not pass :data:`MAX_WAIT_SEC`. Past the cap the stop is still
``flow.infra_wait``, marked ``capped``, and nothing waits: ``garuda flow resume``
runs the step again with a fresh budget (a capped receipt ends the run).

The ``garuda flow run`` / ``garuda flow resume`` process (and the SDK) that settled
the stop waits for it (:func:`wait`) and then continues the flow exactly as
``garuda flow resume`` does. Only a settled stop qualifies (:func:`pending`): the
last journal entry is that step's receipt, no attempt is unsettled, no dashboard
or background operation owns the flow, and a checked flow also has its resume
checkpoint and the attempt's closure proof (as :mod:`garuda.flows.checked_quota`
requires). While it waits the process records ``flow_infra_wait`` in the flow's
meta; ``garuda flow resume`` refuses beside a live waiter. Killed while waiting,
the stop stays the settled, resumable ``flow.infra_wait``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

STOP = "flow.infra_wait"
#: The flow meta key of a live in-process wait.
WAIT_KEY = "flow_infra_wait"
#: The wait before each run again of a step, in seconds; the last value repeats.
BACKOFF_SEC = (30, 120, 300, 600, 900)
#: The longest total wait for one step's run of infrastructure failures.
MAX_WAIT_SEC = 3600
#: The longest single sleep, so a suspended host or a clock change is noticed.
POLL_SEC = 60.0
#: The sleep and clock the wait uses (tests replace both).
_sleep = asyncio.sleep
_clock = time.time
#: The recorded cause codes of a harness exit and of an agent (JSON-RPC) error.
EXIT_CODES = frozenset({"AcpExitError"})
REMOTE_CODES = frozenset({"AcpRemoteError"})


def enabled(flow: dict | None) -> bool:
    """Whether the flow definition turned the wait on (``infra_wait: true``)."""
    return isinstance(flow, dict) and flow.get("infra_wait") is True


def transient_cause(cause: dict | None) -> bool:
    """Whether a failed session's recorded cause is an infrastructure failure.

    Unclear is never transient: a missing cause, an unknown code or an agent
    error whose text names no overload, 5xx or dropped connection.
    """
    from garuda.flows.long_step import transient_text

    if not isinstance(cause, dict):
        return False
    code, detail = cause.get("code"), cause.get("detail")
    if code in EXIT_CODES:
        return True
    return code in REMOTE_CODES and isinstance(detail, str) and transient_text(detail)


def _streak(rows: list[dict], step: str) -> list[dict]:
    """The step's trailing ``flow.infra_wait`` stops that waited (a capped one ends it)."""
    out = []
    for row in reversed([r for r in rows if r.get("step") == step]):
        stop = row.get("stop") if isinstance(row.get("stop"), dict) else {}
        wait = stop.get("wait") if isinstance(stop.get("wait"), dict) else {}
        if row.get("status") != "stopped" or stop.get("code") != STOP or wait.get("capped"):
            break
        out.append(wait)
    return out


def plan(rows: list[dict], step: str, *, now: float | None = None) -> dict:
    """The next wait of ``step`` from its receipts: ``{"n", "delay_sec", "waited_sec",
    "resume_at"}``, or ``{"n", "waited_sec", "capped": True}`` past :data:`MAX_WAIT_SEC`."""
    streak = _streak(rows, step)
    waited = sum(int(w.get("delay_sec") or 0) for w in streak)
    n = len(streak) + 1
    delay = BACKOFF_SEC[min(n, len(BACKOFF_SEC)) - 1]
    if waited + delay > MAX_WAIT_SEC:
        return {"n": n, "waited_sec": waited, "capped": True}
    now = _clock() if now is None else now
    return {"n": n, "delay_sec": delay, "waited_sec": waited, "resume_at": now + delay}


def message(failed: str, wait: dict, resume: str, *, waits: bool = True) -> str:
    """The stop's message: what failed, why it reads as infrastructure, and what happens."""
    head = (f"{failed}; this looks like an infrastructure failure (network, provider or "
            "harness exit), not the task")
    if wait.get("capped"):
        return (f"{head}; it failed {wait['n']} times in a row and the {MAX_WAIT_SEC}s wait "
                f"budget is used ({wait['waited_sec']}s waited), so Garuda stopped waiting; "
                f"{resume} runs the step again")
    if not waits:
        return (f"{head}; no process is waiting for it; {resume} runs the step again (after "
                f"the suggested {wait['delay_sec']}s, wait {wait['n']}, "
                f"{wait['waited_sec'] + wait['delay_sec']}s of {MAX_WAIT_SEC}s)")
    return (f"{head}; the process that ran it waits {wait['delay_sec']}s and runs the step "
            f"again (wait {wait['n']}, {wait['waited_sec'] + wait['delay_sec']}s of "
            f"{MAX_WAIT_SEC}s); if that process stops, {resume} runs it")


@dataclass(frozen=True)
class Pause:
    """A settled ``flow.infra_wait`` stop this process waits out."""

    flow_session: str
    step: str
    attempt: int
    n: int
    delay_sec: int
    resume_at: float
    #: A checked flow's ``flow_resume_checkpoint`` id: the wait is bound to it.
    checkpoint: str | None
    kind = "infra"

    def record(self, owner: dict) -> dict:
        return {"step": self.step, "attempt": self.attempt, "n": self.n,
                "delay_sec": self.delay_sec, "resume_at": self.resume_at,
                "checkpoint": self.checkpoint, "owner": owner}


def pending(store, flow_session: str) -> Pause | None:
    """The settled ``flow.infra_wait`` stop this process may wait out, else ``None``. Read only."""
    from garuda.flows import engine
    from garuda.flows.checked_quota import _PROTECTED, _closed

    try:
        meta = store.load_meta(flow_session)
        rows = engine.receipts(store, flow_session)
        entries = engine.journal(store, flow_session)
        unsettled = engine.unsettled_attempts(store, flow_session)
    except Exception:
        return None
    if not isinstance(meta, dict):
        return None
    policy = meta.get("publication_policy")
    checked = isinstance(policy, dict) and policy.get("kind") == "flow-verification"
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    checkpoint = meta.get("flow_resume_checkpoint")
    if not (meta.get("flow_state") == "stopped" and meta.get("status") == "failed"
            and (policy is None or checked)
            and not any(key in meta for key in _PROTECTED)
            and (not checked or (isinstance(checkpoint, dict)
                                 and isinstance(checkpoint.get("id"), str)))
            and stop.get("code") == STOP and isinstance(stop.get("step"), str)
            and not unsettled and entries and entries[-1].get("event") == "receipt"):
        return None
    last = entries[-1]
    receipt = next((r for r in rows if (r.get("step"), r.get("attempt"))
                    == (last.get("step"), last.get("attempt"))), {})
    recorded = receipt.get("stop") if isinstance(receipt.get("stop"), dict) else {}
    wait = recorded.get("wait") if isinstance(recorded.get("wait"), dict) else {}
    if not (receipt.get("step") == stop["step"] and type(receipt.get("attempt")) is int
            and receipt.get("status") == "stopped" and recorded.get("code") == STOP
            and not wait.get("capped") and type(wait.get("delay_sec")) is int
            and type(wait.get("n")) is int
            and isinstance(wait.get("resume_at"), (int, float))
            and (not checked or _closed(receipt))):
        return None
    return Pause(flow_session, stop["step"], receipt["attempt"], wait["n"], wait["delay_sec"],
                 float(wait["resume_at"]), checkpoint["id"] if checked else None)


def live_waiter(meta: dict) -> dict | None:
    """The ``flow_infra_wait`` record of a process alive and waiting, else ``None``."""
    from garuda.flows.checked_quota import live_waiter as alive

    return alive(meta, key=WAIT_KEY)


async def wait(store, pause: Pause, notify=None) -> bool:
    """Sleep until ``pause.resume_at``; True when the same settled stop is still there.

    Cancelled (Ctrl-C, SIGTERM), it returns False and leaves the settled stop for
    ``garuda flow resume``. It never launches anything itself.
    """
    from garuda.flows.checked_quota import _clear
    from garuda.runtime.ownership import current_owner

    owner = current_owner().to_dict()
    await asyncio.to_thread(store.update_meta, pause.flow_session, {WAIT_KEY: pause.record(owner)})
    if notify is not None:
        notify(pause)
    try:
        while (left := pause.resume_at - _clock()) > 0:
            await _sleep(min(left, POLL_SEC))
        same = await asyncio.to_thread(pending, store, pause.flow_session)
    except asyncio.CancelledError:
        return False
    finally:
        _clear(store, pause.flow_session, owner, key=WAIT_KEY)
    # Continued or changed meanwhile (a manual resume, a cancel): never continue it twice.
    return same == pause
