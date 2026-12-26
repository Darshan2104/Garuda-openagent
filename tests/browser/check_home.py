"""Drive Home (#1269) in Chrome over an ordinary day (`seed_home.py`).

Asserts what only a browser can get wrong: every need is on a laptop's first screen; a waiting
approval is answered from Home by keyboard, bound to its digest, and its card stays in place so
that no other button comes under the pointer; a refresh never moves the page, takes the focus
or changes the control under the pointer; clocks run; Log in and Resume run the code of their
own pages; today's figures carry the reader's own day and time zone; a lost server leaves the
page readable with its age; and a read-only dashboard says what to do and has no dead button.
Resume needs the Linux supervisor and Log in a vendor's command, so both servers' answers are
stubbed in the browser, with the requests checked. Fails on any console error.
"""

import json
import os
import re
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from browser_support import launch, settle, throttle
from playwright.sync_api import expect, sync_playwright

BASE = os.environ["GARUDA_CHECK_BASE"]
RO_BASE = os.environ["GARUDA_CHECK_RO_BASE"]
SESSIONS = Path(os.environ["GARUDA_CHECK_SESSIONS"])
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
SHIP, CHECK_STEP, DEADLINE, CRASHED = (f"00000000-0000-0000-1269-{n:012d}" for n in (1, 4, 5, 7))

problems: list[str] = []
errors: list[str] = []


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail if not cond else ''}")
    if not cond:
        problems.append(label)


def providers(route):
    """The seeded logins on any machine: whether the adapters are installed is not the point."""
    response = route.fetch()
    body = response.json()
    for card in body["harnesses"]:
        if card["id"] in ("claude", "codex"):
            card["available"] = True
            card["login_command"] = {"claude": "claude auth login", "codex": "codex login"}[card["id"]]
            card["login"] = {"state": "authenticated" if card["id"] == "claude" else "logged_out",
                             "checked_at": time.time() - 600}
    route.fulfill(response=response, json=body)


def open_home(browser, base=BASE, size=(1440, 900), zone="Pacific/Auckland", before=None):
    context = browser.new_context(viewport={"width": size[0], "height": size[1]}, timezone_id=zone)
    page = throttle(context.new_page())
    page.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda dialog: dialog.accept())
    page.route("**/api/providers", providers)
    if before:
        before(page)
    page.goto(f"{base}#t={TOKEN}", wait_until="load")
    expect(page.locator('[data-key="harness:codex"]')).to_be_visible(timeout=30_000)
    expect(page.locator("#home-running-list .flight")).to_have_count(3, timeout=30_000)
    expect(page.locator(".home-approval")).to_have_count(1)
    return page


def close(page):
    page.unroute_all(behavior="ignoreErrors")  # a slow read may still be out
    page.context.close()


def patched(page, change):
    """Answer /api/overview with the real body after ``change(body)``."""
    def handler(route):
        response = route.fetch()
        body = response.json()
        change(body)
        route.fulfill(response=response, json=body)

    page.unroute("**/api/overview")
    page.route("**/api/overview", handler)


def poll_now(page):
    """One round of the page's own overview read."""
    page.evaluate("homeLoad(HOME, '/api/overview', 'overview')")


def top(locator):
    return locator.evaluate("n => n.getBoundingClientRect().top")


def first_screen(browser):
    for size in ((1280, 720), (1440, 900)):
        page = open_home(browser, size=size)
        lowest = page.locator("#home-attention-list > li").evaluate_all(
            "r => Math.max(...r.map(x => x.getBoundingClientRect().bottom))")
        check(f"every need is on the first screen at {size[0]}x{size[1]}", lowest <= size[1], str(lowest))
        check("the sentence counts what is listed",
              "1 flow is working." in page.inner_text("#home-lead")
              and "4 things need you." in page.inner_text("#home-lead")
              and page.locator("#home-attention-list > li").count() == 4, page.inner_text("#home-lead"))
        close(page)


def flights_and_today(browser):
    asked = []
    page = open_home(browser, before=lambda p: p.on(
        "request", lambda r: asked.append(r.url) if "/api/today" in r.url else None))
    ship = page.locator(f'[data-key="run:{SHIP}"]')
    text = ship.inner_text()
    check("a flow at work: name, step, harness and model, activity",
          all(w in text for w in ("ship-the-export-page", "Working on Build", "Claude Code, sonnet", "Last activity")), text)
    check("its strip draws every step at full text size",
          ship.locator(".flowline .station").count() == 5
          and ship.locator(".flowline").evaluate(
              "n => Math.abs(n.getBoundingClientRect().width - n.viewBox.baseVal.width) < 2"))
    clock = ship.locator("[data-clock]")
    before = clock.inner_text()
    check("its clock runs", bool(re.fullmatch(r"\d+:\d\d", before))
          and settle(page, "([s, t]) => document.querySelector(s).textContent !== t",
                     [f'[data-key="run:{SHIP}"] [data-clock]', before], 5000), before)
    check("a flow whose only agent waits says so",
          "Waiting for your answer" in page.locator("#home-running-list li", has_text="check-the-docs").inner_text())
    quota = page.locator("#home-running-list li", has_text="translate-the-help-pages")
    check("a pause that ends by itself is not something you must do",
          "resumes automatically" in quota.inner_text()
          and page.locator("#home-attention-list", has_text="translate-the-help-pages").count() == 0)

    since = float(asked[0].split("since=")[1])
    local = datetime.fromtimestamp(since, ZoneInfo("Pacific/Auckland"))
    check("today is the reader's day, not the server's",
          (local.hour, local.minute, local.second) == (0, 0, 0) and 0 <= time.time() - since < 25 * 3600, str(local))
    facts = page.inner_text("#home-facts")
    check("the page prints the day's start and its zone",
          "Today began at" in facts and "Pacific/Auckland time" in facts, facts)
    check("open runs are said to be missing", "2 open runs come when they end" in facts, facts)
    if time.time() - since > 2 * 3600:  # every seeded run ended after this midnight
        check("a partial figure names what it leaves out",
              "Claude Code and Codex did not report tokens" in facts and "Codex did not report a cost" in facts
              and "By the harnesses' own estimate" in facts, facts)
    done = page.locator("#home-recent-list li", has_text="fix-the-date-picker").inner_text()
    check("outcome and verification are two words", "Done" in done and "Verified by your checks" in done, done)
    failed = page.locator("#home-recent-list li", has_text="try-the-new-parser").inner_text()
    check("a failed run says both", "Failed" in failed and "Not verified" in failed, failed)
    close(page)


def updates_hold_still(browser):
    page = open_home(browser, size=(1280, 720))
    page.evaluate("HOME.pollers.slice(0, -1).forEach(p => p.stop())")  # reads are asked for; the tick runs
    # Not every browser holds the scroll position by itself: the page must.
    page.evaluate("document.documentElement.style.overflowAnchor = 'none'")

    def more(body):
        old = body["attention"]["paused"]["items"][0]
        for n in range(3):
            body["attention"]["paused"]["items"].insert(0, {
                **old, "session_id": f"00000000-0000-0000-9999-{n:012d}", "name": f"another-{n}",
                "pause": {"kind": "deadline"}})
        for flow in body["running"]["items"]:
            if flow["session_id"] == SHIP:
                flow["progress"] = {**flow["progress"], "step": "test", "index": 3}

    # Under the pointer: the same control, in the same place.
    button = page.locator(f'[data-key="crashed:{CRASHED}"] a.btn')
    button.hover()
    page.evaluate("window.__b = document.querySelector('a.btn:hover')")
    y = top(button)
    patched(page, more)
    poll_now(page)
    expect(page.locator('[data-key^="paused:00000000-0000-0000-9999"]')).to_have_count(3)
    check("new needs do not move the control under the pointer", abs(top(button) - y) < 1, f"{y} {top(button)}")
    check("and it is still the same control", page.evaluate(
        "() => document.querySelector('a.btn:hover') === window.__b && window.__b.isConnected"))
    check("new needs wait at the end meanwhile", page.locator("#home-attention-list > li").first.get_attribute(
        "data-kind") == "approval" and "another" in page.locator("#home-attention-list > li").last.inner_text())
    page.mouse.move(5, 400)
    check("they take their place once the pointer leaves", settle(page, """() => {
        const keys = [...document.querySelectorAll('#home-attention-list > li')].map(n => n.dataset.key);
        return keys[1].startsWith('paused:00000000-0000-0000-9999'); }""", timeout=8000))

    # The keyboard's focus, further down the page.
    link = page.locator(f'[data-key="run:{SHIP}"] .home-name')
    link.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    link.evaluate("n => { n.scrollIntoView({block: 'center'}); window.__f = n; }")
    y = top(link)
    patched(page, lambda body: None)  # the three needs go away again, above the focus
    poll_now(page)
    page.wait_for_function("() => document.querySelectorAll('[data-key^=\"paused:00000000-0000-0000-9999\"]:not([data-gone])').length === 0")
    expect(page.locator(f'[data-key="run:{SHIP}"]')).to_contain_text("Working on Build")
    check("a refresh keeps the focus on the same element",
          page.evaluate("document.activeElement === window.__f && window.__f.isConnected"))
    check("and in the same place on the screen", abs(top(link) - y) < 1, f"{y} {top(link)}")
    page.evaluate("document.activeElement.blur()")
    page.wait_for_function("() => document.querySelectorAll('[data-gone]').length === 0", timeout=8000)

    # Only reading, further down: what is added above must not push the text away.
    page.locator("#home-recent-h").evaluate("n => n.scrollIntoView({block: 'start'})")
    row = page.locator("#home-recent-list li").nth(1)
    y = top(row)
    patched(page, more)
    poll_now(page)
    expect(page.locator('[data-key^="paused:00000000-0000-0000-9999"]')).to_have_count(3)
    check("needs added above do not move what is being read", abs(top(row) - y) < 2, f"{y} {top(row)}")
    patched(page, lambda body: None)
    poll_now(page)
    expect(page.locator('[data-key^="paused:00000000-0000-0000-9999"]')).to_have_count(0)

    # Answers that arrive in the wrong order.
    late = page.evaluate("""async () => {
        const real = window.api, waiting = [];
        window.api = () => new Promise(done => waiting.push(done));
        homeLoad(HOME, '/api/overview', 'overview'); homeLoad(HOME, '/api/overview', 'overview');
        window.api = real;
        const base = HOME.overview;
        waiting[1]({...base, mark: 'new'}); waiting[0]({...base, mark: 'old'});
        await new Promise(r => setTimeout(r, 50));
        return HOME.overview.mark; }""")
    check("a late answer never undoes a newer one", late == "new", str(late))

    # A need that ends while the pointer is on it.
    page.evaluate("window.scrollTo(0, 0)")
    button.hover()
    patched(page, lambda body: body["attention"]["crashed"].update(items=[], total=0))
    poll_now(page)
    expect(page.locator(f'[data-key="crashed:{CRASHED}"]')).to_contain_text("no longer waiting for you")
    check("a need that is over stays and says so while the pointer is on it",
          page.evaluate("document.querySelector('a.btn:hover') !== null"))
    page.mouse.move(5, 400)
    expect(page.locator(f'[data-key="crashed:{CRASHED}"]')).to_have_count(0, timeout=8000)

    # The server goes away: the page stays, with its age.
    page.route("**/api/overview", lambda route: route.fulfill(
        status=500, json={"error": {"code": "unavailable", "message": "the disk is full"}}))
    poll_now(page)
    old = page.locator('#home-sub [data-home-error="overview"]')
    expect(old).to_contain_text("This is how it was at")
    check("a lost read keeps the page and says how old it is",
          "the disk is full" in old.inner_text() and page.locator("#home-running-list .flight").count() == 3)
    page.unroute("**/api/overview")
    old.locator("button").click()
    expect(old).to_have_count(0, timeout=10_000)
    close(page)


def login_and_resume(browser):
    posts = []
    login = {"login_id": "l-1", "runtime_id": "codex", "action": "login", "command": "codex login", "version": 1,
             "state": "running", "done": False, "awaiting_input": False, "output": "Open the page", "codes": ["AB-12"],
             "links": ["https://example.com/sign-in"], "error": None, "login_check": None, "finished_at": None}

    def answer_login(route):
        if route.request.method == "POST":
            posts.append((route.request.url, route.request.post_data_json))
        route.fulfill(json=login)

    def connections(route):  # as if the vendor's program were on this machine
        response = route.fetch()
        body = response.json()
        for card in body["connections"]:
            if card["id"] == "codex":
                card["can_log_in"] = True
        route.fulfill(response=response, json=body)

    def answer_resume(route):
        posts.append((route.request.url, route.request.post_data_json))
        route.fulfill(status=409, json={"error": {"code": "flow.already_running", "message": "it runs already"}})

    def starter(route):
        response = route.fetch()
        body = response.json()
        body["capabilities"]["starter_start"] = True
        route.fulfill(response=response, json=body)

    def owned(body):
        for row in body["attention"]["paused"]["items"]:
            if row["session_id"] == DEADLINE:
                row["dashboard_operation"] = "op-1"
                row["resume_check"] = {"available": True, "code": None, "message": None}

    def before(page):
        page.route(re.compile(r".*/api/runtimes/codex/login.*"), answer_login)
        page.route("**/api/connections", connections)
        page.route("**/api/scenarios/resume", answer_resume)
        page.route(re.compile(r".*/api/health$"), starter)
        patched(page, owned)

    page = open_home(browser, before=before)
    row = page.locator('[data-key="harness:codex"]')
    check("a logged-out harness names the roles that use it",
          "Codex is logged out" in row.inner_text() and "Reviewer and tester use it." in row.inner_text(), row.inner_text())
    row.locator("button[data-home-login]").click()
    expect(page.locator("#login-dialog")).to_contain_text("AB-12", timeout=10_000)
    check("Log in opens the shared login over Home", posts[0][0].endswith("/api/runtimes/codex/login")
          and posts[0][1] == {"action": "login"}, str(posts[:1]))
    login.update(done=True, state="succeeded", version=2, finished_at=1.0, login_check={"state": "authenticated"})
    expect(page.locator("#login-dialog")).to_have_attribute("data-phase", "done", timeout=10_000)
    page.click('[data-login-act="done"]')
    expect(row.locator("button[data-home-login]")).to_be_focused()

    resume = page.locator(f'button[data-resume-flow="{DEADLINE}"]')
    resume.click()
    expect(page.locator(f'[data-key="paused:{DEADLINE}"] .resume-result')).not_to_be_empty(timeout=10_000)
    sent = [body for url, body in posts if url.endswith("/api/scenarios/resume")]
    check("Resume asks the gateway once, with its own operation id",
          len(sent) == 1 and sent[0]["session_id"] == DEADLINE and sent[0]["operation_id"], str(sent))
    poll_now(page)
    page.wait_for_timeout(500)
    check("a refusal stays readable after a refresh",
          "it runs already" in page.locator(f'[data-key="paused:{DEADLINE}"]').inner_text())
    page.screenshot(path=str(SHOTS / "home-login-1440.png"), full_page=True)
    close(page)


def read_only(browser):
    page = open_home(browser, RO_BASE)
    text = page.inner_text("#home-attention")
    check("read-only: no button that would be refused",
          page.locator("#home-root button:not([data-copy])").count() == 0)
    check("read-only: each need says what to do instead",
          "Start it without --read-only to answer" in text and "codex login" in text
          and f"garuda flow resume {DEADLINE}" in text, text)
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(300)
    check("no sideways scroll at 390", page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
    order = [page.locator(s).evaluate("n => n.getBoundingClientRect().top") for s in
             ("#home-lead", "#home-attention", "#home-running", "#home-facts", "#home-recent")]
    check("phone order: sentence, needs, working, today, finished", order == sorted(order), str(order))
    close(page)


def answer_by_mouse(browser):
    """The server drops an answered request at once; nothing may slide under the pointer."""
    sent = []

    def answered(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"recorded": True})

    def inbox(route):
        response = route.fetch()
        body = response.json()
        if sent:
            for key, value in body.items():
                body[key] = [] if isinstance(value, list) else value
        route.fulfill(response=response, json=body)

    def before(page):
        page.route(re.compile(r".*/api/sessions/[^/]+/approvals/.*"), answered)
        page.route("**/api/inbox", inbox)

    page = open_home(browser, before=before)
    card = page.locator(".home-approval")
    box = card.locator('button[data-act="deny"]').bounding_box()
    card.locator('button[data-act="deny"]').click()
    expect(card).to_contain_text("You denied it", timeout=10_000)
    page.wait_for_timeout(1500)
    check("an answered card stays a moment, so no other control slides under the pointer",
          card.count() == 1 and not page.evaluate("([x, y]) => !!document.elementFromPoint(x, y).closest('button, a')",
                                                  [box["x"] + 5, box["y"] + 5]) and sent[0]["allow"] is False, str(sent))
    expect(card).to_have_count(0, timeout=12_000)
    check("then it goes, answered once", len(sent) == 1)
    close(page)


def answer(browser):
    """Last: it answers the one real request."""
    posts = []
    page = open_home(browser, before=lambda p: p.on("request", lambda r: posts.append((r.url, r.post_data_json))
                                                    if r.method == "POST" else None))
    card = page.locator(".home-approval")
    check("the card names the flow, the step and the command",
          "check-the-docs, step Check" in card.inner_text() and "npm publish --dry-run" in card.locator("pre").inner_text(),
          card.inner_text())
    digest = card.get_attribute("data-digest")
    allow = card.locator('button[data-act="allow"]')
    box = allow.bounding_box()
    y = top(card)
    allow.focus()
    page.keyboard.press("Enter")
    expect(card).to_contain_text("You allowed it", timeout=10_000)
    page.keyboard.press("Enter")  # a second press must not reach anything
    check("one answer, bound to the digest on the card", len(posts) == 1 and posts[0][1] == {"allow": True, "digest": digest},
          str(posts))
    recorded = json.loads((SESSIONS / CHECK_STEP / "approvals" / "a1.answer.json").read_text())
    check("the run's own channel holds the answer",
          recorded["allow"] is True and recorded["request_digest"] == digest, str(recorded))
    check("the card stays where it was, with the focus on it", abs(top(card) - y) < 1
          and page.evaluate("document.activeElement.classList.contains('home-approval')"))
    under = page.evaluate("([x, y]) => !!document.elementFromPoint(x, y).closest('button, a')",
                          [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
    check("no other control is where Allow was", not under)
    expect(page.locator("#home-lead")).to_contain_text("3 things need you")
    close(page)


def main():
    with sync_playwright() as p:
        browser = launch(p)
        for part in (first_screen, flights_and_today, updates_hold_still, login_and_resume, read_only, answer_by_mouse, answer):
            print(f"--- {part.__name__}")
            part(browser)
        browser.close()
    unexpected = [e for e in errors if not re.search(r"status of (409|500)", e)]
    check("no console errors", not unexpected, json.dumps(unexpected[:5]))
    if problems:
        print("PROBLEMS:", *problems, sep="\n  ")
        raise SystemExit(1)
    print("home ok")


if __name__ == "__main__":
    main()
