"""Drive Connections in Chrome: log in and out of every kind of tool, like a first-time user.

The dashboard under test finds only the stand-in vendor CLIs of ``seed_connections.py``, so no
real login or logout can run. Asserts what only a browser can get wrong: each card's state and
buttons, the confirmation with the running flow named, the link, code, menu and field of the
sign-in window, that an ending never claims more than the check says, that typing and focus
survive the poll, Escape and leaving, the read-only explanation, and that nothing overflows a
phone. Fails on any console error or page error.
"""

import json
import os
import tempfile
from pathlib import Path

from browser_support import launch
from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8895/")
RO_BASE = os.environ["GARUDA_CHECK_RO_BASE"]
HOME = Path(os.environ["GARUDA_CHECK_CLI_HOME"])
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))

problems: list[str] = []


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail}")
    if not cond:
        problems.append(label)


def card(page, rid):
    return page.locator(f'[data-conn="{rid}"]')


def state(page, rid, expected):
    expect(card(page, rid)).to_have_attribute("data-conn-state", expected, timeout=20000)


def act(page, rid, action):
    card(page, rid).locator(f'[data-conn-act="{action}"]').click()


def ended(page):
    expect(page.locator("#login-dialog")).to_have_attribute("data-phase", "done", timeout=20000)
    return page.inner_text("#login-dialog")


def done(page):
    page.click('[data-login-act="done"]')
    expect(page.locator("#login-dialog")).not_to_be_visible()


with sync_playwright() as p:
    browser = launch(p)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE.rstrip("/"))
    page = context.new_page()
    page.on("console", lambda m: m.type in ("error", "warning") and "409" not in m.text
            and problems.append(f"console.{m.type}: {m.text}"))
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.goto(f"{BASE}#t={TOKEN}", wait_until="networkidle")
    page.goto(f"{BASE}#/connections", wait_until="networkidle")

    # --- the page: nothing is claimed before a check, then the truth ---------------------------
    state(page, "claude", "unknown")
    check("opening the page checks nothing", "Not checked yet" in card(page, "claude").inner_text())
    page.click("#conn-check")
    for rid, expected in {"claude": "ready", "codex": "ready", "opencode": "signed_out", "cursor": "signed_out",
                          "omp": "unknown", "goose": "unknown", "pi": "not_installed"}.items():
        state(page, rid, expected)
    check("headline names who needs a login", page.inner_text("h1") == "2 of 6 are logged in.\nOpenCode needs a login.",
          page.inner_text("h1"))
    for rid in ("claude", "codex"):
        check(f"{rid}: log out and switch account", card(page, rid).locator("[data-conn-act]").evaluate_all(
            "all => all.map(b => b.dataset.connAct)") == ["logout", "switch"])
    check("low limit drawn low", card(page, "codex").locator(".fig-low").count() == 1
          and "18% left" in card(page, "codex").inner_text())
    card(page, "goose").locator("summary", has_text="How to log out").click()
    check("no logout command: the vendor's own way, with Copy",
          "goose configure" in card(page, "goose").inner_text()
          and card(page, "goose").locator('[data-copy-value="goose configure"]').last.is_visible())
    card(page, "pi").locator("summary").first.click()
    check("not installed: the install step", "npm install -g pi-acp" in card(page, "pi").inner_text())
    page.screenshot(path=str(SHOTS / "connections.png"), full_page=True)

    # --- log out while a flow uses it: the question names it, and no is no ------------------------
    act(page, "claude", "logout")
    asks = page.locator("#login-dialog")
    expect(asks).to_have_attribute("data-phase", "confirm")
    text = asks.inner_text()
    check("logout asks first and names what stops", all(part in text for part in (
        "Log out of Claude Code?", "The flow pair uses it", "planner, reviewer", "terminal is signed out too")), text)
    page.keyboard.press("Escape")
    expect(asks).not_to_be_visible()
    check("no is no", (HOME / "claude-in").exists())

    act(page, "claude", "logout")
    page.click('[data-login-act="logout"]')
    check("logged out", "Logged out of Claude Code" in ended(page))
    done(page)
    state(page, "claude", "signed_out")

    # --- log in: link, field, masked answer -----------------------------------------------------------
    act(page, "claude", "login")
    link = page.locator("#login-open")
    expect(link).to_have_attribute("href", "https://claude.example.test/oauth/authorize?code=true", timeout=15000)
    check("link opens a new tab safely", link.get_attribute("rel") == "noopener noreferrer"
          and link.get_attribute("target") == "_blank")
    field = page.locator("#login-text")
    expect(field).to_be_focused(timeout=15000)
    page.keyboard.type("demo-")
    page.wait_for_timeout(1800)  # two polls: the field, its text and the focus stay
    expect(field).to_be_focused()
    page.keyboard.type("ok")
    check("typing survives the poll", field.input_value() == "demo-ok", field.input_value())
    page.screenshot(path=str(SHOTS / "login-code-field.png"))
    page.keyboard.press("Enter")
    check("logged in", "Logged in to Claude Code" in ended(page))
    check("the answer is masked", "demo-ok" not in page.text_content("#login-output"))
    done(page)
    state(page, "claude", "ready")

    # --- switch account, by device code ------------------------------------------------------------------
    act(page, "codex", "switch")
    page.click('[data-login-act="logout"]')
    page.locator('[data-login-act="device"]').click(timeout=20000)
    expect(page.locator("#login-code")).to_have_text("Q7RT-9KDMP", timeout=20000)
    page.locator('[data-copy-value="Q7RT-9KDMP"]').click()
    expect(page.locator('[data-copy-value="Q7RT-9KDMP"]')).to_have_text("Copied")
    check("code copied", page.evaluate("navigator.clipboard.readText()") == "Q7RT-9KDMP")
    page.screenshot(path=str(SHOTS / "login-device-code.png"))
    page.keyboard.press("Escape")
    expect(page.locator("#login-cancel")).to_be_focused()
    check("Escape does not stop a sign-in", page.locator("#login-dialog").is_visible())
    (HOME / "codex-code-entered").touch()
    check("noticed by itself", "Logged in to Codex" in ended(page))
    done(page)
    state(page, "codex", "ready")

    # --- a logout that changed nothing never reads as logged out --------------------------------------------
    (HOME / "codex-stuck").touch()
    act(page, "codex", "logout")
    page.click('[data-login-act="logout"]')
    text = ended(page)
    check("still logged in", "Still logged in" in text and "Logged out" not in text, text)
    done(page)
    state(page, "codex", "ready")
    (HOME / "codex-stuck").unlink()

    # --- menus are buttons; a key is never taken; cancel ----------------------------------------------------------
    act(page, "opencode", "login")
    page.locator('[data-login-choose="OpenAI"]').click(timeout=20000)
    page.locator('[data-login-choose="API key"]').click(timeout=20000)
    expect(page.locator("#login-prompt")).to_contain_text("does not take keys", timeout=20000)
    check("no field for a key", page.locator("#login-dialog input").count() == 0)
    page.click("#login-cancel")
    check("cancelled says what is true", "You are logged out of OpenCode" in ended(page))
    page.click('[data-login-act="again"]')
    page.locator('[data-login-choose="GitHub Copilot"]').click(timeout=20000)
    page.locator('[data-login-choose="Sign in with an account"]').click(timeout=20000)
    check("menu login", "Logged in to OpenCode" in ended(page))
    done(page)
    state(page, "opencode", "ready")

    # --- no check: unknown both ways; a failure in the tool's words ----------------------------------------------------
    act(page, "omp", "logout")
    page.click('[data-login-act="logout"]')
    page.locator('[data-login-choose="Anthropic"]').click(timeout=20000)
    check("no check: unknown", "the card says unknown" in ended(page))
    done(page)
    state(page, "omp", "unknown")
    act(page, "cursor", "login")
    check("failure in the tool's words", "connection refused" in ended(page))
    done(page)

    # --- leaving stops the command ------------------------------------------------------------------------------------------
    act(page, "claude", "switch")
    page.click('[data-login-act="logout"]')
    expect(page.locator("#login-text")).to_be_visible(timeout=20000)
    page.evaluate("location.hash = '#/usage'")
    expect(page.locator("#login-dialog")).not_to_be_visible()
    left = {}
    for _ in range(50):
        left = json.loads(page.evaluate(
            """async () => (await fetch('/api/runtimes/claude/login',
                {headers: {'X-Garuda-Token': sessionStorage.getItem('garuda_token')}})).text()"""))
        if left.get("done"):
            break
        page.wait_for_timeout(200)
    check("leaving the page cancels the command", left.get("state") == "cancelled", str(left)[:200])

    # --- a phone, and read-only ------------------------------------------------------------------------------------------------
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{BASE}#/connections", wait_until="networkidle")
    state(page, "claude", "signed_out")
    check("nothing overflows a phone", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    page.goto(f"{RO_BASE}#t={TOKEN}", wait_until="networkidle")
    page.goto(f"{RO_BASE}#/connections", wait_until="networkidle")
    expect(page.locator("#conn-readonly")).to_contain_text("garuda web")
    card(page, "claude").locator("[data-conn-act]").first.click()
    expect(page.locator("#login-dialog")).to_have_attribute("data-phase", "readonly")
    check("read-only says how to change that", "without --read-only" in page.inner_text("#login-dialog"))
    browser.close()

print()
if problems:
    print("FAILED:")
    for problem in problems:
        print(f"  - {problem}")
    raise SystemExit(1)
print("connections checks passed.")
