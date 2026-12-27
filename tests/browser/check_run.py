"""Drive the run page (#1273) in Chrome: the result first, then what it did.

    check_run.py --seed SESSIONS_DIR     write the runs it reads
    check_run.py                         drive the dashboard over them

What only a real browser can get wrong: the result, the outcome, the verification and the next
action stand in the first screen on a laptop and a phone; the tabs work from the keyboard and
live in the address; an opened group and the focus outlive an update; long output is folded and
what an agent wrote stays text; every address the old Runs and Sessions pages had opens the
matching place. Fails on any console error.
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

DONE, FAILED, SILENT, LIVE, ASKING, STEP = (f"d000000{i}-0000-4000-8000-000000000000" for i in range(1, 7))
HOSTILE = '<img src=x onerror="window.__pwned=1">'
BEGAN = datetime.now(timezone.utc) - timedelta(minutes=30)


def seed(sessions: Path) -> None:
    from garuda.core.sessions import SessionStore
    from garuda.runtime import session_state
    from garuda.types import AgentResult

    store = SessionStore(sessions)

    def native(sid, name, turns, *, end=None, final="", verified=None, live=False):
        """``turns``: a list of turns, each a list of (tool, arguments, output, failed)."""
        store.begin(sid, task=f"The task of {name}", model="m/x", agent="build", workspace="/work/app", name=name)
        at, rows = [0], []

        def event(kind, **payload):
            at[0] += 7
            rows.append({"type": kind, "timestamp": (BEGAN + timedelta(seconds=at[0])).isoformat(),
                         "session_id": sid, "payload": payload})

        event("session_start", task=f"The task of {name}", model="m/x", agent="build", mode="eval",
              permission_mode="auto", config={})
        for number, calls in enumerate(turns, 1):
            ids = [f"{number}-{i}" for i in range(len(calls))]
            event("model_response", turn=number, content=f"Turn {number}.", duration_ms=900.0, usage={},
                  tool_calls=[{"id": i, "name": c[0], "arguments": c[1]} for i, c in zip(ids, calls, strict=True)])
            for i, (tool, arguments, output, failed) in zip(ids, calls, strict=True):
                event("tool_call", turn=number, id=i, name=tool, arguments=arguments)
                event("tool_result", turn=number, tool_call_id=i, content=output, is_error=failed, duration_ms=1200.0)
            event("turn_metrics", turn=number, model_ms=900.0, tool_ms_total=1200.0)
        if end:
            event("session_end", success=end == "task_complete", turns=len(turns), reason=end)
        store.events_path(sid).write_text("".join(json.dumps(r) + "\n" for r in rows))
        if live:
            store.update_meta(sid, {"state": session_state.started()})
            return
        store.finish(sid, AgentResult(success=end == "task_complete", final_message=final, messages=[],
                                      turns=len(turns), metadata={}))
        if verified:
            store.update_meta(sid, {"state": session_state.finished(success=True, verification=verified)})

    read = lambda n: ("read_file", {"path": f"src/part_{n}.py"}, "x = 1\n", False)  # noqa: E731
    native(DONE, "add-export", [
        [read(1), read(2)], [read(3), ("grep", {"pattern": "export"}, "src/part_1.py:4", False)],
        [("bash", {"command": f"echo '{HOSTILE}'"}, "\n".join(f"frame {i} {HOSTILE}" for i in range(400)) + "\n2 failed, 31 passed", True)],
        [("write_file", {"path": "src/export.py", "content": "def export():\n    return []\n"}, "Wrote", False),
         ("edit", {"path": "src/part_1.py", "old_string": "x = 1", "new_string": "x = 2"}, "Applied", False)],
        [("bash", {"command": "pytest -q"}, "33 passed", False)],
    ], end="task_complete", final=f"The export works. {HOSTILE}", verified={"status": "passed", "authority": "user-request"})
    native(FAILED, "too-long", [[read(1)], [("bash", {"command": "make"}, "make: *** [all] Error 2", True)]],
           end="max_turns", final="I got halfway.")
    native(SILENT, "no-word", [[read(1)]], end="error")
    native(LIVE, "still-going", [[("bash", {"command": f"step {n}"}, "ok", False)] for n in range(1, 4)], live=True)


def ask(sessions: Path) -> None:
    """A flow at work whose step waits for an answer. This process publishes the request, so
    it owns it and stays alive for as long as the check reads the page."""
    from garuda.acp.approval_channel import FileApprovalChannel
    from garuda.acp.broker import ApprovalRequest
    from garuda.core.sessions import SessionStore
    from garuda.flows import engine, launches
    from garuda.runtime import session_state

    store, now = SessionStore(sessions), session_state.started()
    for sid, name, model, more in (
            (ASKING, "check-the-docs", "flow", {"kind": "flow", "flow": {"name": "docs", "steps": ["read", "check"]},
                                                "flow_state": "running", "state": now, "created_at": BEGAN.isoformat()}),
            (STEP, "check-step", "gpt-5", {"state": {**now, "work": "waiting"}, "flow_step": {
                "flow_session": ASKING, "step": "check", "attempt": 1}})):
        store.begin(sid, task="Find old commands", model=model, agent="build", workspace="/work/app", name=name)
        store.update_meta(sid, more)
    directory = engine.flow_dir(store, ASKING)
    directory.mkdir(parents=True, exist_ok=True)
    engine._append(directory / engine.JOURNAL, {"event": "intent", "index": 1, "step": "check", "attempt": 1, "at": BEGAN.isoformat()})
    launches.write(directory, "check", 1, {"session_id": STEP, "started_at": BEGAN.isoformat()})
    FileApprovalChannel(store.session_dir(STEP) / "approvals", STEP).publish(
        ApprovalRequest("a1", f"bash(npm publish {HOSTILE})", "terminal", "codex", STEP),
        ceiling="smart", expires_at=time.time() + 1500)


def add_turn(sessions: Path, number: int) -> None:
    from garuda.core.sessions import SessionStore

    path, now = SessionStore(sessions).events_path(LIVE), datetime.now(timezone.utc).isoformat()
    rows = [("model_response", {"turn": number, "content": "More.", "usage": {}, "duration_ms": 9.0, "tool_calls": [
                {"id": f"{number}-0", "name": "bash", "arguments": {"command": f"step {number}"}}]}),
            ("tool_call", {"turn": number, "id": f"{number}-0", "name": "bash", "arguments": {"command": f"step {number}"}}),
            ("tool_result", {"turn": number, "tool_call_id": f"{number}-0", "content": "ok", "is_error": False, "duration_ms": 5.0}),
            ("turn_metrics", {"turn": number, "model_ms": 9.0, "tool_ms_total": 5.0})]
    with path.open("a") as handle:
        handle.writelines(json.dumps({"type": k, "timestamp": now, "session_id": LIVE, "payload": p}) + "\n" for k, p in rows)


def main() -> int:
    from browser_support import count_is, launch, settle, throttle
    from playwright.sync_api import sync_playwright

    problems: list[str] = []

    def check(label, cond, detail=""):
        print(f"{label}: {'ok' if cond else 'FAIL'} {'' if cond else detail}")
        if not cond:
            problems.append(label)

    with sync_playwright() as p:
        browser = launch(p)
        page = throttle(browser.new_page(viewport={"width": 1440, "height": 900}))
        page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
                if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.goto(f"{BASE}#t={TOKEN}", wait_until="load")

        def visit(route, ready=".run-ev"):
            page.goto(f"{BASE}#/setup", wait_until="load")
            page.goto(BASE + route, wait_until="load")
            page.wait_for_selector(ready)

        def in_view(selector):
            return page.evaluate("""s => { const n = document.querySelector(s), b = n && n.getBoundingClientRect();
                return !!b && b.height > 0 && b.top >= 0 && b.bottom <= innerHeight && scrollY === 0; }""", selector)

        # --- the first screen: result, outcome, verification and what to do next -----------------
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            for name, sid, action in (("done", DONE, '#run-actions [data-tab="files"]'), ("failed", FAILED, "#session-cause .run-command")):
                visit(f"#/sessions/{sid}")
                missing = [s for s in ("#run-headline", action, '[data-fact="outcome"]', '[data-fact="verification"]')
                           if not in_view(s)]
                check(f"{name} at {width}: result, facts and next action need no scrolling", not missing, str(missing))
                check(f"{name} at {width}: no sideways scroll", page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"))
                for scheme in ("light", "dark"):
                    page.emulate_media(color_scheme=scheme)
                    page.screenshot(path=str(SHOTS / f"run-{name}-{width}-{scheme}.png"))
                page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1440, "height": 900})

        visit(f"#/sessions/{DONE}")
        check("outcome and verification are two facts", page.locator('[data-fact="outcome"]').inner_text().split("\n")[1] == "Completed"
              and page.locator('[data-fact="verification"]').inner_text().split("\n")[1:] == ["Passed", "checked by user-request"],
              page.locator("#session-facts").inner_text())

        # --- the timeline --------------------------------------------------------------------------
        rows = page.locator("#run-summary .run-ev")
        texts = rows.all_inner_texts()
        check("repeated calls are one row, a failure has its own", rows.count() == 4
              and "Read 3 files, searched once" in texts[0] and rows.nth(1).get_attribute("data-state") == "failed"
              and "2 failed, 31 passed" in texts[1] and "Edited 2 files" in texts[2], str(texts))
        check("its long output is not in the page until it is opened", page.locator("#run-summary pre").count() == 0)
        rows.nth(1).locator("summary").focus()
        page.keyboard.press("Enter")
        check("the keyboard opens it, clipped, with a way to the rest", settle(page, """() => {
            const pre = document.querySelector('#run-summary .run-ev[data-state="failed"] pre');
            return !!pre && pre.textContent.length < 20000; }"""))
        check("what a tool or an agent wrote is text", page.evaluate(
            "() => !window.__pwned && !document.querySelector('#view img')") and HOSTILE in page.locator("#session-final").inner_text())
        page.click("#run-failures")
        check("failures alone can be shown", count_is(page, "#run-summary .run-ev", 1)
              and page.locator("#run-failures").get_attribute("aria-pressed") == "true")
        page.click("#run-failures")
        rows.nth(1).locator(".run-at a").click()
        check("a row's time opens that turn", settle(page, """() => {
            const t = document.querySelector('.turn[data-turn="2"]'), b = t && t.getBoundingClientRect();
            return !!b && t.classList.contains('open') && b.top >= 0 && b.top < innerHeight; }""") and "turn=3" in page.evaluate("location.hash"), page.evaluate("location.hash"))

        # --- tabs: keyboard, address, Back, reload -------------------------------------------------
        visit(f"#/sessions/{DONE}")
        page.focus("#run-tab-timeline")
        page.keyboard.press("ArrowRight")
        check("the arrows move between tabs, focus and address with them", page.evaluate(
            "document.activeElement.id") == "run-tab-files" and page.locator("#run-files").is_visible()
            and "tab=files" in page.evaluate("location.hash"))
        check("Files has each file with its edits", settle(page, "() => document.querySelectorAll('#session-files li details').length === 2")
              and "src/export.py" in page.locator("#session-files").inner_text())
        page.reload(wait_until="load")
        check("a reload opens the same tab", settle(page, "() => { const n = document.getElementById('run-files'); return !!n && !n.hidden; }"))
        page.click("#run-tab-details")
        check("Details holds ownership, evidence and raw events", page.locator("#session-ownership").is_visible()
              and page.locator("#failure-evidence").is_visible() and page.locator("#raw-card").is_visible())
        selected = page.eval_on_selector_all("#run-tabs [role=tab]", "t => t.map(n => [n.getAttribute('aria-selected'), n.tabIndex])")
        check("one tab is selected and in the tab order", sorted(selected) == [["false", -1], ["false", -1], ["true", 0]], str(selected))

        # --- failures ---------------------------------------------------------------------------------
        visit(f"#/sessions/{FAILED}")
        cause = page.locator("#session-cause").inner_text()
        check("a known code: the fix first, then the reason", 0 <= cause.index("Continue it with more turns") < cause.index("used every turn"), cause)
        check("the agent's last words are labelled as its own", "The agent's last message" in page.locator("#session-result").inner_text())
        visit(f"#/sessions/{SILENT}")
        cause = page.locator("#session-cause").inner_text()
        check("nothing recorded: it says so and points at the evidence", "no reason was recorded" in cause
              and "no fix to suggest" in cause, cause)
        page.click('#session-cause [data-tab="details"]')
        check("which opens in Details", page.locator("#failure-evidence").is_visible())

        # --- a run at work: an update keeps the group, the focus and the scroll -----------------------------
        visit(f"#/sessions/{LIVE}")
        group = page.locator("#run-summary .run-ev details").first
        group.locator("summary").focus()
        page.keyboard.press("Enter")
        settle(page, "() => !!document.querySelector('#run-summary .run-calls')")
        page.evaluate("""() => { document.body.style.minHeight = '3000px'; scrollTo(0, 150);
            window.__summary = document.activeElement; window.__at = scrollY; }""")
        sessions = Path(os.environ["GARUDA_CHECK_SESSIONS"])
        add_turn(sessions, 4)
        check("its new work joins the opened group", settle(page, """() => {
            const g = document.querySelector('#run-summary .run-calls'); return !!g && g.children.length === 4; }""", timeout=20_000),
              page.locator("#run-summary").inner_text())
        kept = page.evaluate("[document.activeElement === window.__summary, window.__summary.isConnected, "
                             "window.__summary.parentElement.open, scrollY === window.__at]")
        check("focus, node, open group and scroll stay", kept == [True] * 4, str(kept))
        check("it says only that it is still working", "Still working" in page.locator("#session-facts").inner_text()
              and page.locator('[data-fact="verification"]').count() == 0)

        # --- a flow whose step asks: the question is the first thing on the flow's page --------------------------
        ask(sessions)
        rw = os.environ["GARUDA_CHECK_RW_BASE"]
        for base, answer in ((BASE, "#session-approvals .need-actions"), (rw, '#session-approvals [data-act="allow"]')):
            page.goto(f"{base}#t={TOKEN}", wait_until="load")
            page.reload(wait_until="load")  # a page of its own: the check above made this one taller
            for width, height in ((1440, 900), (390, 844)):
                page.set_viewport_size({"width": width, "height": height})
                page.goto(f"{base}#/setup", wait_until="load")
                page.goto(f"{base}#/sessions/{ASKING}", wait_until="load")
                page.wait_for_selector("#session-approvals .need")
                kind = f"{'read-only' if base == BASE else 'write'} at {width}"
                said = page.locator("#run-headline").inner_text()
                check(f"{kind}: headline and state say it needs an answer", "waiting for you" in said and "check needs an answer" in said
                      and page.locator("#session-label").inner_text() == "Needs you", said)
                check(f"{kind}: the request and its answer are in the first screen", in_view(answer)
                      and in_view("#session-approvals pre") and "npm publish" in page.locator("#session-approvals pre").inner_text())
                check(f"{kind}: it links to the step and is text", page.locator(
                    f'#session-approvals a[href="#/sessions/{STEP}"]').count() == 1 and page.evaluate("!window.__pwned"))
                check(f"{kind}: no sideways scroll", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                if base == BASE:
                    check(f"{kind}: no button it would refuse", page.locator("#session-approvals button").count() == 0)
                for scheme in ("light", "dark"):
                    page.emulate_media(color_scheme=scheme)
                    page.wait_for_timeout(400)  # the colours fade over
                    page.screenshot(path=str(SHOTS / f"run-asking-{'ro' if base == BASE else 'rw'}-{width}-{scheme}.png"))
                page.emulate_media(color_scheme="light")
        page.evaluate("window.__card = document.querySelector('#session-approvals .need')")
        page.wait_for_timeout(6000)
        check("the card is the same node after updates", page.evaluate("window.__card.isConnected"))
        page.click('#session-approvals [data-act="deny"]')
        check("Deny is recorded, and the focus stays on the card", settle(page, """() => {
            const n = document.querySelector('#session-approvals .need');
            return !!n && (n.dataset.state === 'recorded' && document.activeElement === n); }"""))
        answers = list((sessions / STEP / "approvals").rglob("*"))
        check("the step's own request got the answer", any(f.name == "a1.answer.json" and json.loads(f.read_text()).get("allow") is False for f in answers), str(answers))
        page.goto(f"{BASE}#t={TOKEN}", wait_until="load")
        page.set_viewport_size({"width": 1440, "height": 900})

        # --- the old addresses -----------------------------------------------------------------------------------
        for route, ready in ((f"#/runs/{DONE}", ".turn"), (f"#/runs/{DONE}?turn=2", ".turn.open"),
                             (f"#/sessions/{DONE}", "#run-summary .run-ev"), (f"#/sessions/{DONE[:8]}", "#run-headline"),
                             ("#/runs", "tr.run-row"), ("#/sessions", "li.act-row")):
            visit(route, ready)
            check(f"{route.replace(DONE, 'ID').replace(DONE[:8], 'SHORT')} opens its place", page.locator(ready).first.is_visible())
        browser.close()

    for problem in problems:
        print("PROBLEM:", problem)
    print("run page ok" if not problems else "")
    return 1 if problems else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--seed"]:
        seed(Path(sys.argv[2]))
        sys.exit(0)
    sys.exit(main())
