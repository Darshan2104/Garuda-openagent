"""Drive Home (the landing page) in Chrome, over far more sessions than one list holds.

Over fixtures from the production writers (`seed_sessions.py --overview`): more than 200
finished sessions newer than the crashed, waiting and running ones, so the page only passes
if the server selects them from every session. Asserts that the token URL lands here, each
section's rows and links, that unknown stays unknown and review never reads as
verification, that session sections render while the slow reads are still out, that one
failing read leaves the rest of the page usable and recovers on Retry, that a poll updates
rows in place, that no poller survives navigation, the empty states (read-only and write
mode), the tab shortcuts, and no horizontal scroll at 390 px in either theme. Fails on any
console error.
"""

import os
import re
import tempfile
import time
from pathlib import Path

from browser_support import launch
from playwright.sync_api import sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8897/")
EMPTY_BASE = os.environ.get("GARUDA_CHECK_EMPTY_BASE")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))

problems: list[str] = []
#: Console errors the check provokes on purpose (a 500 it injects), by URL fragment.
expected_failures: set[str] = set()


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail}")
    if not cond:
        problems.append(label)


def on_console(message):
    if message.type not in ("error", "warning"):
        return
    location = (message.location or {}).get("url", "")
    if "Failed to load resource" in message.text and any(f in location for f in expected_failures):
        return
    problems.append(f"console.{message.type}: {message.text} {location}")


def text(page, selector):
    return page.locator(selector).inner_text()


def wait_ready(page):
    page.wait_for_selector("#home-running-list li")
    page.wait_for_selector('#home-attention-list li[data-kind="harness"]', timeout=30000)


def no_horizontal_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


with sync_playwright() as p:
    browser = launch(p)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.on("console", on_console)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    requests: list[str] = []
    page.on("request", lambda r: requests.append(r.url))

    # --- the token URL lands on the overview, and session sections do not wait for slow reads
    held = []
    page.route("**/api/setup", lambda route: held.append(route))
    page.goto(f"{BASE}#t={TOKEN}", wait_until="load")
    page.wait_for_selector("#home-running-list li")
    check("the token URL lands on the overview", page.evaluate("location.hash") == "#/",
          page.evaluate("location.hash"))
    check("Home is the first place and marked",
          page.locator(".place").first.inner_text() == "Home"
          and page.locator('.place[data-place="home"][aria-current="page"]').count() == 1)
    check("sessions render while setup is still loading",
          len(held) == 1 and page.locator("#home-recent-list li").count() > 0
          and page.locator('#home-attention-list li[data-kind="harness"]').count() == 0)
    for route in held:
        route.continue_()
    page.unroute("**/api/setup")
    wait_ready(page)

    attention = text(page, "#home-attention")
    rows = page.locator("#home-attention-list li[data-kind]:not(.home-fold)")
    kinds = rows.evaluate_all("r => r.map(x => x.dataset.kind)")
    approvals = page.locator("#home-attention-list > li.home-approval")
    check("the waiting approval is there to read, and the expired one is told apart",
          approvals.count() == 1 and "rm -rf build" in approvals.locator("pre").inner_text()
          and "1 request ran out of time" in attention, attention[:400])
    check("older than the newest 200: crashed sessions are listed",
          kinds.count("crashed") == 2 and page.locator("#home-attention-list a.home-name", has_text="crashed-session").count() == 1,
          str(kinds))
    check("older than the newest 200: the waiting session is its approval's card, once",
          approvals.filter(has_text="waiting-session").count() == 1 and "waiting" not in kinds, str(kinds))
    crashed_link = page.locator('#home-attention-list li[data-kind="crashed"]').filter(has_text="crashed-session").locator("a.home-name")
    check("a crashed row links to its session",
          crashed_link.get_attribute("href") == "#/sessions/00000000-0000-0000-0000-000000000003")
    deadline = page.locator('#home-attention-list li[data-kind="paused"]').filter(has_text="overview-flow-deadline")
    check("a flow paused on its deadline says so", deadline.count() == 1
          and "ran past its deadline" in deadline.inner_text()
          and deadline.get_attribute("data-code") == "flow.step_deadline")
    quota = page.locator("#home-running-list li").filter(has_text="overview-flow-quota")
    check("a flow waiting for quota says so, among what goes on by itself",
          quota.count() == 1 and "Paused, resumes automatically" in quota.inner_text())
    check("each row says how old it is",
          all(re.search(r"(ago|just now|catalog|Denied by itself)", t) for t in rows.evaluate_all("r => r.map(x => x.textContent)")),
          str(rows.evaluate_all("r => r.map(x => x.textContent)")))
    harness_rows = page.locator('#home-attention-list li[data-kind="harness"]')
    check("a logged-out harness a role uses needs attention, with the age of the reading",
          bool(re.search(r"Claude Code is logged out[\s\S]*Checked (just now|\d+m ago)",
                         harness_rows.filter(has_text="Claude Code").inner_text())), harness_rows.all_inner_texts())
    check("a role on a harness the catalog does not know needs attention",
          "ghost is not in the runtime catalog" in harness_rows.filter(has_text="ghost").inner_text())
    check("nothing calm is said when something needs you", "Nothing needs you" not in text(page, "#home-root"))

    running = text(page, "#home-running")
    more = "#home-running-status"
    listed = page.evaluate("homeFlights(HOME.overview).map(r => r.name)")
    check("working now holds the working, waiting and queued sessions",
          all(n in listed for n in ("running-session", "waiting-session", "queued-session", "flow-session")), str(listed))
    check("what is not shown is counted", page.locator("#home-running-list li.flight").count() == min(6, len(listed))
          and (len(listed) <= 6 or f"And {len(listed) - 6} more" in text(page, more)), text(page, "#home-running"))
    check("a crashed session is not 'running'", "crashed-session" not in running)
    check("a queued session shows its position", "Number 1 in the queue" in running, running)
    flow_row = page.locator("#home-running-list li.flight").filter(has_text="overview-flow-running")
    check("a flow's in-flight step from its journal", "Working on Code, attempt 2" in flow_row.inner_text()
          and flow_row.locator(".flowline .station[data-state='running']").count() == 1, flow_row.inner_text())
    plain = page.locator("#home-running-list li.flight").filter(has_text="flow-session")
    check("a flow without a journaled step shows no step", "Working on" not in plain.inner_text(), plain.inner_text())
    check("running rows link to their session pages",
          page.locator("#home-running-list a.home-name").evaluate_all(
              "a => a.length && a.every(x => x.getAttribute('href').startsWith('#/sessions/'))"))

    recent = page.locator("#home-recent-list > li")
    check("the newest finished runs are listed", recent.count() == 6, str(recent.count()))
    verified = recent.filter(has_text="overview-verified").inner_text()
    check("verification is its own word", "Done" in verified and "Verified by your checks" in verified, verified)
    chips = recent.locator(".home-check").all_inner_texts()  # a row's task may well say "review"
    check("recent never shows a review or self-check as verification",
          chips and not [c for c in chips if "review" in c or "self-check" in c], str(chips))
    check("recent links to every session", page.locator('#home-recent a[href="#/activity"]').count() == 1)

    unchecked = text(page, "#home-unchecked")
    check("a login nobody confirmed is said, never guessed",
          "Codex" in unchecked and "not confirmed" in unchecked
          and page.locator('#home-unchecked a[href="#/providers"]').count() == 1, unchecked)
    check("fallback use is named", page.evaluate(
        "homeHarnesses(HOME).filter(h => h.id === 'codex')[0].roles.join()") == "reviewer (fallback)")
    check("only the harnesses roles use are judged", page.evaluate(
        "homeHarnesses(HOME).map(h => h.id).join()") == "claude,codex,ghost")
    check("hostile names stay text", page.locator("img[src='x']").count() == 0
          and page.evaluate("window.__pwned === undefined") and '"><img' in text(page, "#home-attention"))
    check("a read-only dashboard shows no control that would be refused",
          page.locator("#home-root button:not([data-copy])").count() == 0)
    check("no horizontal scroll at 1440", no_horizontal_scroll(page))
    check("Get started is gone once a session exists", page.locator("#home-start li").count() == 0)
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        page.screenshot(path=str(SHOTS / f"overview-1440-{scheme}.png"), full_page=True)

    # --- a configuration error, injected into the real setup answer -----------------------
    def with_error(route):
        response = route.fetch()
        payload = response.json()
        payload["diagnostics"].append({"code": "config.invalid_value", "level": "error",
                                       "message": "roles.coder.effort must be one of low, medium, high"})
        route.fulfill(response=response, json=payload)

    page.route("**/api/setup", with_error)
    page.evaluate("location.hash = '#/sessions'")
    page.wait_for_selector("#sessions-table")
    page.evaluate("location.hash = '#/'")
    page.wait_for_selector('#home-attention-list li[data-kind="config"]', timeout=30000)
    config = page.locator('#home-attention-list li[data-kind="config"]')
    check("an error-level diagnostic needs attention and links to Setup",
          "configuration has 1 error" in config.inner_text() and "must be one of low" in config.inner_text()
          and config.get_attribute("data-code") == "config.invalid_value"
          and config.locator('a[href="#/setup"]').count() == 1)
    page.unroute("**/api/setup", with_error)

    # --- one failing read leaves the rest usable, and Retry recovers it --------------------
    expected_failures.add("/api/providers")
    page.route("**/api/providers", lambda route: route.fulfill(
        status=500, json={"error": {"code": "unavailable", "message": "providers exploded"}}))
    page.evaluate("location.hash = '#/sessions'")
    page.wait_for_selector("#sessions-table")
    page.evaluate("location.hash = '#/'")
    page.wait_for_selector('#home-attention-status [data-home-error="providers"]', timeout=30000)
    page.wait_for_selector("#home-recent-list li")
    check("the failing section shows its error and a retry",
          "providers exploded" in text(page, "#home-attention-status")
          and page.locator('#home-attention-status button[data-home-retry="providers"]').count() == 1)
    check("the rest of the page stays usable",
          page.locator("#home-running-list li").count() >= 4 and page.locator("#home-recent-list li").count() == 6
          and page.locator('#home-attention-list li[data-kind="crashed"]').count() == 2)
    page.set_viewport_size({"width": 390, "height": 900})
    page.screenshot(path=str(SHOTS / "overview-390-failed-section.png"), full_page=True)
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.unroute("**/api/providers")
    page.click('#home-attention-status button[data-home-retry="providers"]')
    page.wait_for_selector('#home-attention-list li[data-kind="harness"]', timeout=30000)
    check("retry recovers the section", page.locator('#home-attention-list li[data-kind="harness"]').count() == 2
          and page.locator('[data-home-error="providers"]').count() == 0)

    # --- polling updates in place, and no poller survives navigation -----------------------
    page.evaluate("HOME_FAST_MS = 300; HOME_SLOW_MS = 600000")
    page.evaluate("location.hash = '#/sessions'")
    page.wait_for_selector("#sessions-table")
    page.evaluate("location.hash = '#/'")
    page.wait_for_selector("#home-running-list li")
    page.evaluate("window.__row = document.querySelector('#home-running-list li'); window.scrollTo(0, 200)")
    before = len([u for u in requests if "/api/overview" in u])
    # Three polls at 300 ms; waited for rather than slept on, so a loaded machine is not a FAIL.
    deadline = time.monotonic() + 10
    while (len([u for u in requests if "/api/overview" in u]) - before < 3
           and time.monotonic() < deadline):
        page.wait_for_timeout(100)
    polled = len([u for u in requests if "/api/overview" in u]) - before
    check("the overview refreshes on its interval", polled >= 3, str(polled))
    check("a poll leaves unchanged rows and scroll in place",
          page.evaluate("window.__row.isConnected") and page.evaluate("window.scrollY") == 200)
    page.evaluate("location.hash = '#/sessions'")
    page.wait_for_selector("#sessions-table")
    page.wait_for_timeout(300)
    before = len([u for u in requests if re.search(r"/api/(overview|setup|providers)", u)])
    page.wait_for_timeout(1500)
    after = len([u for u in requests if re.search(r"/api/(overview|setup|providers)", u)])
    check("no overview poller survives navigating away", after == before, f"{after - before} requests")

    # --- shortcuts: 1 is Home, 2 the next place -----------------------------------------------
    page.locator("body").click(position={"x": 5, "y": 300})
    page.keyboard.press("1")
    page.wait_for_function("location.hash === '#/'")
    page.keyboard.press("2")
    page.wait_for_function("location.hash === '#/flows'")
    check("number keys follow the places", True)

    # --- an empty answer in read-only mode offers no start links ------------------------------
    page.route("**/api/overview", lambda route: route.fulfill(json={
        "generated_at": time.time(), "sessions_total": 0,
        "approvals": {"waiting": 0, "expired": 0, "sessions": 0},
        "attention": {k: {"items": [], "total": 0} for k in ("crashed", "waiting", "paused")},
        "running": {"items": [], "total": 0}, "recent": []}))
    page.evaluate("location.hash = '#/'")
    page.wait_for_selector('#home-root[data-phase="first"]', timeout=30000)
    check("read-only empty state: nothing has run, and nothing offers to start",
          "Nothing has run yet" in text(page, "#home-lead") and "read-only" in text(page, "#home-start")
          and page.locator('#home-root a[href="#/start"], #home-root a[href="#/flows"], #home-root a[href="#/chat"]').count() == 0)
    page.unroute("**/api/overview")

    # --- 390 px, both themes ---------------------------------------------------------------
    page.evaluate("HOME_FAST_MS = 10000")
    page.set_viewport_size({"width": 390, "height": 900})
    page.evaluate("location.hash = '#/sessions'")
    page.wait_for_selector("#sessions-table")
    page.evaluate("location.hash = '#/'")
    wait_ready(page)
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        check(f"no horizontal scroll at 390 ({scheme})", no_horizontal_scroll(page),
              str(page.evaluate("[document.documentElement.scrollWidth, document.documentElement.clientWidth]")))
        page.screenshot(path=str(SHOTS / f"overview-390-{scheme}.png"), full_page=True)

    # --- a real empty store, in write mode -------------------------------------------------
    if EMPTY_BASE:
        empty = context.new_page()
        empty.on("console", on_console)
        empty.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        empty.goto(f"{EMPTY_BASE}#t={TOKEN}", wait_until="load")
        empty.wait_for_selector("#home-start li", timeout=30000)
        steps = empty.locator("#home-start li")
        check("empty: Get started lists the three steps", steps.evaluate_all("r => r.map(x => x.dataset.step)")
              == ["login", "init", "run"], str(steps.count()))
        check("empty: the init step copies its command",
              steps.nth(1).locator('button[data-copy="garuda init"]').count() == 1)
        check("empty: says that nothing has run, and never that nothing needs you",
              "Nothing has run yet" in text(empty, "#home-lead")
              and "Nothing needs you" not in text(empty, "#home-root"))
        starts = empty.evaluate("STATE.health.capabilities.starter_start === true")
        check("empty: one clear way to start where this dashboard can, else why not",
              empty.locator('#home-start a.btn-primary[href="#/start"]').count() == (1 if starts else 0)
              and (starts or "cannot start a flow on this computer" in text(empty, "#home-start")))
        check("empty: no roles, so the way to connect a model",
              empty.locator('#home-start .blank-actions a[href="#/setup"]').count() == 1)
        empty.emulate_media(color_scheme="dark")
        empty.screenshot(path=str(SHOTS / "overview-empty-1440-dark.png"), full_page=True)

        # --- the rest of a fresh install: Setup's fix, empty tables, tab titles, a bad link
        empty.evaluate("location.hash = '#/setup'")
        empty.wait_for_selector("#setup-diagnostics")
        check("the missing config's fix copies the command alone", empty.locator(
            '.diag[data-code="config.missing"] button.copy-fix').get_attribute("data-copy") == "garuda init")
        check("the browser tab names the page", empty.title() == "Setup · Garuda", empty.title())
        empty.evaluate("location.hash = '#/usage'")
        empty.wait_for_selector("#usage-blank")
        check("an empty usage page says so, with a next step and no zeros",
              empty.locator("#view table, .lead-figure").count() == 0
              and "No usage recorded yet" in text(empty, "#usage-blank")
              and empty.locator("#usage-blank a.btn-primary").count() == 1)
        empty.evaluate("location.hash = '#/runs/%zz'")
        empty.wait_for_selector("#no-such-view")
        empty.reload(wait_until="load")
        empty.wait_for_selector("#no-such-view")
        check("a link that does not decode is no such view, also on reload",
              empty.locator("#boot-error").count() == 0 and empty.title() == "No such view · Garuda", empty.title())
        empty.close()
    else:
        print("empty-store checks: skipped (GARUDA_CHECK_EMPTY_BASE not set)")
    browser.close()

if problems:
    print("PROBLEMS:", *problems, sep="\n  ")
    raise SystemExit(1)
print("overview ok")
