"""Drive the Runtimes page's Log in in Chrome: the row button, the streamed panel, cancel.

The dashboard under test runs with a PATH of only a stub vendor CLI and the base system
(run_checks.py), so no real login command can be found, let alone run. Its ``stublogin``
runtime's manifest names ``garuda-stub-login login``, which prints a sign-in URL and a
device code, then asks for the code the browser would show.

Asserts what only a browser can get wrong: the button is on the row, the panel streams
the command's output with the URL as a link and the code with a Copy button, the input
line is enabled only once the command asks, a correct answer turns the row's login pill
authenticated, Cancel (and leaving the page) stops a login, and a read-only dashboard
disables the buttons. Fails on any console error or page error, like every other check.
"""

import json
import os
import tempfile
from pathlib import Path

from browser_support import launch
from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8895/")
RO_BASE = os.environ.get("GARUDA_CHECK_RO_BASE", "")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
STUB_URL = "http://127.0.0.1:9/stub-sign-in?user_code=GARU-DA42"

problems: list[str] = []


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail}")
    if not cond:
        problems.append(label)


def login_state(page, runtime_id):
    """The server's view of the runtime's login, read with the page's own token."""
    return page.evaluate(
        """async (rid) => {
          const r = await fetch('/api/runtimes/' + rid + '/login',
                                {headers: {'X-Garuda-Token': sessionStorage.getItem('garuda_token')}});
          return {status: r.status, body: await r.text()};
        }""", runtime_id)


with sync_playwright() as p:
    browser = launch(p)
    context = browser.new_context(viewport={"width": 1500, "height": 1200})
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE.rstrip("/"))
    page = context.new_page()
    page.on("console", lambda m: m.type in ("error", "warning")
            and problems.append(f"console.{m.type}: {m.text}"))
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))

    page.goto(f"{BASE}#t={TOKEN}", wait_until="networkidle")
    page.goto(f"{BASE}#/runtimes", wait_until="networkidle")
    page.wait_for_selector("#rt-table tbody tr", timeout=20000)

    row = page.locator("#rt-table tbody tr", has=page.locator('a[data-rt="stublogin"]'))
    login_button = row.locator('[data-rt-login="stublogin"][data-action="login"]')
    expect(login_button).to_be_visible()
    expect(login_button).to_be_enabled()
    check("logout offered where documented",
          row.locator('[data-rt-login="stublogin"][data-action="logout"]').count() == 1)
    # A harness with no documented login command shows its guidance, not a button.
    opencode = page.locator("#rt-table tbody tr", has=page.locator('a[data-rt="opencode"]'))
    check("no button without a documented command", opencode.locator("[data-rt-login]").count() == 0)
    check("guidance instead", "OpenCode" in (opencode.locator(".rt-login-guidance").text_content() or ""))
    claude = page.locator("#rt-table tbody tr", has=page.locator('a[data-rt="claude"]'))
    reason = claude.locator(".rt-unavailable-reason").text_content() or ""
    check("unavailable row names the missing adapter", reason == "adapter not found: claude-agent-acp",
          reason)
    row.scroll_into_view_if_needed()
    page.screenshot(path=str(SHOTS / "runtime-login-row.png"))

    # --- log in: streamed panel, link, code, input on request ---------------------------
    login_button.click()
    card = page.locator("#rt-login-card")
    expect(card).to_be_visible()
    expect(card.locator("code").first).to_have_text("garuda-stub-login login")
    link = page.locator("#rt-login-links a").first
    expect(link).to_have_attribute("href", STUB_URL, timeout=15000)
    check("link opens a new tab safely", link.get_attribute("rel") == "noopener noreferrer"
          and link.get_attribute("target") == "_blank")
    expect(page.locator("#rt-login-output a")).to_have_attribute("href", STUB_URL)
    expect(page.locator("#rt-login-codes .rt-code-value")).to_have_text("GARU-DA42")
    check("secret redacted in the stream",
          "stub-secret-token" not in (page.text_content("#rt-login-output") or ""))
    expect(page.locator("#rt-login-input")).to_be_enabled(timeout=15000)
    check("other rows wait while a login runs",
          page.locator('#rt-table [data-rt-login]:not([disabled])').count() == 0)
    page.locator("#rt-login-codes [data-copy-code]").click()
    expect(page.locator("#rt-login-codes [data-copy-code]")).to_have_text("Copied")
    check("code copied", page.evaluate("navigator.clipboard.readText()") == "GARU-DA42")
    page.screenshot(path=str(SHOTS / "runtime-login-panel.png"))

    page.fill("#rt-login-input", "stub-ok")
    page.keyboard.press("Enter")
    expect(page.locator("#rt-login-state [data-login-state]")).to_have_attribute(
        "data-login-state", "succeeded", timeout=20000)
    row = page.locator("#rt-table tbody tr", has=page.locator('a[data-rt="stublogin"]'))
    expect(row.locator("[data-login]")).to_have_attribute("data-login", "authenticated", timeout=15000)
    check("echoed answer masked", "stub-ok" not in (page.text_content("#rt-login-output") or ""))
    page.screenshot(path=str(SHOTS / "runtime-login-success.png"))
    page.click("#rt-login-dismiss")
    expect(page.locator("#rt-login-card")).to_have_count(0)

    # --- cancel ---------------------------------------------------------------------------
    page.locator('[data-rt-login="stublogin"][data-action="login"]').click()
    expect(page.locator("#rt-login-input")).to_be_enabled(timeout=15000)
    page.click("#rt-login-cancel")
    expect(page.locator("#rt-login-state [data-login-state]")).to_have_attribute(
        "data-login-state", "cancelled", timeout=20000)
    check("cancel says so", "cancelled from the dashboard" in (page.text_content("#rt-login-result") or ""))
    page.screenshot(path=str(SHOTS / "runtime-login-cancelled.png"))
    page.click("#rt-login-dismiss")

    # --- leaving the page stops the login ----------------------------------------------------
    page.locator('[data-rt-login="stublogin"][data-action="login"]').click()
    expect(page.locator("#rt-login-input")).to_be_enabled(timeout=15000)
    page.goto(f"{BASE}#/runs", wait_until="networkidle")
    state = {}
    for _ in range(50):
        answer = login_state(page, "stublogin")
        state = json.loads(answer["body"]) if answer["status"] == 200 else {}
        if state.get("done"):
            break
        page.wait_for_timeout(200)
    check("leaving the page cancels the login", state.get("state") == "cancelled", str(state)[:200])

    # --- read-only: the buttons are disabled -------------------------------------------------
    if RO_BASE:
        page.goto(f"{RO_BASE}#t={TOKEN}", wait_until="networkidle")
        page.goto(f"{RO_BASE}#/runtimes", wait_until="networkidle")
        page.wait_for_selector("#rt-table tbody tr", timeout=20000)
        buttons = page.locator("#rt-table [data-rt-login]")
        check("read-only disables Log in", buttons.count() > 0
              and page.locator("#rt-table [data-rt-login]:not([disabled])").count() == 0)

    browser.close()

print()
if problems:
    print("FAILED:")
    for problem in problems:
        print(f"  - {problem}")
    raise SystemExit(1)
print("runtime login checks passed.")
