"""Runs for the Runs-page charts check, written by the production session writers.

    python seed_runs_charts.py <sessions-dir> [manifest.json]

A realistic mix over two days: native runs that recorded prompt and completion tokens (a
priced model and an unpriced local one), one that recorded only a total, external-harness
and flow runs that record no tokens (some untimed), and every way a run ends: completed
(two of them verified), failed, cancelled, refused, and one abandoned mid-run. Prints a JSON
manifest the check reads.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from garuda.core.sessions import SessionStore
from garuda.runtime.session_state import STATE_VERSION, finished, interrupted
from garuda.types import AgentResult

PRICED = "openrouter/anthropic/claude-sonnet-4"
LOCAL = "local/qwen3.5-4b"

#: (kind, agent, outcome, prompt, completion, seconds); seconds None = no end recorded.
RUNS = [
    ("native", "build", "completed", 18200, 2100, 174),
    ("native", "plan", "completed", 9400, 1800, 62),
    ("acp", "claude", "completed", None, None, None),
    ("native", "build", "failed", 31000, 4200, 421),
    ("flow", "flow:review-loop", "completed", None, None, 912),
    ("native", "review", "completed", 12800, 950, 95),
    ("local", "build", "completed", 44100, 5200, 1310),
    ("native", "build", "verified", 22600, 3100, 205),
    ("acp", "claude", "completed", None, None, 260),
    ("native", "plan", "cancelled", 3900, 300, 41),
    ("native", "build", "completed", 27400, 3900, 318),
    ("total", "build", "completed", None, None, 140),
    ("acp", "codex", "failed", None, None, None),
    ("native", "review", "refused", 2100, 120, 12),
    ("local", "build", "failed", 51800, 6100, 1785),
    ("native", "build", "completed", 15200, 2400, 151),
    ("flow", "flow:review-loop", "failed", None, None, 2460),
    ("native", "plan", "completed", 8100, 1500, 58),
    ("acp", "claude", "completed", None, None, 333),
    ("native", "build", "verified", 36500, 5600, 486),
    ("native", "review", "completed", 11900, 900, 88),
    ("local", "build", "completed", 39800, 4700, 1102),
    ("native", "build", "failed", 24800, 2900, 264),
    ("acp", "claude", "completed", None, None, None),
    ("native", "build", "completed", 20500, 2600, 196),
    ("native", "plan", "completed", 7600, 1400, 49),
    ("flow", "flow:review-loop", "completed", None, None, 1530),
    ("native", "build", "completed", 29900, 4100, 377),
    ("native", "review", "completed", 13400, 1100, 102),
    ("native", "build", "abandoned", None, None, None),
]

TASKS = {
    "build": "Add retry with jitter to the HTTP client and cover it with tests",
    "plan": "Plan the migration of the settings loader to the new schema",
    "review": "Review the diff for the queue scheduler change",
    "claude": "Fix the flaky upload test in the API package",
    "codex": "Port the CSV exporter to streaming writes",
    "flow:review-loop": "Implement and review: paginate the audit log endpoint",
}


def run_id(i: int) -> str:
    return f"30000000-0000-0000-0000-{i:012d}"


def seed(root: Path) -> dict:
    store = SessionStore(root)
    start = datetime.now(timezone.utc) - timedelta(days=2, hours=1)
    manifest = {"runs": []}
    for i, (kind, agent, outcome, prompt, completion, seconds) in enumerate(RUNS):
        sid = run_id(i)
        model = {"native": PRICED, "total": PRICED, "local": LOCAL, "flow": "flow"}.get(kind, f"acp:{agent}")
        task = f"{TASKS[agent]} (#{i + 1})"
        store.begin(sid, task=task, model=model, agent=agent, workspace="/tmp", name=f"charts-{i + 1}")
        created = start + timedelta(minutes=95 * i)
        ended = created + timedelta(seconds=seconds) if seconds else created
        if kind in ("native", "local", "total") and outcome != "abandoned":
            usage = ({"total_tokens": 23800} if kind == "total" else
                     {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion})
            store.finish(sid, AgentResult(success=outcome in ("completed", "verified"), final_message="done",
                                          messages=[], turns=3 + i % 9, metadata={"usage": usage}))
        updates = {"created_at": created.isoformat(), "updated_at": ended.isoformat()}
        if kind == "flow":
            updates.update({"kind": "flow", "flow": {"name": "review-loop", "steps": ["code", "review"]},
                            "flow_state": outcome})
        if outcome in ("completed", "failed"):
            updates.update({"status": outcome if kind in ("acp", "flow") else ("success" if outcome == "completed" else "failed"),
                            "state": finished(success=outcome == "completed")})
        elif outcome == "verified":
            updates.update({"status": "success", "state": finished(
                success=True, verification={"status": "passed", "authority": "user-config"})})
        elif outcome == "cancelled":
            updates.update({"status": "cancelled", "state": interrupted(cancelled=True)})
        elif outcome == "refused":
            updates.update({"status": "refused", "state": {
                "version": STATE_VERSION, "process": "exited", "work": "stopped", "outcome": "refused",
                "verification": {"status": "unavailable"}, "self_check": None}})
        elif outcome == "abandoned":
            # Says running, but its log went quiet long ago: the list draws it abandoned.
            updates.update({"status": "running"})
            events = store.events_path(sid)
            events.write_text(json.dumps({"type": "model_request", "data": {}}) + "\n", encoding="utf-8")
            old = time.time() - 3600
            os.utime(events, (old, old))
        store.update_meta(sid, updates)
        manifest["runs"].append({"id": sid, "kind": kind, "agent": agent, "outcome": outcome, "task": task,
                                 "prompt": prompt, "completion": completion, "seconds": seconds,
                                 "model": model})
    return manifest


if __name__ == "__main__":
    result = json.dumps(seed(Path(sys.argv[1])))
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(result, encoding="utf-8")
    print(result)
