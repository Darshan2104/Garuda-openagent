"""An orchestrate step's task table on the session page (#1243), live in the browser.

Run by ``run_checks.py``, which seeds the store with :func:`seed` and starts a read-only
dashboard over it. Every flow runs through the real engine with a scripted launcher (no
harness, no model), so the records are the engine's own. The live one runs in a process of
its own, as a terminal's ``garuda flow run`` does: each of its sessions waits for this check
to let it answer, and the dashboard only ever reads the store. What only a browser shows:

* the table grows round by round while the flow runs, without a reload;
* a live update keeps an opened note open, its scroll position, the focus and the selection,
  and never reopens what the user closed;
* agents' texts and file names are text: no element, link or request comes from them;
* the paused, resumed, failed and Garuda-summarised steps, and a step without tasks;
* a flow without an orchestrate step has no such card;
* 1440 and 390 px in both themes, without a horizontal scroll, and the keyboard.

    python tests/browser/check_orchestrate.py --seed DIR   # what the runner does first
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8897/")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
STEP = "solve"
#: What an agent could write to get out of its text.
HOSTILE = ('<img src=x onerror="window.pwned=1"><script>window.pwned=1</script> '
           "[a link](https://evil.example/x) <a href='javascript:window.pwned=1'>click</a>")
#: How long a session of the live flow waits to be let go before its process gives up.
GATE_SEC = 600
LONG_NOTES = "status: done\n" + "\n".join(f"line {i}: checked the export path" for i in range(1, 90))

ROLES = {"boss": {"harness": "claude", "model_id": "claude-opus-5-5", "permissions": "smart"},
         "coder": {"harness": "codex", "model_id": "gpt-5.5-codex", "permissions": "auto"},
         "tester": {"harness": "claude", "model_id": "claude-sonnet-5", "permissions": "auto"}}
AGENTS = {"coder": "Writes and changes code.",
          "tester": {"role": "tester", "prompt": "Writes docs and tests.", "web": True}}
PLAN = ("1. Add the CSV writer behind the existing export interface.\n2. Document it.\n"
        "3. Test the empty and the quoted case, then summarise.\n\n" + HOSTILE)


# --- the flows --------------------------------------------------------------------------------


def _block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def _tasks(*tasks, plan=None):
    rows = [dict(zip(("id", "agent", "paths", "inputs", "task"), task, strict=True)) for task in tasks]
    return (_block("plan", plan) + "\n" if plan else "") + _block("tasks", json.dumps(rows))


def _work(notes, *files):
    def work(launch):
        for name, text in files:
            path = Path(launch.workspace) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return _block("notes", notes)
    return work


WRITER = ("writer", "coder", ["src/export"], [],
          "Write src/export/csv.py: a CSV writer with the JSON writer's interface. Quote a field that "
          "holds a comma, a quote or a newline, and stream rows instead of building one string. " + HOSTILE)
GUIDE = ("guide", "tester", ["docs"], [], "Describe the CSV export in docs/export.md with one example.")
SURVEY = ("survey", "tester", [], [], "List every caller of the export interface with file:line. Change nothing.")
TESTS = ("tests", "tester", ["tests"], ["r1-writer"], "Test the empty export, quoting and a newline in a field.")
FIX = ("guide-again", "tester", ["docs"], ["r1-writer"], "Write docs/export.md only; leave README.md alone.")
CODE = [("src/export/csv.py", "ROWS = 1\n"), ("src/export/__init__.py", "from .csv import ROWS\n"),
        ("src/export/quote.py", "Q = '\"'\n"), ("src/export/<b>bold</b>.py", "x = 1\n")]
SUMMARY = "CSV export is in src/export/csv.py, with tests and a guide.\n\n" + HOSTILE

LIVE = {
    "lead-1": _tasks(WRITER, GUIDE, SURVEY, plan=PLAN),
    "r1-writer": _work(LONG_NOTES + "\n" + HOSTILE, *CODE),
    "r1-guide": _work("status: done\nalso fixed a typo in the README", ("README.md", "typo\n")),
    "r1-survey": _work("status: done\nsrc/cli.py:41 and src/api.py:12 call it"),
    "lead-2": _tasks(TESTS, FIX, plan="Round 1 left the guide out of scope; redo it, then test.\n" + HOSTILE),
    "r2-tests": _work("status: done\n6 tests, all pass", ("tests/test_csv.py", "def test_empty(): pass\n")),
    "r2-guide-again": _work("status: done", ("docs/export.md", "# CSV export\n")),
    "lead-3": _block("summary", SUMMARY)}


def _runner(repo, table, *, gates=None, flow_session=None, on_start=None, limits=None, **settings):
    from garuda.config import garuda_yaml as gy
    from garuda.core.sessions import SessionStore
    from garuda.flows.engine import FlowRunner, StepResult

    count = iter(range(1, 1000))

    async def launcher(launch):
        label = launch.step_id.partition(":")[2]
        if on_start is not None:
            on_start(launch)
        if gates is not None:
            deadline = time.monotonic() + GATE_SEC
            while not (gates / label).exists():
                if time.monotonic() > deadline:
                    raise SystemExit(f"nobody let {label} go")
                await asyncio.sleep(0.05)
        answer = table[label]
        if callable(answer):
            answer = answer(launch)
        if isinstance(answer, tuple):  # (error code or None, message)
            return StepResult(f"failed-{next(count)}", False, "", error=answer[1], error_code=answer[0])
        return StepResult(f"session-{label}-{next(count)}", True, answer)

    config = gy.resolve(gy.parse({"version": 1, "roles": ROLES, "flows": {"solve": {"steps": [
        {"id": STEP, "orchestrate": {"lead": "boss", "agents": AGENTS, **settings},
         **({"limits": limits} if limits else {})}]}}}), None)
    return FlowRunner(SessionStore(), repo, "solve", config.config["flows"]["solve"], config,
                      task="Add CSV export to the reports page", launcher=launcher,
                      **({"flow_session": flow_session} if flow_session else {}))


def _repo(path):
    path.mkdir(parents=True)
    (path / "README.md").write_text("reports\n")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("-c", "user.name=check", "-c", "user.email=check@example.invalid",
                  "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    return path


def seed(root: Path) -> None:
    """The settled flows, and ``manifest.json`` with every flow's session id."""
    from garuda.core.sessions import SessionStore
    from garuda.types import AgentResult

    ids = {}
    boom = (None, "the agent crashed")
    limited = ("harness.limit_reached", "usage limit reached")

    def run(name, table, *, resume=None, **settings):
        repo = root / "repos" / name
        runner = _runner(repo if resume else _repo(repo), table, flow_session=resume, **settings)
        result = asyncio.run(runner.run(resume=bool(resume)))
        ids[name] = result.flow_session
        return result

    one = _work("status: done", ("src/export/csv.py", "ROWS = 1\n"))
    assert run("garuda", {"lead-1": _tasks(WRITER, plan="Write it, then summarise."), "r1-writer": one,
                          "lead-2": "I think we are done.", "lead-2-retry": "Really done."}, max_rounds=1).completed
    assert run("stalled", {"lead-1": _tasks(WRITER, GUIDE), "r1-writer": boom, "r1-guide": boom,
                           "lead-2": _tasks(WRITER), "r2-writer": boom}).stopped
    assert run("notasks", {"lead-1": _block("summary", "Nothing to do: CSV export already exists.")}).completed
    paused = {"lead-1": _tasks(WRITER, GUIDE, SURVEY, plan=PLAN), "r1-writer": one, "r1-guide": limited,
              "r1-survey": _work("status: done\ntwo callers")}
    assert run("paused", paused).stopped.code == "flow.quota_wait"
    flow = run("resumed", paused).flow_session
    assert run("resumed", {"r1-guide": _work("status: done", ("docs/export.md", "# CSV\n")),
                           "lead-2": _block("summary", "Done after the limit reset.")}, resume=flow).completed

    store = SessionStore()  # a plain session and a flow without the step: no card
    store.begin("plain", task="plain", model="m/x", agent="build", workspace="/tmp/project")
    store.finish("plain", AgentResult(success=True, final_message="ok", messages=[], turns=1, metadata={}))
    ids["plain"] = "plain"
    (root / "manifest.json").write_text(json.dumps(ids))


def live(root: Path) -> None:
    """The live flow's own process: ``live.json`` names its session once it launches."""
    def started(launch):
        target = root / "live.json"
        if not target.exists():
            target.with_suffix(".tmp").write_text(json.dumps({"flow": launch.flow_session}))
            target.with_suffix(".tmp").rename(target)

    result = asyncio.run(_runner(_repo(root / "repos" / "live"), LIVE, gates=root / "gates",
                                 on_start=started, limits={"silence_min": 10, "tool_silence_min": 20}).run())
    assert result.completed, result.stopped


# --- the checks -------------------------------------------------------------------------------------


def main() -> int:
    from browser_support import count_is, settle, text_contains, throttle
    from browser_support import launch as launch_browser
    from playwright.sync_api import sync_playwright

    root = Path(os.environ["GARUDA_CHECK_ORCHESTRATE"])
    ids = json.loads((root / "manifest.json").read_text())
    problems: list[str] = []
    asked: list[str] = []

    def check(label, cond, detail=""):
        print(f"{label}: {'ok' if cond else 'FAIL'} {detail if not cond else ''}")
        if not cond:
            problems.append(label)

    gates = root / "gates"
    gates.mkdir()

    def let(*labels):
        for label in labels:
            (gates / label).touch()

    process = subprocess.Popen([sys.executable, __file__, "--live", str(root)])
    try:
        deadline = time.monotonic() + 90
        while not (root / "live.json").exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise SystemExit("the live flow did not start")
            time.sleep(0.1)
        flow = json.loads((root / "live.json").read_text())["flow"]

        with sync_playwright() as p:
            browser = launch_browser(p)
            page = throttle(browser.new_page(viewport={"width": 1440, "height": 1000}))
            page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
                    if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
            page.on("request", lambda r: asked.append(r.url))
            page.goto(f"{BASE}#t={TOKEN}", wait_until="load")

            def shot(name):
                """Both themes at both widths, without a horizontal scroll; back to 1440 light."""
                at = page.evaluate("scrollY")
                for width in (1440, 390):
                    page.set_viewport_size({"width": width, "height": 1000})
                    page.evaluate("scrollTo(0, 0)")
                    for scheme in ("light", "dark"):
                        page.emulate_media(color_scheme=scheme)
                        check(f"no horizontal scroll: {name} at {width} ({scheme})",
                              page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                        page.screenshot(path=str(SHOTS / f"orch-{name}-{width}-{scheme}.png"), full_page=True)
                page.emulate_media(color_scheme="light")
                page.set_viewport_size({"width": 1440, "height": 1000})
                page.evaluate("y => scrollTo(0, y)", at)

            def status(task):
                row = page.locator(f'tr.orch-task[data-task="{task}"]')
                return row.get_attribute("data-status") if row.count() else None

            def becomes(task, wanted):
                return count_is(page, f'tr.orch-task[data-task="{task}"][data-status="{wanted}"]', 1)

            now = ".orch-now"
            card = f'.orch[data-step="{STEP}"]'

            # --- before the first task ------------------------------------------------------
            page.evaluate("SESSION_ROW_MS = 300")
            page.goto(f"{BASE}#/sessions/{flow}?view=all", wait_until="load")
            check("the card is there before the first task", count_is(page, card, 1))
            check("the lead turn is named", text_contains(page, now, "Lead turn 1: boss is splitting the task."))
            check("no task yet is said", "No tasks yet." in page.locator(card).inner_text()
                  and page.locator(".orch-table").count() == 0)
            block = page.locator("#flow-live").inner_text()
            check("the step in flight shows no single-session facts", "Lead turn 1" in block
                  and "Context occupancy" not in block and "step session not created" not in block, block[:300])
            quiet = page.locator('#flow-live [data-live="quiet"]').inner_text()
            check("each session's silence limit is shown, in minutes",
                  "each lead and agent session may be silent for 10 min, 20 min during a tool call" in quiet
                  and "no silence limit" not in quiet and "quiet for" not in quiet, quiet)
            shot("before-tasks")

            # --- round 1 --------------------------------------------------------------------
            let("lead-1")
            check("the round appears without a reload", count_is(page, "tr.orch-task", 3))
            check("its tasks run", all(becomes(t, "running") for t in ("r1-writer", "r1-guide", "r1-survey")))
            check("who runs what is named", "codex/gpt-5.5-codex" in page.locator(
                'tr.orch-task[data-task="r1-writer"]').inner_text())
            check("the plan is shown, open", page.locator(".orch-plan[open] .chat-md").inner_text().startswith("Add the CSV"))
            let("r1-writer")
            check("a finished task shows its files", becomes("r1-writer", "done") and "and 1 more" in page.locator(
                'tr.orch-task[data-task="r1-writer"]').inner_text())
            check("the round's progress is counted", text_contains(page, now, "Round 1: 1 of 3 tasks settled."))
            notes = 'tr.orch-more[data-key$="/r1-writer+"] details.orch-notes'
            check("notes are collapsed until asked for", not page.evaluate(
                "s => document.querySelector(s).open", notes))

            # --- what the user opened stays ---------------------------------------------------
            page.focus(notes + " > summary")
            page.keyboard.press("Enter")
            check("the keyboard opens the notes", settle(page, "s => document.querySelector(s).open", notes))
            pre = notes + ' [data-key="notes-text"]'
            page.keyboard.press("Tab")
            check("the keyboard reaches the notes' text", page.evaluate(
                "s => document.activeElement === document.querySelector(s)", pre))
            page.click(".orch-plan > summary")  # the user closes the plan
            page.focus(pre)
            page.evaluate("""s => { const pre = document.querySelector(s); pre.scrollTop = 200; window.__pre = pre;
              const words = document.createTreeWalker(pre, NodeFilter.SHOW_TEXT).nextNode();
              const range = document.createRange(); range.setStart(words, 2); range.setEnd(words, 8);
              getSelection().removeAllRanges(); getSelection().addRange(range);
              window.__selected = String(getSelection()); }""", pre)
            shot("round-1")
            page.evaluate("s => { document.querySelector(s).scrollTop = 200; }", pre)
            let("r1-guide", "r1-survey")
            check("an out-of-scope change fails the task", becomes("r1-guide", "failed"))
            check("its reason is readable without a click", "README.md" in page.locator(
                'tr.orch-more[data-key$="/r1-guide+"] .orch-reason').inner_text())
            check("the lead's next turn is named", text_contains(page, now, "Lead turn 2: boss is reading round 1's results."))
            shot("lead-turn-2")
            page.evaluate("s => { document.querySelector(s).scrollTop = 200; }", pre)
            let("lead-2")
            check("the next round is added below", count_is(page, "tbody.orch-round", 2)
                  and page.locator("tbody.orch-round").last.get_attribute("data-round") == "2")
            check("the latest plan replaced the first", settle(page, """() => document.querySelector('.orch-plan .chat-md')
              .textContent.startsWith('Round 1 left')"""))
            kept = page.evaluate("""s => { const pre = document.querySelector(s); return {
              same: pre === window.__pre, open: pre.closest('details').open, scroll: pre.scrollTop,
              focus: document.activeElement === pre, selected: String(getSelection()) === window.__selected,
              plan: document.querySelector('.orch-plan').open }; }""", pre)
            check("live updates kept the note open, scrolled, focused and selected",
                  kept["same"] and kept["open"] and kept["scroll"] == 200 and kept["focus"] and kept["selected"], str(kept))
            check("and did not reopen the plan the user closed", kept["plan"] is False)
            shot("round-2")

            # --- the end ------------------------------------------------------------------------
            let("r2-tests", "r2-guide-again", "lead-3")
            check("the lead's summary is shown at the end", text_contains(
                page, '[data-key="summary"][data-by="lead"]', "CSV export is in src/export/csv.py"))
            check("the flow's process ended well", process.wait(timeout=90) == 0)
            # The first plan is a list; the latest is plain words, with nothing to switch.
            first = page.locator(".orch-plan-earlier").first
            first.locator("summary").click()
            toggle, shown = first.locator("[data-text-toggle]"), first.locator("pre.text-original")
            toggle.click()
            check("the original text is one click away", shown.is_visible()
                  and shown.inner_text().startswith("1. Add the CSV")
                  and not first.locator(".chat-md").is_visible())
            toggle.click()
            check("and the formatted text comes back", not shown.is_visible())
            check("a text without formatting offers no switch",
                  page.locator('[data-key="plan"] [data-text-toggle]').count() == 0)
            check("the Result card points to the lead's summary", text_contains(
                page, "#session-final", "The final answer is the lead's summary below."))
            check("the attempt is done and its work applied", count_is(page, '.orch-attempt[data-state="done"]', 1)
                  and "files applied to the workspace" in page.locator(".orch-attempt > summary").inner_text()
                  and page.locator(now).count() == 0, page.locator(".orch-attempt > summary").inner_text())
            check("the opened note outlived the whole run", page.evaluate(
                "s => document.querySelector(s) === window.__pre && window.__pre.closest('details').open", pre))
            page.evaluate("document.querySelectorAll('.orch details').forEach(d => { d.open = true; })")
            check("agents' texts are text", page.evaluate("""() => !window.pwned
              && !document.querySelector('.orch :is(img, script, b, iframe)')
              && [...document.querySelectorAll('.orch a')].every(a => a.getAttribute('href').startsWith('#/sessions/'))"""))
            check("the pipeline sums the attempt up in one line", "orchestrate step · lead boss · 2 rounds, 5 tasks"
                  in page.locator("#flow-detail .orch-attempt-line").inner_text()
                  and "reviewers:" not in page.locator("#flow-detail").inner_text())
            shot("done-open")

            # --- the settled flows --------------------------------------------------------------
            def visit(name):
                page.goto(f"{BASE}#/sessions/{ids[name]}?view=all", wait_until="load")
                page.wait_for_selector("#session-result")

            visit("garuda")
            check("Garuda's summary says it is Garuda's", "Garuda wrote this summary, not the lead" in page.locator(
                ".orch .notice.warn").inner_text() and page.locator('[data-key="summary"][data-by="garuda"]').count() == 1)
            check("the Result card points to Garuda's summary", page.locator("#session-final").inner_text()
                  == "The final answer is Garuda's summary below.")
            shot("garuda-summary")
            visit("stalled")
            check("a stopped step says why", page.locator('.orch .notice.err[data-code="flow.orchestrate_stalled"]').count() == 1
                  and page.locator('tr.orch-task[data-status="failed"]').count() == 3)
            check("a stopped flow has no answer to point to", page.locator("#session-final").count() == 0
                  and "It did not finish." in page.locator("#run-headline").inner_text())
            check("the stop is explained once, with the command to copy",
                  page.locator("#view").inner_text().count("Every task failed in two rounds") == 1
                  and page.locator("#session-cause .run-command button").get_attribute("data-copy-text")
                  == f"garuda flow resume {ids['stalled']}")
            check("a failed task shows its session's own error",
                  page.locator(".orch .orch-error").all_inner_texts() == ["the agent crashed"] * 3)
            check("each round links to the lead session that decided it",
                  page.locator(".orch a.orch-lead").count() == 2)
            shot("stalled")
            visit("notasks")
            check("a step without tasks says so", "The lead finished without giving out any task." in page.locator(card).inner_text())
            visit("paused")
            check("a paused step is paused, not failed", page.locator(".orch .notice.paused").count() == 1
                  and status("r1-guide") == "quota" and page.locator(".orch .pill.failed").count() == 0)
            shot("paused")
            visit("resumed")
            check("both attempts are listed, the newest open", page.evaluate(
                "[...document.querySelectorAll('.orch-attempt')].map(d => d.dataset.attempt + d.open).join()") == "2true,1false")
            newest = page.locator('.orch-attempt[data-attempt="2"]')
            check("reused tasks say where they come from", "reused from attempt 1" in newest.locator(
                'tr.orch-task[data-task="r1-writer"]').inner_text()
                and "reused" not in newest.locator('tr.orch-task[data-task="r1-guide"]').inner_text())
            shot("resumed")
            visit("plain")
            check("a session without the step has no card and no host", page.locator(".orch").count() == 0
                  and page.locator("#session-orchestrate-host").inner_html() == "")
            page.goto(f"{BASE}#/runs/{flow}", wait_until="load")
            check("the trace page sums it up too", count_is(page, ".orch-attempt-line", 1))
            visit_trace = page.inner_text("#view")
            check("the trace shows the task table, like the session page",
                  page.locator(".orch tr.orch-task").count() > 0, str(page.locator(".orch").count()))
            page.click("#run-tab-details")
            visit_trace = page.inner_text("#view")
            check("Measured says the figure is only the lead's first prompt",
                  "lead's first prompt only" in visit_trace)
            check("nothing left this dashboard", all(url.startswith(BASE) for url in asked),
                  str([url for url in asked if not url.startswith(BASE)][:3]))
            browser.close()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    for problem in problems:
        print("PROBLEM:", problem)
    print("orchestrate ok" if not problems else "")
    return 1 if problems else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--seed"]:
        seed(Path(sys.argv[2]))
        sys.exit(0)
    if sys.argv[1:2] == ["--live"]:
        live(Path(sys.argv[2]))
        sys.exit(0)
    sys.exit(main())
