"""A resume never accepts a read-only step's stray change (#1217).

A ``no-edits`` step that changed the workspace anyway stops the flow with
``flow.no_edits_changed``; its receipt keeps a per-path record of the change
(:attr:`garuda.workspace.no_edits.GuardResult.stray`). Before a resume runs any
step, :func:`refusal` reads the workspace once and refuses while any recorded
change is still there, naming the paths. Garuda never reverts or deletes them:
the user removes or restores each path, then resumes.

A receipt written before the per-path record existed has no ``stray`` list and
is ignored (its resume behaves as before).
"""

from __future__ import annotations

from pathlib import Path

from garuda.workspace.no_edits import GuardResult, ManifestIncomplete, describe, manifest, still_there

STOP_CODE = "flow.no_edits_changed"


def _attempt(receipt: dict) -> int:
    attempt = receipt.get("attempt", 0)
    return attempt if isinstance(attempt, int) else 0


def pending(receipts: list[dict]) -> list[dict]:
    """The latest receipt of each step that stopped on a recorded stray change
    and has no later ``done`` attempt."""
    latest: dict[str, dict] = {}
    for receipt in receipts:
        if not isinstance(receipt, dict) or not isinstance(receipt.get("step"), str):
            continue
        held = latest.get(receipt["step"])
        if held is None or _attempt(receipt) >= _attempt(held):
            latest[receipt["step"]] = receipt
    out = []
    for step, receipt in latest.items():
        stop = receipt.get("stop")
        record = receipt.get("no_edits")
        if (receipt.get("status") != "stopped" or not isinstance(stop, dict)
                or stop.get("code") != STOP_CODE or not isinstance(record, dict)
                or record.get("result") != "changed"):
            continue
        stray = record.get("stray")
        if not isinstance(stray, list) or not stray:
            continue
        if any(r.get("step") == step and r.get("status") == "done"
               and _attempt(r) > _attempt(receipt) for r in receipts if isinstance(r, dict)):
            continue
        out.append(receipt)
    return out


def _next(workspace) -> str:
    return (f"Next: inspect them in {Path(workspace)} (git status), "
            "remove or restore each path yourself, then")


def refusal(receipts: list[dict], workspace, next_step: str):
    """A ``flow.no_edits_changed`` stop while a recorded stray change is still
    in ``workspace``; ``None`` when there is nothing to refuse."""
    from garuda.flows.engine import FlowStopped

    stopped = pending(receipts)
    if not stopped:
        return None
    try:
        current = manifest(workspace)
    except ManifestIncomplete as exc:
        first = stopped[0]
        return FlowStopped(
            STOP_CODE,
            f"step {first['step']} (attempt {_attempt(first)}) is read-only but changed the "
            f"workspace, and the workspace could not be listed to check that change is gone "
            f"({exc}). Garuda never reverts your files. {_next(workspace)} {next_step}.",
            step=first["step"])
    for receipt in stopped:
        record = receipt["no_edits"]
        left = still_there(record["stray"], current)
        if not left:
            continue
        partial = ("" if record.get("stray_complete") is True
                   else " (only the first recorded paths are checked)")
        return FlowStopped(
            STOP_CODE,
            f"step {receipt['step']} (attempt {_attempt(receipt)}) is read-only but changed the "
            f"workspace, and that change is still there: {describe(left)}{partial}. "
            f"Garuda never reverts your files. {_next(workspace)} {next_step}.",
            step=receipt["step"])
    return None


def stop_message(check: GuardResult, workspace, next_step: str) -> str:
    """The first ``flow.no_edits_changed`` stop's message for a read-only step."""
    named = describe(check.stray)
    if named and len(check.changed) > len(check.stray):
        named += f" (of {len(check.changed)} changed paths)"
    paths = f": {named}" if named else ""
    return (f"{check.summary()}{paths}. Garuda reverted nothing. {_next(workspace)} "
            f"{next_step}; a resume refuses while they are still there.")
