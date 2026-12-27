"""The five places, quick search and the approvals sheet (#1268).

Against the write-mode dashboard of ``run_checks.py``'s ``shell`` section (seed_shell_runs.py:
1,159 sessions, one waiting approval, a session whose name is markup). Asserts:

* every route opens the page it always did, with its place and its page marked; Start and
  Connections are pages of their own, ``#/activity`` leads to one, and Back leaves all three;
* every page is reached by clicking from Home, on a laptop and on a phone;
* search works by keyboard alone: Cmd+K and Ctrl+K open it, also from a field; typing finds a
  page, a flow and a run far outside the recent ones; arrows move, Enter opens, Escape closes
  and gives the focus back; no single-key shortcut acts behind it;
* slow and failed reads: pages still open while flows and runs hang, a late answer neither
  moves the choice nor lands under a newer question, a failed part says so and is retried
  from the keyboard;
* a name that is markup is shown as text;
* the approvals sheet opens from any page, answers bound to the digest it showed, says a
  refusal in the server's words, and claims no count when the check failed.

Fails on any page error, and on console errors other than the requests it fails on purpose.
"""

import json
import os
import tempfile
from pathlib import Path

from browser_support import NAV_TIMEOUT_MS, launch, settle, text_contains, throttle
from playwright.sync_api import sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8897/")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
MANIFEST = json.loads(Path(os.environ["GARUDA_CHECK_SHELL_MANIFEST"]).read_text())
DONE = MANIFEST["ids"]["done"]

#: route -> (place, page inside it or None, text only that page shows)
ROUTES = {
    "#/": ("home", None, None), "#/overview": ("home", None, None),
    "#/start": ("start", None, "What should get done?"), "#/start?workspace=0": ("start", None, "What should get done?"),
    "#/connections": ("connections", None, "logged in"),
    "#/flows": ("start", "flows", "Flows"), "#/flows?workspace=0": ("start", "flows", "Flows"),
    "#/flows/plan-only?workspace=0": ("start", "flows", "plan-only"),
    "#/starters": ("start", "starters", "Starters"), "#/chat": ("start", "chat", "Chat"),
    "#/activity": ("activity", None, "Activity"), "#/activity?status=crashed": ("activity", None, "Activity"),
    f"#/sessions/{DONE}": ("activity", None, "done-session"),
    "#/runs": ("activity", None, "Activity"), f"#/runs/{DONE}": ("activity", None, None),
    "#/usage": ("usage", None, None), "#/usage?range=30d": ("usage", None, None),
    "#/setup": ("connections", "setup", "Setup"), "#/providers": ("connections", "providers", "Providers"),
    "#/runtimes": ("connections", "runtimes", "Runtimes"), "#/inbox": (None, None, "Approvals"),
}
#: An old list link opens the same list, under the address the page has now.
MOVED = {"#/sessions": "#/activity", "#/sessions?q=fibonacci": "#/activity?q=fibonacci",
         "#/sessions?q=fib&state=crashed": "#/activity?q=fib&status=crashed"}
LOADED = "() => { const v = document.getElementById('view'); return v.children.length > 0 && !v.querySelector('.loading'); }"
MARKED = """() => [...document.querySelectorAll('.place[aria-current], .nav-link[aria-current]')]
  .filter(a => a.getClientRects().length).map(a => a.dataset.place || a.dataset.nav)"""
CHOSEN = """() => { const id = document.getElementById('finder-input').getAttribute('aria-activedescendant');
  const node = id && document.getElementById(id);
  return node && node.getAttribute('aria-selected') === 'true' ? node.querySelector('.hit-name').textContent : null; }"""
OPEN = "() => document.getElementById('finder').open"

problems: list[str] = []
expected_failures = {"on": False}


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail if not cond else ''}")
    if not cond:
        problems.append(f"{label} {detail}".strip())


def opened(browser, width=1440, height=900):
    context = browser.new_context(viewport={"width": width, "height": height})
    context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
    page = throttle(context.new_page())
    page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
            if m.type in ("error", "warning") and not (expected_failures["on"] and "Failed to load resource" in m.text) else None)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.goto(f"{BASE}#t={TOKEN}", wait_until="load")
    settle(page, "() => !!document.querySelector('.place[aria-current]')")
    return page


def finder_ready(page):
    return settle(page, "() => FINDER.flows.state !== 'loading' && FINDER.runs.state !== 'loading'")


def names(page):
    return page.eval_on_selector_all("#finder-hits .hit-name", "els => els.map(e => e.textContent)")


def places_checks(page):
    for route, (place, inside, text) in ROUTES.items():
        page.goto(BASE + route, wait_until="load")
        loaded = settle(page, LOADED)
        want = [x for x in (place, inside) if x]
        marked = page.evaluate(MARKED)
        check(f"{route}: opens, marked {want}", loaded and marked == want and page.locator("#no-such-view").count() == 0
              and (text is None or text in page.inner_text("#view")), f"{marked} {page.inner_text('#view')[:80]!r}")
        check(f"{route}: the address is kept", page.evaluate("location.hash") == route, page.evaluate("location.hash"))
    for old, now in MOVED.items():
        page.goto(BASE + "#/usage", wait_until="load")
        page.evaluate("h => { location.hash = h; }", old)
        check(f"{old} opens {now}", settle(page, "h => location.hash === h", now) and settle(page, LOADED)
              and page.evaluate(MARKED) == ["activity"], page.evaluate("location.hash"))
        page.go_back()
        check(f"Back from {old} leaves it", settle(page, "() => location.hash === '#/usage'"), page.evaluate("location.hash"))
    for short, lands in (("#/start", "start"), ("#/connections", "connections")):
        page.goto(BASE + "#/usage", wait_until="load")
        page.evaluate("h => { location.hash = h; }", short)
        check(f"{short} opens a page of its place",
              settle(page, "p => (document.querySelector('.place[aria-current]') || {dataset: {}}).dataset.place === p", lands)
              and settle(page, LOADED) and page.locator("#no-such-view").count() == 0)
        page.go_back()
        check(f"Back from {short} leaves it", settle(page, "() => location.hash === '#/usage'"), page.evaluate("location.hash"))


def click_checks(page, width):
    """Every page, from Home, with clicks only: by the sub-navigation, or by the links of a
    place that has a page of its own (which shows no sub-navigation until one is followed)."""
    for place, pages in (("home", []), ("start", ["flows", "starters", "chat"]), ("activity", []),
                         ("usage", []), ("connections", ["setup", "providers", "runtimes"])):
        page.click('.place[data-place="home"]')
        page.click(f'.place[data-place="{place}"]')
        check(f"{width}: {place} is one click away", settle(page, f"p => ({MARKED})().includes(p)", place) and settle(page, LOADED))
        shown = page.eval_on_selector_all(".nav-link", "els => els.filter(e => e.getClientRects().length).map(e => e.dataset.nav)")
        own_page = place in ("start", "connections")
        check(f"{width}: {place} shows its pages", shown == ([] if own_page else pages), str(shown))
        for name in pages:
            if own_page:
                page.click(f'.place[data-place="{place}"]')
                page.click(f'#view a[href^="#/{name}"]')
            else:
                page.click(f'.nav-link[data-nav="{name}"]')
            check(f"{width}: {place} leads to {name}", settle(page, f"() => location.hash.startsWith('#/{name}')")
                  and settle(page, f"p => ({MARKED})().includes(p)", name) and settle(page, LOADED))


def search_checks(page):
    page.goto(BASE + "#/usage", wait_until="load")
    settle(page, LOADED)
    page.focus("#theme-toggle")
    for combo in ("Meta+k", "Control+k"):
        page.keyboard.press(combo)
        check(f"{combo} opens search, in its field", settle(page, OPEN)
              and page.evaluate("document.activeElement.id") == "finder-input")
        page.keyboard.press("Escape")
        check(f"{combo}: Escape closes it and gives the focus back", not page.evaluate(OPEN)
              and page.evaluate("document.activeElement.id") == "theme-toggle", page.evaluate("document.activeElement.id"))
    for _ in range(4):  # closed and opened again at once: the last opening still loads
        page.keyboard.press("Control+k")
    page.keyboard.press("/")
    check("/ opens search on a page without its own", settle(page, OPEN))
    check("flows and runs load", finder_ready(page))
    listed = names(page)
    check("nothing typed: the five places, flows and recent runs",
          listed[:5] == ["Home", "Start", "Activity", "Usage", "Connections"] and "done-session" in listed, str(listed))
    check("the first is chosen", page.evaluate(CHOSEN) == "Home")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    check("arrows move the choice", page.evaluate(CHOSEN) == "Activity", str(page.evaluate(CHOSEN)))
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    check("and wrap, with the last one in view", page.evaluate(CHOSEN) == names(page)[-1] and page.evaluate("""() => {
        const li = document.querySelector('#finder-hits [aria-selected="true"]').getBoundingClientRect();
        const box = document.getElementById('finder-hits').getBoundingClientRect();
        return li.top >= box.top - 1 && li.bottom <= box.bottom + 1; }"""))
    page.screenshot(path=str(SHOTS / "navigation-search.png"))
    theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
    page.keyboard.type("t5r")
    check("typed letters are text, not shortcuts", page.input_value("#finder-input") == "t5r"
          and page.evaluate("document.documentElement.getAttribute('data-theme')") == theme
          and page.evaluate("location.hash") == "#/usage")
    page.keyboard.press("Escape")

    def go(typed, expect_name, expect_hash):
        page.keyboard.press("Control+k")
        page.keyboard.type(typed)
        ready = settle(page, f"n => ({CHOSEN})() === n", expect_name)
        page.keyboard.press("Enter")
        check(f"typing {typed!r} and Enter opens {expect_hash}", ready and settle(page, "h => location.hash === h", expect_hash)
              and not page.evaluate(OPEN), f"{names(page)[:4]} {page.evaluate('location.hash')}")
        check("and the focus is in the page", settle(page, "() => document.activeElement.id === 'view'"))

    go("act", "Activity", "#/activity")
    go("tokens", "Usage", "#/usage")  # a word it is known by
    go("allow", "Approvals", "#/inbox")
    go("plan-only", "plan-only", "#/flows/plan-only?workspace=0")
    # A run far behind the recent ones: the server searches every session.
    go("bulk-371", "bulk-371", "#/sessions/20000000-0000-0000-0000-000000000371")
    page.goto(BASE + "#/runs", wait_until="load")
    page.wait_for_selector("#runs-table")
    page.get_by_role("searchbox").first.focus()
    page.keyboard.press("Control+k")
    check("it opens while typing in another field", settle(page, OPEN))
    page.keyboard.type("zzz-no-such-thing")
    check("no match says so", text_contains(page, "#finder-hits", "Nothing matches"))
    before = page.evaluate("location.hash")
    page.keyboard.press("Enter")
    check("and Enter does nothing", page.evaluate(OPEN) and page.evaluate("location.hash") == before)
    page.keyboard.press("Control+k")
    check("the same keys close it", not page.evaluate(OPEN))

    page.keyboard.press("Control+k")
    page.keyboard.type("onerror")
    check("a name that is markup is text", settle(page, """() => [...document.querySelectorAll('#finder-hits .hit-name')]
        .some(n => n.textContent.includes('<img src=x onerror='))""")
          and page.evaluate("!document.querySelector('#finder img') && window.__pwned === undefined"))
    page.keyboard.press("Escape")


def failure_checks(page):
    page.goto(BASE + "#/", wait_until="load")
    settle(page, LOADED)
    held = []
    page.route("**/api/flows?**", lambda route: held.append(route))
    page.route("**/api/sessions?limit=7**", lambda route: held.append(route))
    page.keyboard.press("Control+k")
    check("while flows and runs are slow it says so", text_contains(page, "#finder-hits", "Loading…"))
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    chosen = page.evaluate(CHOSEN)
    for route in held:
        route.continue_()
    held.clear()
    finder_ready(page)
    check("a late answer does not move the choice", chosen == "Activity" == page.evaluate(CHOSEN), str(page.evaluate(CHOSEN)))
    # The answer to an old question arrives after a newer one was asked.
    page.keyboard.type("done")
    settle(page, "() => FINDER.timer && FINDER.runs.state === 'loading'")
    page.wait_for_timeout(400)
    old = list(held)
    held.clear()
    page.fill("#finder-input", "failed-session")
    page.wait_for_timeout(400)
    for route in held:
        route.continue_()
    held.clear()
    settle(page, "() => FINDER.runs.state === 'ready'")
    for route in old:
        route.continue_()
    page.wait_for_timeout(400)
    check("an old answer does not land under a newer question", bool(old) and names(page) == ["failed-session"], str(names(page)))
    page.keyboard.press("Escape")
    page.unroute("**/api/flows?**")
    page.unroute("**/api/sessions?limit=7**")

    # A failed part says so; the rest works; the retry is a choice like any other.
    expected_failures["on"] = True
    page.route("**/api/flows?**", lambda route: route.fulfill(
        status=500, content_type="application/json", body='{"error": {"code": "internal", "message": "<b>broken</b>"}}'))
    page.keyboard.press("Control+k")
    check("a failed part says so", text_contains(page, "#finder-hits", "Could not load flows. <b>broken</b>"))
    finder_ready(page)
    check("the other parts still answer", {"Home", "done-session"} <= set(names(page)), str(names(page)))
    page.screenshot(path=str(SHOTS / "navigation-search-failed.png"))
    page.unroute("**/api/flows?**")
    for _ in range(12):
        if page.evaluate(CHOSEN) == "Try again":
            break
        page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    check("Try again works from the keyboard", settle(page, "() => FINDER.flows.state === 'ready' && FINDER.flows.rows.length > 0")
          and page.evaluate(OPEN) and page.evaluate("document.activeElement.id") == "finder-input")
    page.keyboard.press("Escape")

    # The dashboard is gone: pages can still be opened.
    page.route("**/api/**", lambda route: route.abort("connectionrefused"))
    page.keyboard.press("Control+k")
    page.keyboard.type("provid")
    settle(page, f"() => ({CHOSEN})() === 'Providers'")
    page.keyboard.press("Enter")
    check("a page opens while the dashboard cannot be reached", settle(page, "() => location.hash === '#/providers'"))
    check("the approvals button then claims no count", settle(
        page, "() => { refreshInboxBadge(); return document.getElementById('approvals-button').innerText.trim() === 'Approvals'; }"),
        page.inner_text("#approvals-button"))
    page.unroute("**/api/**")
    page.click("#conn-retry")
    check("and has it back after", settle(page, "() => document.getElementById('approvals-button').innerText.trim().replace(/\\s+/, ' ') === '1 approval'",
                                          timeout=20_000), page.inner_text("#approvals-button"))
    expected_failures["on"] = False


def sheet_checks(page):
    page.goto(BASE + "#/usage", wait_until="load")
    settle(page, LOADED)
    settle(page, "() => document.getElementById('nav-inbox-count').textContent === '1'")
    page.focus("#approvals-button")
    page.keyboard.press("Enter")
    page.wait_for_selector("#sheet-list .need")
    need = page.inner_text("#sheet-list")
    check("the sheet shows the action and who asks, not the expired one",
          "rm -rf build" in need and "waiting-session" in need and "git push" not in need, need)
    page.screenshot(path=str(SHOTS / "navigation-sheet.png"))
    page.keyboard.press("r")
    page.keyboard.press("5")
    check("no single key acts behind the sheet", page.evaluate("location.hash") == "#/usage"
          and page.evaluate("document.getElementById('approvals-sheet').open"))
    page.keyboard.press("Escape")
    check("Escape closes it and gives the focus back", page.evaluate("document.activeElement.id") == "approvals-button")
    page.locator("body").press("a")
    page.wait_for_selector("#sheet-list .need")
    answers = []

    def answer(route):
        answers.append(route.request.post_data_json)
        if len(answers) == 1:
            route.fulfill(status=503, content_type="application/json",
                          body='{"error": {"code": "unavailable", "message": "<i>busy</i>"}}')
        else:
            route.fulfill(status=200, content_type="application/json", body='{"recorded": true}')

    page.route("**/api/sessions/*/approvals/*", answer)
    digest = page.get_attribute("#sheet-list .need", "data-digest")
    expected_failures["on"] = True
    page.focus('#sheet-list [data-act="deny"]')
    page.keyboard.press("Enter")
    check("a refusal is shown in the server's words, and can be retried",
          text_contains(page, "#sheet-list .approval-result", "<i>busy</i> (unavailable, 503)")
          and page.locator('#sheet-list [data-act="deny"]').is_enabled())
    expected_failures["on"] = False
    page.dblclick('#sheet-list [data-act="allow"]')
    check("the answer is confirmed in place", text_contains(page, "#sheet-list .need", "answer recorded"))
    check("one answer per click, bound to the digest shown",
          answers == [{"allow": False, "digest": digest}, {"allow": True, "digest": digest}], str(answers))
    check("the focus stays in the sheet", page.evaluate("document.getElementById('approvals-sheet').contains(document.activeElement)"))
    page.unroute("**/api/sessions/*/approvals/*")
    page.click("#approvals-sheet a[href='#/inbox']")
    check("it leads to the Approvals page", settle(page, "() => location.hash === '#/inbox' && !document.getElementById('approvals-sheet').open"))
    check("whose button is marked", settle(page, "() => document.getElementById('approvals-button').getAttribute('aria-current') === 'page'"))


with sync_playwright() as p:
    browser = launch(p)
    laptop = opened(browser)
    places_checks(laptop)
    click_checks(laptop, 1440)
    search_checks(laptop)
    failure_checks(laptop)
    sheet_checks(laptop)
    phone = opened(browser, 390, 844)
    click_checks(phone, 390)
    phone.click("#find-button")
    finder_ready(phone)
    box = phone.locator("#finder").bounding_box()
    check("390: search fits the screen", box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 844, str(box))
    phone.click("#finder-close")
    phone.goto(BASE + "#/setup", wait_until="load")
    settle(phone, LOADED)
    check("390: the end of a page is not under the bottom bar", phone.evaluate("""() => {
        window.scrollTo(0, document.documentElement.scrollHeight);
        return document.getElementById('view').getBoundingClientRect().bottom
          <= document.getElementById('places').getBoundingClientRect().top + 1; }"""))
    browser.close()

if problems:
    print("\nFAILED:\n  " + "\n  ".join(problems))
    raise SystemExit(1)
print("\nOK: five places, quick search and the approvals sheet work by mouse and keyboard.")
