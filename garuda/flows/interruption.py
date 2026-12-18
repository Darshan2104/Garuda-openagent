"""Prove an interrupted unchecked flow attempt's processes gone (#1218).

An unchecked flow run (``garuda flow run`` without ``--check``) runs every
step in-process under a lineage token (:mod:`garuda.runtime.lineage_scope`).
When SIGTERM or Ctrl-C cancels it, the cancellation first runs every
launcher's cleanup (each ACP client closes its harness's process group). Then
:func:`prove` scans for any live process that still carries the run's token:
none means every process the attempt started has exited, except a descendant
that scrubbed its whole environment (the scan's documented limit).

A launch outside the scan (a Docker container, a native step's tools) is never
proved. Nothing here signals or kills a process.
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
    return {"version": 1, "proved": True, "backend": "lineage-scan", "launches": len(launches),
            "proved_facts": ["each harness's process group was closed by its ACP client",
                             "no live process carries this run's lineage token"]}
