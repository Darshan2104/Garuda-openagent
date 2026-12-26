"""Seed Home (#1269) with one ordinary day, written by the production writers.

    GARUDA_GLOBAL_SETTINGS=<file> python seed_home.py SESSIONS_DIR

Two flows at work (one waiting for an answer), one paused on its deadline, one on a usage
limit, one crashed run, seven finished ones and the day's recorded usage: every name here is
invented. The usage and login records live beside the settings file.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from garuda.acp.approval_channel import FileApprovalChannel
from garuda.acp.broker import ApprovalRequest
from garuda.config import garuda_yaml as gy
from garuda.core.events import EventStore, EventType
from garuda.core.sessions import SessionStore
from garuda.flows import engine, launches
from garuda.observability import usage as usage_ledger
from garuda.runtime import session_state
from garuda.types import AgentResult

STEPS = ["plan", "build", "test", "review", "publish"]
IDS = {name: f"00000000-0000-0000-1269-{index:012d}" for index, name in enumerate(
    ("ship", "ship_build", "docs", "docs_check", "deadline", "quota", "crashed"), start=1)}
DONE = [
    ("Fix the date picker", "Dates before 1970 open on the right month", "claude", True, True, 9),
    ("Read the crash logs", "Say why the nightly job stopped twice", "native", True, None, 4),
    ("Update the changelog", "List what changed since the last release", "codex", True, None, 6),
    ("Try the new parser", "Swap the parser and run the slow tests", "claude", False, False, 31),
    ("Rename the settings", "Use one name for the timeout setting", "native", True, True, 12),
    ("Look at the open issues", "Group them by the part of the app", "native", True, None, 3),
    ("Speed up the tests", "Find the ten slowest tests and say why", "codex", True, True, 48),
]
#: The command of the waiting request; the check compares it with what the page shows.
ASKS = "npm publish --dry-run"


def at(minutes_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def seed(root: Path, owner: dict | None = None) -> dict:
    """``owner``: the live process that the waiting request belongs to (seed_sessions)."""
    import seed_sessions

    store = SessionStore(root)

    def begin(sid, name, task, minutes, *, runtime=None, model="flow", **meta):
        store.begin(sid, task=task, model=model, agent="build", workspace="/tmp/project",
                    name=name.lower().replace(" ", "-"))
        store.update_meta(sid, {"created_at": at(minutes), **({"runtime_segments": [
            {"runtime_id": runtime, "segment_id": "seg-1"}]} if runtime else {}), **meta})

    def flow(sid, name, task, minutes, steps, now=None, done=(), **meta):
        begin(sid, name, task, minutes, kind="flow", flow={"name": "build-and-ship", "steps": steps}, **meta)
        directory = engine.flow_dir(store, sid)
        (directory / "receipts").mkdir(parents=True, exist_ok=True)
        for index, step in enumerate(steps):
            if step in done:
                engine._write_once(directory / "receipts" / f"{step}-1.json", {
                    "index": index, "step": step, "role": "coder", "attempt": 1, "session_id": None,
                    "success": True, "status": "done", "inputs": [], "outputs": []})
        if now:
            engine._append(directory / engine.JOURNAL, {
                "event": "intent", "index": steps.index(now), "step": now, "attempt": 1, "at": at(minutes / 2)})
        return directory

    def step(sid, parent, directory, name, runtime, model, minutes, work="running"):
        begin(sid, f"{name} step", name, minutes, runtime=runtime, model=model,
              state={**session_state.started(), "work": work},
              flow_step={"flow_session": parent, "step": name, "attempt": 1})
        launches.write(directory, name, 1, {"session_id": sid, "started_at": at(minutes)})

    directory = flow(IDS["ship"], "Ship the export page", "Add CSV export to the reports page, with tests",
                     24.3, STEPS, "build", ("plan",), flow_state="running", state=session_state.started())
    step(IDS["ship_build"], IDS["ship"], directory, "build", "claude", "sonnet", 12)
    directory = flow(IDS["docs"], "Check the docs", "Find broken links and old commands in the guides",
                     7.1, ["read", "check", "report"], "check", ("read",),
                     flow_state="running", state=session_state.started())
    step(IDS["docs_check"], IDS["docs"], directory, "check", "codex", "gpt-5", 3, work="waiting")
    directory = flow(IDS["deadline"], "Move to the new API", "Replace the old client in every service", 95,
                     ["plan", "build", "review"], None, ("plan",), flow_state="stopped", status="failed",
                     state=session_state.finished(success=False),
                     flow_stop={"code": engine.DEADLINE_STOP, "step": "build",
                                "message": "build ran past its deadline of 60 min"})
    engine._write_once(directory / "receipts" / "build-1.json", {
        "index": 1, "step": "build", "role": "coder", "attempt": 1, "session_id": None, "success": False,
        "status": "stopped", "inputs": [], "outputs": [],
        "stop": {"code": engine.DEADLINE_STOP, "step": "build", "message": "deadline"}})
    reset = int(time.time()) + 95 * 60
    flow(IDS["quota"], "Translate the help pages", "Translate the help pages to German", 130,
         ["translate", "review"], None, (), flow_state="stopped", status="failed",
         state=session_state.finished(success=False),
         flow_stop={"code": "flow.quota_wait", "step": "translate", "message": "usage limit reached",
                    "cause": {"code": "harness.limit_reached",
                              "limit": {"resets_at": reset, "rate_limit_type": "five_hour"}}},
         quota_recovery={"state": "waiting-for-quota", "reset_at": reset, "next_check": reset + 60})
    begin(IDS["crashed"], "Clean up old branches", "List branches nobody used this year", 40, model="m/x",
          state=session_state.started({"pid": 2_000_000_000, "identity": "gone", "pgid": 1, "epoch": "e"}))

    for index, (name, task, runtime, ok, verified, minutes) in enumerate(reversed(DONE)):
        sid = f"00000000-0000-0000-1270-{index:012d}"
        native = runtime == "native"
        begin(sid, name, task, minutes * 1.6 + 5, runtime=None if native else runtime,
              model="openrouter/m/x" if native else "acp:" + runtime)
        if native:
            events = EventStore(session_id=sid, persist_path=store.events_path(sid))
            usage_ledger.attach(events, store)
            events.append(EventType.MODEL_RESPONSE, {"model": "openrouter/m/x", "usage": {
                "prompt_tokens": 182_000, "completion_tokens": 9_400, "total_tokens": 191_400}})
        store.finish(sid, AgentResult(success=ok, final_message="ok", messages=[], turns=3, metadata={
            **({"completion_gate": {"authoritative_grader_verdict": verified}} if verified is not None else {})}))
        if not native:
            usage_ledger.record_acp_usage(store, sid, runtime_id=runtime, adapter_version="0.1.0",
                                          segment="seg-1", usage={"cost_usd": 0.84} if runtime == "claude" else {})
        store.update_meta(sid, {"updated_at": at(minutes)})
    if owner is None:
        _, owner = seed_sessions._asker()
    from garuda.acp import approval_channel

    publishing = approval_channel._publishing_owner
    approval_channel._publishing_owner = lambda: owner
    try:
        FileApprovalChannel(store.session_dir(IDS["docs_check"]) / "approvals", IDS["docs_check"]).publish(
            ApprovalRequest("a1", f"bash({{'command': '{ASKS}'}})", "terminal", "codex", IDS["docs_check"]),
            ceiling="smart", expires_at=time.time() + 1500)
    finally:
        approval_channel._publishing_owner = publishing
    path = gy.user_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(gy.dump({"version": 1, "roles": {
        "planner": {"harness": "claude", "model_id": "opus"}, "coder": {"harness": "claude", "model_id": "sonnet"},
        "tester": {"harness": "codex", "model_id": "gpt-5"}, "reviewer": {"harness": "codex", "model_id": "gpt-5"}}}))
    _logins()
    return IDS


def _logins() -> None:
    """Recorded readings: Claude Code logged in, Codex logged out (no harness is started)."""
    from garuda.acp import login_probe
    from garuda.interfaces.web.runtimes import registry_from_context

    manifests = {m.runtime_id: m for m in registry_from_context({}, ".").manifests}
    for name, answer in (("claude", (0, '{"loggedIn": true}')), ("codex", (1, "Not logged in"))):
        login_probe.probe_login(manifests[name], cache_ttl=0, now=time.time() - 600,
                                run=lambda argv, timeout, answer=answer: answer)


if __name__ == "__main__":
    seed(Path(sys.argv[1]))
