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

    def end(self, sid, ago, *, success=True):
        from garuda.runtime import session_state

        self.store.update_meta(sid, {"state": session_state.finished(success=success), "updated_at": _at(ago)})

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
    for member, ago in zip(members, (930, 900), strict=True):
        flow.end(member["session_id"], ago)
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


GEOMETRY = """() => {
  const svg = document.querySelector('svg.wing'), out = {over: [], spill: [], outside: []};
  const nodes = [...svg.querySelectorAll('.wing-node')].map(n => {
    const b = n.querySelector('.w-box').getBBox();
    n.querySelectorAll('text').forEach(t => {
      const r = t.getBBox();
      if (r.x + r.width > b.x + b.width + 0.5 || r.x < b.x) out.spill.push(n.dataset.id + ': ' + t.textContent);
    });
    const v = svg.viewBox.baseVal;
    if (b.x < 0 || b.y < 0 || b.x + b.width > v.width || b.y + b.height > v.height) out.outside.push(n.dataset.id);
    return {id: n.dataset.id, x: b.x, y: b.y, r: b.x + b.width, b: b.y + b.height};
  });
  nodes.forEach((a, i) => nodes.slice(i + 1).forEach(c => {
    if (a.x < c.r && c.x < a.r && a.y < c.b && c.y < a.b) out.over.push(a.id + ' / ' + c.id);
  }));
  out.count = nodes.length;
  return out;
}"""
#: What must survive an update: marked once, looked for after it.
MARK = """() => { document.querySelector('svg.wing').__mark = 1;
  document.querySelectorAll('.wing-node').forEach(n => { n.__mark = 1; }); }"""


def main() -> int:
    from browser_support import count_is, text_contains, throttle
    from browser_support import launch as launch_browser
    from playwright.sync_api import sync_playwright

    from garuda.core.sessions import SessionStore

    problems: list[str] = []
    asked: list[str] = []

    def check(label, cond, detail=""):
        print(f"{label}: {'ok' if cond else 'FAIL'} {detail if not cond else ''}")
        if not cond:
            problems.append(label)

    def node(ident):
        return f'.wing-node[data-id="{ident}"]'

    ask(SessionStore())
    with sync_playwright() as p:
        browser = launch_browser(p)
        page = throttle(browser.new_page(viewport={"width": 1440, "height": 900}))
        page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
                if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.on("request", lambda r: asked.append(r.url))
        page.goto(f"{BASE}#t={TOKEN}", wait_until="load")

        def visit(name, width=1440):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"{BASE}#/sessions/{IDS[name]}?tab=picture", wait_until="load")
            check(f"{name}: the picture is there at {width}", count_is(page, "svg.wing" if width >= 860 else ".flow-list", 1))

        def words(selector):
            told = page.locator(selector).first.evaluate(
                "n => n.innerText ?? ([...n.querySelectorAll('text')].map(t => t.textContent).join(' ') || n.textContent)")
            return " ".join(told.split())

        # --- every flow, every width, both themes ----------------------------------------
        for name in IDS:
            for width in (1440, 1100, 870, 390):
                visit(name, width)
                for scheme in ("light", "dark"):
                    page.emulate_media(color_scheme=scheme)
                    check(f"{name}: no sideways scroll at {width} ({scheme})",
                          page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    if width in (1440, 390):
                        page.locator("#flow-page").screenshot(path=str(SHOTS / f"flow-{name}-{width}-{scheme}.png"))
                page.emulate_media(color_scheme="light")
                if width < 860:
                    continue
                shape = page.evaluate(GEOMETRY)
                check(f"{name}: nodes apart, text inside, all in view at {width}",
                      not shape["over"] and not shape["spill"] and not shape["outside"], str(shape)[:600])
        check("no text from an agent became an element", page.evaluate("window.pwned === undefined")
              and page.locator("#flow-page img, #flow-page b b").count() == 0)

        # --- each state says itself, in words ------------------------------------------------
        for name, title in (("linear", "Done"), ("paused", "Paused"), ("failed", "Failed"), ("crashed", "Crashed"),
                            ("stopped", "Stopped"), ("waiting", "1 agent needs you"), ("retry", "1 agent working")):
            visit(name)
            check(f"{name}: the details panel says {title}", text_contains(page, "#flow-aside h2", title), words("#flow-aside"))
        visit("failed")
        check("a failed flow says why", "The harness exited before it answered." in words("#flow-aside"))
        visit("crashed")
        check("a crashed flow says what is known", "process stopped before this step recorded an outcome" in words("#flow-aside"))
        visit("retry")
        page.locator(node("step|fix")).click()
        check("the tries are listed", page.locator(".flow-tries li").count() == 3
              and "Two tests still fail." in words(".flow-tries"))
        check("what earlier tries used counts for the harness", "210k tokens" in words(node("harness|codex/gpt-codex")))
        visit("old")
        check("an unrecorded role, harness and usage are unknown, never zero",
              "unknown" in words(node("role|")) and "model unknown" in words(node("harness|"))
              and page.locator("#flow-figures dd[data-unknown]").all_inner_texts() == ["unknown", "unknown"])

        # --- metered and reported cost stay two figures ---------------------------------------
        for width in (1440, 390):
            visit("ship", width)
            figures = words("#flow-figures")
            check(f"two costs, each with its own words at {width}", "metered cost" in figures and "reported cost" in figures
                  and "$0.19" in figures and "$3.39" in figures, figures)
            whole = page.locator("#flow-page").evaluate("n => n.textContent + [...n.querySelectorAll('[aria-label]')].map(e => e.getAttribute('aria-label')).join(' ')")
            check(f"their sum is nowhere on the picture at {width}", "3.58" not in whole)
        visit("linear")
        figures = words("#flow-figures")
        check("one kind of cost is one figure", "reported cost" in figures and "metered" not in figures
              and "at least" in figures, figures)
        visit("manyroles")
        check("a whole figure still says that other work has no cost", "some work has no cost" in words("#flow-figures"))

        # --- forty tasks: the finished ones are one node that lists them ----------------------
        visit("forty")
        check("few enough nodes to read", page.evaluate(GEOMETRY)["count"] < 30)
        page.locator(node("fold|build|completed")).click()
        check("the fold lists its tasks", page.locator("#flow-aside .flow-now li").count() == 32)
        page.locator('#flow-aside [data-pick="task|build:r1-report-3"]').click()
        check("one of them can be picked", text_contains(page, "#flow-aside h2", "report-3"))
        check("a failed task is not folded away", page.locator(node("task|build:r2-report-16")).count() == 1)

        # --- the keyboard and a screen reader -------------------------------------------------
        visit("ship")
        total = page.locator(".wing-node").count()
        page.locator(".wing-node").first.focus()
        seen = set()
        for _ in range(total):
            seen.add(page.evaluate("document.activeElement.dataset.id || null"))
            page.keyboard.press("Tab")
        check("Tab reaches every node", None not in seen and len(seen) == total, f"{len(seen)} of {total}")
        names = page.locator(".wing-node").evaluate_all("ns => ns.map(n => [n.getAttribute('role'), n.getAttribute('aria-label')])")
        check("every node is a button with its own full name",
              all(r == "button" and label and "undefined" not in label and "null" not in label for r, label in names)
              and len({label for _r, label in names}) == total, str(names)[:500])
        label = page.locator(node("task|build:r1-large-file-test")).get_attribute("aria-label")
        check("a task's name says state, role, harness and model", label.startswith("Task large-file-test, Working, started ")
              and label.endswith("tester on Garuda native, qwen3-coder"), label)
        page.locator(node("step|plan")).focus()
        page.keyboard.press("ArrowDown")
        check("Down goes to the next step", page.evaluate("document.activeElement.dataset.id") == "step|explore:coder")
        page.locator(node("step|build")).focus()
        page.keyboard.press("ArrowRight")
        check("Right goes into the tasks", page.evaluate("document.activeElement.dataset.id").split("|")[0] in ("task", "lead"))
        page.locator(node("role|coder")).focus()
        page.keyboard.press("Enter")
        check("Enter picks a node", text_contains(page, "#flow-aside h2", "coder")
              and page.locator(node("role|coder")).get_attribute("aria-pressed") == "true")
        check("the rest steps back", page.locator(".wing-node:not([data-on])").count() > 5
              and page.locator(node("harness|codex/gpt-codex")).get_attribute("data-on") is not None)
        page.keyboard.press("Escape")
        check("Escape lets go and keeps the focus", page.locator("svg.wing[data-following]").count() == 0
              and page.evaluate("document.activeElement.dataset.id") == "role|coder")

        # --- live: the same picture, changed in place --------------------------------------------
        page.evaluate("FLOW_POLL_MS = 300")
        page.goto(f"{BASE}#/sessions", wait_until="load")
        visit("ship")
        task = "task|build:r1-progress-bar"
        page.locator(node(task)).click()
        page.locator(node(task)).focus()
        page.evaluate("scrollTo(0, 120)")
        page.evaluate(MARK)
        at = page.evaluate("scrollY")
        first = words(f"{node('task|build:r1-large-file-test')} [data-tick]")
        page.wait_for_function(f"t => document.querySelector('{node('task|build:r1-large-file-test')} [data-tick]').textContent !== t", arg=first)
        check("a running node's clock ticks", True)
        flow = Flow.__new__(Flow)  # the running flow's own records, continued
        from garuda.flows import engine, launches
        flow.store, flow.engine, flow.sid, flow.count = SessionStore(), engine, IDS["ship"], 0x900
        flow.index = {step[0]: i for i, step in enumerate(SHIP)}
        flow.dir = engine.flow_dir(flow.store, flow.sid)
        own = launches.read(flow.dir, "build:r1-progress-bar", 1)["session_id"]
        _task(flow, "build", 1, "progress-bar", "designer", 0, 90, session=own)
        check("a task that ends turns done in place", count_is(page, f'{node(task)}[data-state="completed"]', 1))
        check("its focus, the pick and the scroll position stay", page.evaluate("document.activeElement.dataset.id") == task
              and text_contains(page, "#flow-aside h2", "progress-bar") and page.evaluate("scrollY") == at)
        flow.session("build:r1-error-messages", 1, "writer", 0)
        check("a queued task starts", count_is(page, f'{node("task|build:r1-error-messages")}[data-state="running"]', 1))
        for name, role in (("large-file-test", "tester"), ("cancel-export", "coder"), ("error-messages", "writer"), ("audit-log-entry", "coder")):
            known = launches.read(flow.dir, f"build:r1-{name}", 1)
            _task(flow, "build", 1, name, role, 0, 50, session=(known or {}).get("session_id"))
        flow.progress("build", 1, {"event": "round", "round": 1, "status": "settled"})
        _round(flow, "build", 2, [("last-polish", "coder")], 0)
        check("a new round's task is added", count_is(page, node("task|build:r2-last-polish"), 1))
        check("no node or drawing was replaced", page.evaluate(
            "() => document.querySelector('svg.wing').__mark === 1 && [...document.querySelectorAll('.wing-node')].filter(n => !n.__mark).map(n => n.dataset.id).join() === 'task|build:r2-last-polish'"))
        _task(flow, "build", 2, "last-polish", "coder", 0, 5)
        flow.done("build", 1, 0, 700, kind="orchestrate", orchestrate={"lead": "lead", "agents": {}}, role_plan=flow.plan_of("lead"))
        check("the step ends", count_is(page, f'{node("step|build")}[data-state="completed"]', 1))
        check("the end of a step is said to a screen reader", "build is working" not in words("#flow-said"), words("#flow-said"))
        flow.finish()
        check("the flow ends in place", page.wait_for_selector('.wing[aria-label*="Done"]', timeout=20000) is not None
              and page.evaluate("document.querySelector('svg.wing').__mark === 1"))
        check("the picture says what did not run", "not run" in words(node("step|release-note")))
        check("a role with work that never ran says so", "1 not run" in words(node("role|writer")), words(node("role|writer")))
        check("nothing ticks when it is over", page.locator("[data-tick]").count() == 0)
        page.wait_for_timeout(700)
        asked.clear()
        page.wait_for_timeout(1500)
        check("nothing is polled when it is over", not [u for u in asked if "/picture" in u])

        # --- the list on a phone --------------------------------------------------------------------
        visit("crewdone", 390)
        page.evaluate("FLOW_POLL_MS = 300")
        listed = words(".flow-list")
        check("the list has the picture's facts", all(w in listed for w in ("build", "7 of 8 tasks done", "quote-and-escape", "coder on Codex, gpt-codex", "changed files outside its paths")), listed[:400])
        page.locator(".flow-folded summary").first.click()
        check("finished tasks unfold", "guide" in words(".flow-folded[open]"))
        check("harness and model are listed", "Claude Code, sonnet" in words(".flow-harnesses"))
        page.set_viewport_size({"width": 1440, "height": 900})
        check("a wider window gets the drawing", count_is(page, "svg.wing", 1) and page.locator(".flow-list").count() == 0)

        # --- less motion ----------------------------------------------------------------------------
        page.emulate_media(reduced_motion="reduce")
        visit("forty")
        moving = page.evaluate("() => document.querySelector('svg.wing').getAnimations({subtree: true}).filter(a => a.playState === 'running').length")
        check("reduced motion: nothing moves", moving == 0, str(moving))
        page.emulate_media(reduced_motion="no-preference")
        browser.close()

    check("no request left the dashboard", all(u.startswith((BASE, "data:", "blob:")) for u in asked), str(asked[:3]))
    print(f"\n{'FAILED: ' + '; '.join(problems) if problems else 'all flow picture checks passed'}")
    return 1 if problems else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--seed"]:
        seed(Path(sys.argv[2]))
        sys.exit(0)
    sys.exit(main())
