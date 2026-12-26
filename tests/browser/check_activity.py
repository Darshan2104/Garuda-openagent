"""Drive Activity (#1273) in Chrome, over a store with more than 1,100 old runs.

What only a real browser can get wrong: old runs without an outcome do not bury recent work and
are still counted and one click away; a search looks through all of them; the filters live in
the address, so reload, Back and Forward work; a refresh keeps the focus, the scroll and every
row that did not change; coming Back from a run returns to the same place. Fails on any console
error. The store is seed_shell_runs.py's: one session per state, plus bulk runs a month old.
"""

import json
import os
import tempfile
from pathlib import Path

from browser_support import NAV_TIMEOUT_MS, count_is, launch, settle, text_contains, throttle
from playwright.sync_api import sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8897/")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
MANIFEST = json.loads(Path(os.environ["GARUDA_CHECK_SHELL_MANIFEST"]).read_text())
IDS, BULK, FIB = MANIFEST["ids"], MANIFEST["bulk"], MANIFEST["fib"]
RECENT = MANIFEST["total"] - BULK
ROW = "li.act-row"

problems: list[str] = []


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail if not cond else ''}")
    if not cond:
        problems.append(f"{label} {detail}".strip())


def activity(page, query=""):
    page.goto(f"{BASE}#/setup", wait_until="load")
    page.goto(f"{BASE}#/activity{query}", wait_until="load")
    page.wait_for_selector(ROW)


with sync_playwright() as p:
    browser = launch(p)
    page = throttle(browser.new_page(viewport={"width": 1440, "height": 900}))
    page.set_default_navigation_timeout(NAV_TIMEOUT_MS)
    page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
            if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.goto(f"{BASE}#t={TOKEN}", wait_until="load")

    # --- recent work first; the old runs are counted, not listed ----------------------------
    activity(page)
    check("only the recent runs are listed", count_is(page, ROW, RECENT), str(page.locator(ROW).count()))
    check("the old ones are counted", f"{BULK:,} older runs stopped without an outcome"
          in page.inner_text("#activity-folded"), page.inner_text("#activity-folded"))
    order = page.locator(ROW).evaluate_all("r => r.map(x => x.dataset.status)")
    active = {"working", "waiting", "queued"}
    check("work going on now is on top", set(order[:sum(o in active for o in order)]) <= active, str(order))
    check("and has its own heading", page.locator("#activity-list > li h2").first.inner_text() == "Now")
    page.screenshot(path=str(SHOTS / "activity-1440.png"))

    page.click('#activity-folded [data-show="old"]')
    check("one click lists them, a page at a time", count_is(page, ROW, 50)
          and f"of {MANIFEST['total']:,} runs" in page.inner_text("#activity-count"), page.inner_text("#activity-count"))
    check("the choice is in the address", page.evaluate("location.hash") == "#/activity?old=1", page.evaluate("location.hash"))
    page.click("#activity-more")
    check("Show more appends the next page", count_is(page, ROW, 100))
    check("and moves the keyboard to the first new row", settle(page, """() => {
        const rows = [...document.querySelectorAll('li.act-row')];
        return rows.indexOf(document.activeElement.closest('li.act-row')) === 50; }"""))
    page.go_back()
    check("Back folds them again", count_is(page, ROW, RECENT))

    # --- a search looks through every run, folded or not --------------------------------------
    page.fill("#activity-search", "fibonacci")
    check("a search finds old runs too", text_contains(page, "#activity-count", f"of {FIB} runs"),
          page.inner_text("#activity-count"))
    check("typing keeps the focus", page.evaluate("document.activeElement.id") == "activity-search")
    page.reload(wait_until="load")
    check("a reload keeps the search", text_contains(page, "#activity-count", f"of {FIB} runs")
          and page.input_value("#activity-search") == "fibonacci")
    page.fill("#activity-search", "nothing is called this")
    page.click("#activity-clear")
    check("an empty result offers a way out", count_is(page, ROW, RECENT)
          and page.input_value("#activity-search") == "" and page.evaluate("location.hash") == "#/activity")

    # --- filters -------------------------------------------------------------------------------
    page.select_option("#activity-status", "failed")
    check("the status filter leaves only that status",
          settle(page, "() => { const r = [...document.querySelectorAll('li.act-row')]; return r.length > 0"
                       " && r.every(x => x.dataset.status === 'failed'); }"))
    page.go_back()
    check("Back undoes it", count_is(page, ROW, RECENT) and page.input_value("#activity-status") == "")
    page.go_forward()
    check("Forward applies it again", settle(page, "() => document.getElementById('activity-status').value === 'failed'"
                                                   " && document.querySelectorAll('li.act-row').length > 0"))
    activity(page, "?flow=review-loop")
    check("the flow filter leaves that flow", count_is(page, ROW, 1)
          and page.locator(ROW).get_attribute("data-session") == IDS["flow"])
    activity(page, "?old=1&model=openrouter/anthropic/claude-sonnet-4")
    check("the model filter covers the whole store", text_contains(page, "#activity-count", f"of {BULK:,} runs"),
          page.inner_text("#activity-count"))

    # --- a refresh changes nothing the reader is on ----------------------------------------------
    activity(page, "?old=1")
    page.click("#activity-more")
    count_is(page, ROW, 100)
    page.evaluate("""() => { document.querySelectorAll('li.act-row').forEach(r => { r.__seen = true; });
        document.querySelectorAll('li.act-row')[40].querySelector('a').focus(); window.scrollTo(0, 1500);
        // the next paint finds this row changed, as a new time or state would make it
        document.querySelectorAll('li.act-row')[40].__html = 'stale'; }""")
    before = page.evaluate("[scrollY, document.activeElement.getAttribute('href')]")
    with page.expect_response(lambda r: "/api/activity?" in r.url):
        page.evaluate("STATE.activity.poller.now()")
    check("the changed row is replaced", settle(page, "() => !document.querySelectorAll('li.act-row')[40].__seen"))
    after = page.evaluate("[scrollY, document.activeElement.getAttribute('href')]")
    check("the focus and the scroll stay", after == before, f"{before} -> {after}")
    kept = page.evaluate("[...document.querySelectorAll('li.act-row')].filter(r => r.__seen).length")
    check("rows that did not change keep their node, and the loaded ones stay", kept >= 95
          and page.locator(ROW).count() == 100, str(kept))

    # --- Back from a run ----------------------------------------------------------------------------
    page.locator(ROW).nth(70).scroll_into_view_if_needed()
    place = page.evaluate("Math.round(scrollY)")
    page.locator(f"{ROW} a.act-open").nth(70).click()
    page.wait_for_selector("#session-head")
    page.go_back()
    check("Back returns to the same rows at the same place", count_is(page, ROW, 100)
          and settle(page, "y => Math.abs(scrollY - y) < 4", place), f"{place} -> {page.evaluate('scrollY')}")

    # --- a failed read says so and keeps what was loaded ----------------------------------------------
    page.route("**/api/activity?*", lambda route: route.fulfill(status=500, json={"error": {"code": "x", "message": "disk is full"}}))
    page.on("console", lambda m: problems.remove(f"console.{m.type}: {m.text}") if "500" in m.text and f"console.{m.type}: {m.text}" in problems else None)
    page.evaluate("STATE.activity.poller.now()")
    check("a failed refresh says so and keeps the rows", text_contains(page, "#activity-error", "disk is full")
          and page.locator(ROW).count() == 100, page.inner_text("#activity-error"))
    page.unroute("**/api/activity?*")
    page.evaluate("STATE.activity.poller.now()")
    check("and the next good one clears it", settle(page, "() => document.getElementById('activity-error').hidden"))

    for scheme in ("light", "dark"):
        phone = throttle(browser.new_page(viewport={"width": 390, "height": 844}, color_scheme=scheme))
        phone.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        phone.goto(f"{BASE}#t={TOKEN}", wait_until="load")
        phone.goto(f"{BASE}#/activity", wait_until="load")
        phone.wait_for_selector(ROW)
        check(f"390px ({scheme}): no sideways scroll", phone.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        phone.screenshot(path=str(SHOTS / f"activity-390-{scheme}.png"), full_page=True)
        phone.close()
    browser.close()

for problem in problems:
    print("PROBLEM:", problem)
raise SystemExit(1 if problems else 0)
