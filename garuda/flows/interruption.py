"""Prove an interrupted unchecked flow attempt's processes gone (#1218).

An unchecked flow run (``garuda flow run`` without ``--check``) runs every
step in-process under a lineage token (:mod:`garuda.runtime.lineage_scope`).
When SIGTERM or Ctrl-C cancels it, the cancellation first runs every
launcher's cleanup (each ACP client closes its harness's process group). Then
:func:`prove` scans for any live process that still carries the run's token:
none means every process the attempt started has exited, with two documented
limits. A descendant that cleared its whole environment does not carry the
token. Neither does work handed to another long-lived service: a process
started through an already running tmux server (``tmux new -d``), the Docker
daemon (``docker run -d``), systemd (``systemd-run --user``) or launchd
(``launchctl``, ``open`` on macOS) is that service's child, not the harness's,
so it is outside the proof.

A launch outside the scan (a Docker container, a native step's tools) is never
proved, and neither is a delegate edit or orchestrate attempt that began applying its
workers' changes in Garuda's own process (:func:`attempt_proof`). Nothing here
signals or kills a process.
"""

from __future__ import annotations

import os
import time

#: How long survivors are re-scanned (a killed process may still be exiting).
SURVIVOR_WINDOW_SEC = 2.0
SURVIVOR_POLL_SEC = 0.1


def _unproved(why: str, survivors: list[int] | None = None) -> dict:
    return {"version": 1, "proved": False, "why": why, "survivors": list(survivors or [])}


def prove(lineage, pending, *, scan=None) -> dict:
    """The interruption proof for the unsettled ``(step, attempt)`` pairs of one run.

    ``scan`` is :func:`garuda.runtime.ownership.token_scan` unless a test
    injects one (looked up at call time).
    """
    from garuda.runtime import ownership
    from garuda.runtime.recovery import RecoveryError, _process_identity

    launches = [launch for step, attempt in pending
                for launch in lineage.for_attempt(step, attempt)]
    for launch in launches:
        if launch.get("unscanned"):
            return _unproved(f"{launch['step']} ({launch['launch']}) {launch['unscanned']}")
    scan = scan or ownership.token_scan
    try:
        identity = _process_identity(os.getpid())
    except (RecoveryError, OSError) as exc:
        return _unproved(f"Garuda's own start identity cannot be read ({exc})")
    if not identity:
        return _unproved("Garuda's own start identity cannot be read")
    deadline = time.monotonic() + SURVIVOR_WINDOW_SEC
    while True:
        survivors, why = scan(lineage.token, identity)
        if survivors is None:
            return _unproved(why or "the process scan was inconclusive")
        if not survivors:
            break
        if time.monotonic() >= deadline:
            listed = ", ".join(str(pid) for pid in survivors)
            return _unproved(f"live process(es) {listed} still carry this run's lineage token",
                             survivors)
        time.sleep(SURVIVOR_POLL_SEC)
    facts = (["each harness's process group was closed by its ACP client"] if launches
             else ["no harness was launched"])
    return {"version": 1, "proved": True, "backend": "lineage-scan", "launches": len(launches),
            "proved_facts": [*facts, "no live process carries this run's lineage token"]}


def attempt_proof(proof: dict, flow_dir, step_id: str, attempt: int) -> dict:
    """``proof`` as it holds for one attempt.

    A delegate edit or orchestrate attempt whose last ``combine`` progress record is
    ``applying`` or ``applied`` may have written its workers' changes into the
    workspace from Garuda's own process, which no process scan accounts for,
    so it is never proved (docs/workflows/recovery.md); a later attempt is
    refused by ``DelegateEditRun.earlier_combine`` either way.
    """
    from garuda.flows.delegate import progress_path, read_progress

    records = read_progress(progress_path(flow_dir, step_id, attempt))
    rows = [row for row in records if row.get("event") == "combine"]
    status = rows[-1].get("status") if rows else None
    if status not in ("applying", "applied"):
        return proof
    orchestrated = any(row.get("event") == "start" and isinstance(row.get("orchestrate"), dict)
                       for row in records)
    who = "(orchestrate step) had started writing its agents'" if orchestrated \
        else "(delegate edit) had started writing its workers'"
    why = (f"{step_id} {who} changes into the "
           f"workspace (combine: {status}) and did not settle")
    if proof.get("proved") is not True:
        why = f"{why}; {proof.get('why')}"
    return _unproved(why, proof.get("survivors"))
