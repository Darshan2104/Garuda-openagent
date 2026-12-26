"""The flow picture (#1270), live in the browser.

Run by ``run_checks.py``, which seeds the store with :func:`seed` and starts a read-only
dashboard over it. The records are written with the production writers (session store, engine
journal and receipts, launch records, usage ledger); names are made up. What only a browser
shows:

* a working flow changes in place: the same svg and nodes, the focus, the picked node and the
  scroll position are kept while tasks finish, a round is added and a step ends;
* the clocks tick between reads; when the flow is over nothing moves and nothing is polled;
* parallel steps, 12 tasks and 40 tasks are readable: no node covers another, no text leaves
  its node, finished tasks fold into one node that lists them;
* every node is reached with Tab, walks with the arrows, is picked with Enter and let go with
  Escape, and has a name that says what it is, how it is and who does it;
* what is not recorded is said ("unknown", "not reported"), never a zero or a guess;
* retried, paused, failed, crashed, stopped and old flows, long names, both themes, 820 px and
  the phone list with the same facts.

    python tests/browser/check_flow_picture.py --seed ROOT   # what the runner does first
"""

import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8897/")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
DEAD_OWNER = {"pid": 2_000_000_000, "identity": "gone", "pgid": 1, "epoch": "e"}
HOSTILE = '<img src=x onerror="window.pwned=1"><b>bold</b>'

#: role -> (runtime, model): the invented crew.
CREW = {"planner": ("claude", "opus"), "coder": ("codex", "gpt-codex"),
        "designer": ("claude", "sonnet"), "tester": ("native", "qwen3-coder"),
        "reviewer": ("claude", "opus"), "writer": ("claude", "sonnet"), "lead": ("claude", "opus")}
TWELVE = (("column-picker", "designer", 88), ("stream-rows", "coder", 141),
          ("quote-and-escape", "coder", 97), ("date-formats", "coder", 120),
          ("export-button", "designer", 76), ("unit-tests-rows", "tester", 164),
          ("permission-check", "coder", 109), ("large-file-test", "tester", None),
          ("progress-bar", "designer", None), ("cancel-export", "coder", None),
          ("error-messages", "writer", None), ("audit-log-entry", "coder", None))


def _at(seconds_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


class Flow:
    """One flow's records, written step by step. ``steps`` is ``[(id, kind, roles)]``."""

    def __init__(self, sid, name, task, steps, *, ago, plan=True, owner=None):
        from garuda.core.sessions import SessionStore
        from garuda.flows import engine
        from garuda.runtime import session_state

        self.store, self.engine, self.sid = SessionStore(), engine, sid
        self.index = {step[0]: i for i, step in enumerate(steps)}
        self.count = 0
        self.store.begin(sid, task=task, model="flow", agent=f"flow:{name}",
                         workspace="/tmp/project", name=name[:48].rstrip("-"))
        members = {"role": lambda roles: [(None, r) for r in roles],
                   "parallel": lambda roles: [(None, r) for r in roles],
                   "orchestrate": lambda roles: [("lead", roles[0])] + [(f"agent {r}", r) for r in roles[1:]],
                   "check": lambda roles: []}
        record = {"version": 1, "steps": [{"id": step, "kind": kind, "members": [
            {"part": part, "role": role, "runtime": CREW[role][0], "model": CREW[role][1]}
            for part, role in members[kind](roles)]} for step, kind, roles in steps]}
        self.store.update_meta(sid, {
            "kind": "flow", "flow": {"name": name, "steps": [s[0] for s in steps]},
            "flow_state": "running", "state": session_state.started(owner), "created_at": _at(ago),
            **({"flow_plan": record} if plan else {})})
        self.dir = engine.flow_dir(self.store, sid)
        for part in ("receipts", "progress"):
            (self.dir / part).mkdir(parents=True, exist_ok=True)

    def journal(self, event, step, attempt, ago):
        self.engine._append(self.dir / self.engine.JOURNAL, {
            "event": event, "index": self.index[step], "step": step, "attempt": attempt, "at": _at(ago)})

    def session(self, label, attempt, role, ago, *, model=None, tokens=None, metered=None,
                reported=None):
        """A step session, its launch record and what it used."""
        from garuda.flows import launches
        from garuda.runtime import session_state

        self.count += 1
        sid = f"{self.sid[:-4]}{self.count:04x}"[:24] + self.sid[24:32] + f"{self.count:04x}"
        runtime, own = CREW[role]
        self.store.begin(sid, task=label, model="m/x", agent=role, workspace="/tmp/project")
        self.store.update_meta(sid, {
            "state": session_state.started(), "created_at": _at(ago),
            "role": {"name": role, "runtime_id": runtime, "model_id": own if model is None else model},
            "flow_step": {"flow_session": self.sid, "step": label, "attempt": attempt}})
        launches.write(self.dir, label, attempt, {"session_id": sid, "started_at": _at(ago)})
        self.use(sid, runtime, own, tokens=tokens, metered=metered, reported=reported)
        return sid

    def use(self, sid, runtime, model, *, tokens=None, metered=None, reported=None):
        from garuda.observability.ledger import DELTA, NATIVE, SNAPSHOT, Ledger

        base = {"session_id": sid, "time": time.time(), "harness": runtime, "model": model}
        if tokens is not None:
            Ledger().append({**base, "kind": NATIVE if runtime == "native" else DELTA,
                             "key": f"t:{sid}:{tokens}", "input_tokens": tokens - 1000, "output_tokens": 1000,
                             "total_tokens": tokens, **({"cost_usd": metered, "calls": 1} if metered is not None else {})})
        if reported is not None:
            Ledger().append({**base, "kind": SNAPSHOT, "key": f"s:{sid}:{reported}", "adapter": runtime,
                             "adapter_version": "1", "segment": f"{runtime}:1:{sid[-8:]}", "cost_usd": reported})

    def done(self, step, attempt, ago, sec, *, role=None, session=None, status="done", stop=None, **extra):
        self.engine._write_once(self.dir / "receipts" / f"{step}-{attempt}.json", {
            "index": self.index[step], "step": step, "role": role, "attempt": attempt, "session_id": session,
            "success": status == "done", "status": status, "inputs": [], "outputs": [],
            "started_at": _at(ago + sec), "finished_at": _at(ago), "duration_ms": int(sec * 1000),
            "role_plan": self.plan_of(role) if role else None,
            **({"stop": {"code": stop[0], "message": stop[1]}} if stop else {}), **extra})
        self.journal("receipt", step, attempt, ago)

    @staticmethod
    def plan_of(role):
        return {"name": role, "runtime_id": CREW[role][0], "kind": "acp", "model_id": CREW[role][1]}

    def ran(self, step, role, ago, sec, attempt=1, **use):
        """A finished role step."""
        self.journal("intent", step, attempt, ago + sec)
        self.done(step, attempt, ago, sec, role=role,
                  session=self.session(step, attempt, role, ago + sec, **use))

    def progress(self, step, attempt, row, ago=0.0):
        self.engine._append(self.dir / "progress" / f"{step}-{attempt}.delegate.jsonl", {**row, "at": _at(ago)})

    def finish(self, *, success=True, **meta):
        from garuda.runtime import session_state

        self.store.update_meta(self.sid, {
            "flow_state": "completed" if success else "stopped", "status": "completed" if success else "failed",
            "state": session_state.finished(success=success), **meta})


def _round(flow, step, number, tasks, ago, *, attempt=1, lead=()):
    flow.progress(step, attempt, {
        "event": "lead", "status": "settled", "turn": number, "decision": "tasks", "session_ids": list(lead),
        "tasks": [{"id": f"r{number}-{name}", "agent": role, "paths": [], "inputs": [],
                   "task": f"Do {name.replace('-', ' ')} for the export. {HOSTILE}"} for name, role in tasks]}, ago)


def _task(flow, step, number, name, role, ago, sec, status="done", reason=None, *, attempt=1, session=None):
    use = {"coder": {"tokens": 210_000}, "tester": {"tokens": 320_000, "metered": 0.19},
           "designer": {"reported": 0.52}, "writer": {"reported": 0.2}}.get(role, {})
    label = f"r{number}-{name}"
    session = session or flow.session(f"{step}:{label}", attempt, role, ago + sec, **use)
    flow.progress(step, attempt, {"event": "task", "id": label, "round": number, "agent": role, "role": role,
                                  "runtime": CREW[role][0], "model": CREW[role][1], "session_id": session,
                                  "status": status, "reason": reason, "changed": [], "notes": None}, ago)


def _begin_crew(flow, step, ago, *, attempt=1):
    flow.journal("intent", step, attempt, ago)
    flow.progress(step, attempt, {"event": "start", "orchestrate": {
        "lead": "lead", "agents": {r: {"role": r} for r in CREW if r != "lead"}, "max_rounds": 5, "max_parallel": 6},
        "agents": {r: {"role": r, "runtime": CREW[r][0], "model": CREW[r][1]} for r in CREW if r != "lead"}}, ago)


SHIP = [("plan", "role", ["planner"]), ("explore", "parallel", ["coder", "designer"]),
        ("build", "orchestrate", ["lead", "coder", "designer", "tester", "writer"]),
        ("review", "parallel", ["reviewer", "tester"]), ("release-note", "role", ["writer"])]
IDS = {name: f"00000000-0000-4000-8000-{i:08x}0000" for i, name in enumerate(
    ("ship", "forty", "linear", "retry", "paused", "failed", "crashed", "stopped", "waiting", "longnames",
     "old", "crewdone", "manyroles"), start=0xa0)}


def ship(sid=IDS["ship"], name="ship-a-feature"):
    flow = Flow(sid, name, "Add CSV export to the reports page", SHIP, ago=1458)
    flow.ran("plan", "planner", 1320, 130, reported=0.61)
    flow.journal("intent", "explore", 1, 1310)
    members = [{"role": role, "session_id": flow.session(f"explore:{role}", 1, role, 1310, **use), "success": True,
                "outputs": [], "role_plan": flow.plan_of(role)}
               for role, use in (("coder", {"tokens": 480_000}), ("designer", {"reported": 0.44}))]
    flow.done("explore", 1, 900, 410, members=members)
    _begin_crew(flow, "build", 612)
    lead = flow.session("build:lead-1", 1, "lead", 610, reported=1.3)
    _round(flow, "build", 1, [(n, r) for n, r, _s in TWELVE], 560, lead=[lead])
    for name_, role, sec in TWELVE:
        if sec:
            _task(flow, "build", 1, name_, role, 540 - sec, sec)
    for name_, role, ago in (("large-file-test", "tester", 73), ("progress-bar", "designer", 48), ("cancel-export", "coder", 31)):
        flow.session(f"build:r1-{name_}", 1, role, ago)
    return flow


def seed(root: Path) -> None:
    ship()
    solo = [("plan", "role", ["planner"]), ("fix", "role", ["coder"]), ("check", "check", []), ("review", "role", ["reviewer"])]

    forty = Flow(IDS["forty"], "move-the-reports", "Move every report to the new table", [SHIP[0], SHIP[2], SHIP[4]], ago=4000)
    forty.ran("plan", "planner", 3800, 190, reported=0.8)
    _begin_crew(forty, "build", 3700)
    roles = ("coder", "designer", "tester", "writer")
    for number in range(1, 5):
        tasks = [(f"report-{(number - 1) * 10 + i + 1}", roles[i % 4]) for i in range(10)]
        _round(forty, "build", number, tasks, 3600 - number * 700)
        for i, (name, role) in enumerate(tasks):
            if number < 4 or i < 3:
                failed = (number, i) == (2, 5)
                _task(forty, "build", number, name, role, 3000 - number * 700 + i, 300 + i * 20, "failed" if failed else "done",
                      "changed files outside its paths" if failed else None)
            elif i < 7:
                forty.session(f"build:r4-{name}", 1, role, 60 + i * 9)
        if number < 4:
            forty.progress("build", 1, {"event": "round", "round": number, "status": "settled"}, 2900 - number * 700)

    linear = Flow(IDS["linear"], "fix-the-date-picker", "The date picker is cut off on small screens", solo, ago=900)
    linear.ran("plan", "planner", 800, 95, reported=0.21)
    linear.ran("fix", "coder", 300, 480)
    linear.journal("intent", "check", 1, 290)
    linear.done("check", 1, 250, 40)
    linear.ran("review", "reviewer", 60, 180, reported=0.4)
    linear.finish(review="approved")

    retry = Flow(IDS["retry"], "import-speed-up", "Make the nightly import faster", solo, ago=2000)
    retry.ran("plan", "planner", 1900, 95)
    for attempt, ago in ((1, 1500), (2, 1000)):
        retry.journal("intent", "fix", attempt, ago + 200)
        retry.done("fix", attempt, ago, 200, role="coder", session=retry.session("fix", attempt, "coder", ago + 200, tokens=90_000),
                   status="stopped", stop=("flow.step_failed", "Two tests still fail."))
    retry.journal("intent", "fix", 3, 184)
    retry.session("fix", 3, "coder", 184, tokens=30_000)

    paused = Flow(IDS["paused"], "weekly-dependency-check", "Update what is safe to update", solo, ago=3000)
    paused.ran("plan", "planner", 2800, 120, reported=0.3)
    paused.journal("intent", "fix", 1, 2700)
    stop = {"code": "flow.quota_wait", "step": "fix", "message": "codex usage limit reached"}
    paused.done("fix", 1, 2400, 300, role="coder", session=paused.session("fix", 1, "coder", 2700), status="stopped",
                stop=("flow.quota_wait", stop["message"]))
    paused.finish(success=False, flow_stop=stop)

    failed = Flow(IDS["failed"], "compare-queues", "Compare three queue libraries", solo, ago=3000)
    failed.ran("plan", "planner", 2800, 120, reported=0.3)
    failed.journal("intent", "fix", 1, 2700)
    stop = {"code": "flow.step_failed", "step": "fix", "message": "The harness exited before it answered."}
    failed.done("fix", 1, 2400, 300, role="coder", session=failed.session("fix", 1, "coder", 2700), status="stopped",
                stop=(stop["code"], stop["message"]))
    failed.finish(success=False, flow_stop=stop)

    crashed = Flow(IDS["crashed"], "write-the-guide", "Bring the setup guide up to date", [SHIP[0], SHIP[2], SHIP[4]], ago=3000, owner=DEAD_OWNER)
    crashed.ran("plan", "planner", 2800, 120)
    _begin_crew(crashed, "build", 2700)
    _round(crashed, "build", 1, [(n, r) for n, r, _s in TWELVE[:5]], 2600)
    _task(crashed, "build", 1, *TWELVE[0][:2], 2500, 80)
    _task(crashed, "build", 1, *TWELVE[1][:2], 2400, 90, "failed", "its session failed")

    stopped = Flow(IDS["stopped"], "move-settings", "Move the settings to one file", solo, ago=700)
    stopped.ran("plan", "planner", 600, 60)
    stopped.journal("intent", "fix", 1, 590)
    stopped.session("fix", 1, "coder", 590)
    from garuda.runtime import session_state

    stopped.store.update_meta(stopped.sid, {"flow_state": "interrupted", "status": "cancelled",
                                            "state": session_state.interrupted(cancelled=True)})

    waiting = Flow(IDS["waiting"], "refresh-the-docs", "Check every link in the docs", solo, ago=500)
    waiting.ran("plan", "planner", 400, 90, reported=0.1)
    waiting.journal("intent", "fix", 1, 380)
    waiting.session("fix", 1, "coder", 380)

    word = "a-very-long-name-that-an-agent-or-a-person-gave-this-piece-of-work-"
    CREW["reviewer-of-the-long-winded-kind"] = ("opencode", "provider/some-model-with-a-very-long-name-and-a-date-2026-12-01")
    long = Flow(IDS["longnames"], word + "flow", "Long names " + "and more words " * 40, [
        (word + "one", "role", ["reviewer-of-the-long-winded-kind"]),
        ("build", "orchestrate", ["lead", "coder", "reviewer-of-the-long-winded-kind"]), (word + "three", "role", ["coder"])], ago=900)
    long.ran(word + "one", "reviewer-of-the-long-winded-kind", 700, 60)
    _begin_crew(long, "build", 600)
    _round(long, "build", 1, [(word + str(i), ("coder", "reviewer-of-the-long-winded-kind")[i % 2]) for i in range(5)], 500)
    for i in range(3):
        long.session(f"build:r1-{word}{i}", 1, ("coder", "reviewer-of-the-long-winded-kind")[i % 2], 100)
    del CREW["reviewer-of-the-long-winded-kind"]

    old = Flow(IDS["old"], "an-older-flow", "Started before plans were recorded", solo, ago=300, plan=False)
    old.journal("intent", "plan", 1, 290)
    old.done("plan", 1, 200, 90)
    old.journal("intent", "fix", 1, 190)

    crew = Flow(IDS["crewdone"], "csv-export", "Add CSV export to the reports page", SHIP[2:3], ago=1600)
    _begin_crew(crew, "build", 1500)
    lead = crew.session("build:lead-1", 1, "lead", 1500, reported=0.9)
    crew.progress("build", 1, {"event": "copy", "label": "lead-1"}, 1500)
    _round(crew, "build", 1, [(n, r) for n, r, _s in TWELVE[:6]], 1400)
    for i, (name, role, sec) in enumerate(TWELVE[:6]):
        _task(crew, "build", 1, name, role, 1300 - sec, sec, "failed" if i == 2 else "done", "changed files outside its paths" if i == 2 else None)
    crew.progress("build", 1, {"event": "round", "round": 1, "status": "settled"}, 1000)
    _round(crew, "build", 2, [("quote-again", "coder"), ("guide", "writer")], 900)
    _task(crew, "build", 2, "quote-again", "coder", 700, 150)
    _task(crew, "build", 2, "guide", "writer", 650, 180)
    crew.progress("build", 1, {"event": "round", "round": 2, "status": "settled"}, 640)
    crew.progress("build", 1, {"event": "lead", "status": "settled", "turn": 3, "decision": "summary", "session_ids": [lead]}, 500)
    crew.done("build", 1, 500, 1000, kind="orchestrate", orchestrate={"lead": "lead", "agents": {}}, role_plan=crew.plan_of("lead"))
    crew.finish()

    # Seven steps whose roles and models are shared crosswise: the hardest lines to keep apart.
    order = ["planner", "coder", "designer", "reviewer", "coder", "writer", "tester", "reviewer", "writer"]
    many = Flow(IDS["manyroles"], "release-week", "Prepare the release", [(f"step-{i + 1}", "role", [r]) for i, r in enumerate(order)], ago=5000)
    for i, role in enumerate(order[:6]):
        many.ran(f"step-{i + 1}", role, 4000 - i * 500, 240 + i * 13, tokens=50_000 if role == "coder" else None)
    many.journal("intent", "step-7", 1, 200)
    many.session("step-7", 1, "tester", 200, tokens=64_000, metered=0.04)
    (root / "manifest.json").write_text(json.dumps(IDS))


def ask(store) -> None:
    """Park an approval in the waiting flow's working step. Its owner is this process: the
    request counts only while this lives."""
    from types import SimpleNamespace

    from garuda.acp.approval_channel import FileApprovalChannel
    from garuda.flows import engine, launches

    child = launches.read(engine.flow_dir(store, IDS["waiting"]), "fix", 1)["session_id"]
    FileApprovalChannel(store.session_dir(child) / "approvals", child).publish(
        SimpleNamespace(approval_id="apr-1", action="git push origin docs", family="exec", runtime_id="codex"),
        ceiling="smart", expires_at=time.time() + 3600)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--seed"]:
        seed(Path(sys.argv[2]))
        sys.exit(0)
