"""Drive Start in Chrome: from a fresh install to a command (or a started flow), without the docs.

The dashboard begins with stand-in vendor CLIs (``seed_connections.py --fresh``) and no
``garuda.yaml``. The check copies the command the page shows, runs that exact command with the
real ``garuda init``, and goes on in the page. Asserts what only a browser can get wrong: that
every choice that is not ready has a next step and no way to start, that the copied command is
the shown one with the task quoted, that a login from here updates the panel and keeps what was
typed, and that a start sends exactly the preview it just read, once. This host may be unable to
start work, so the start itself is answered by the check; ``check_owned_starts`` runs real ones.
"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from browser_support import launch
from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8895/")
RO_BASE = os.environ["GARUDA_CHECK_RO_BASE"]
HOME = Path(os.environ["GARUDA_CHECK_CLI_HOME"])
SETTINGS = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
TASK = "Fix the user's \"name\" field; keep $HOME as it is"

problems: list[str] = []
expected = {"on": False}


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail if not cond else ''}")
    if not cond:
        problems.append(label)


def clipboard(page):
    return page.evaluate("navigator.clipboard.readText()")


def run_garuda(command):
    """The copied command, run as the user would; ``--yes`` is the answer to its question."""
    words = shlex.split(command)
    assert words[0] == "garuda", command
    env = {**os.environ, "HOME": str(HOME), "PATH": os.environ["GARUDA_CHECK_CLI_PATH"]}
    done = subprocess.run([sys.executable, "-m", "garuda.interfaces.main", *words[1:], "--yes"],
                          env=env, capture_output=True, text=True, timeout=60, cwd=str(HOME))
    check(f"`{command}` works", done.returncode == 0, done.stdout[-400:] + done.stderr[-400:])


def pick(page, key):
    page.evaluate("() => document.querySelectorAll('.start-later').forEach(d => { d.open = true; })")
    page.locator(f'[data-pick="{key}"]').click()
    expect(page.locator(f'[data-pick="{key}"] input')).to_be_checked()


with sync_playwright() as p:
    browser = launch(p)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    for origin in (BASE, RO_BASE):
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin.rstrip("/"))
    page = context.new_page()
    page.on("console", lambda m: m.type in ("error", "warning")
            and not (expected["on"] and "Failed to load resource" in m.text)
            and problems.append(f"console.{m.type}: {m.text}"))
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.goto(f"{BASE}#t={TOKEN}", wait_until="networkidle")

    # --- a fresh install: two things to do, one command -------------------------------------------
    page.click('.place[data-place="start"]')
    page.wait_for_selector("#start-setup")
    check("no roles: nothing pretends to be ready", page.locator(".pick").count() == 0)
    check("it leads to Connections", page.locator('#start-setup a[href="#/connections"]').is_visible())
    page.screenshot(path=str(SHOTS / "start-fresh.png"), full_page=True)
    page.click("#start-again")
    expect(page.locator("#toast")).to_contain_text("no roles yet")
    page.click('[data-copy-value="garuda init --flows pair"]')
    expect(page.locator('[data-copy-value="garuda init --flows pair"]')).to_have_text("Copied")
    run_garuda(clipboard(page))
    page.click("#start-again")
    page.wait_for_selector(".pick")

    # --- every choice: ready, or a next step and no way to start ------------------------------------
    keys = page.locator(".pick").evaluate_all("all => all.map(n => n.dataset.pick)")
    ready = page.locator('[role="radiogroup"] > .picks .pick').evaluate_all("all => all.map(n => n.dataset.pick)")
    check("flows, one agent and a question are offered", {"one", "ask"} <= set(keys) and any(k.startswith("flow:") for k in keys), str(keys))
    check("something is ready after `garuda init`", {"flow:pair", "one"} <= set(ready), str(ready))
    for key in keys:
        if key == "chat":
            continue
        pick(page, key)
        needs, go = page.locator("#start-needs"), page.locator("#start-go")
        if key in ready:
            check(f"{key}: ready, so no setup shown", needs.count() == 0)
            continue
        check(f"{key}: not ready, with a next step", go.is_disabled() and needs.locator(
            "[data-copy-value], code, a").count() > 0, page.inner_text("#start-panel"))
    pick(page, "flow:research")
    check("missing roles give the command that writes them",
          page.locator('#start-needs [data-copy-value="garuda init --flows research"]').is_visible())
    page.screenshot(path=str(SHOTS / "start-needs.png"), full_page=True)

    # --- the command: refused without a task, then exactly what is shown -----------------------------
    pick(page, "flow:pair")
    page.click("#start-go")
    expect(page.locator("#start-task")).to_be_focused()
    check("no task: says so at the field", "Say what should get done" in page.inner_text(".field-error"))
    page.fill("#start-task", TASK)
    check("typing clears it", page.locator(".field-error").count() == 0)
    shown = page.text_content("#start-command")
    words = shlex.split(shown)
    check("the command carries the task as one word",
          words[:4] == ["garuda", "flow", "run", "pair"] and words[words.index("--task") + 1] == TASK, shown)
    if "Copy command" in page.inner_text("#start-go"):
        page.click("#start-go")
        expect(page.locator("#toast")).to_contain_text("Command copied")
        check("the copied command is the shown one", clipboard(page) == shown, clipboard(page))
    page.reload(wait_until="networkidle")
    page.wait_for_selector(".pick")
    check("a reload keeps the task and the choice", page.input_value("#start-task") == TASK
          and page.locator('[data-pick="flow:pair"] input').is_checked())
    page.locator('[data-pick="flow:pair"] input').focus()
    before = page.evaluate("document.querySelector('.pick input:checked').value")
    page.keyboard.press("ArrowDown")
    after = page.evaluate("document.querySelector('.pick input:checked').value")
    check("arrow keys choose, and the panel follows", after != before
          and page.inner_text(f'[data-pick="{after}"] b') == page.inner_text("#start-panel h2"), after)

    # --- leaving while it reads: a late answer never draws over the next page ------------------------------
    held = []
    page.route("**/api/scenarios/preview", lambda route: held.append(route))
    page.reload(wait_until="load")
    for _ in range(50):
        if held:
            break
        page.wait_for_timeout(100)
    page.evaluate("location.hash = '#/usage'")
    page.wait_for_timeout(300)
    for route in held:
        route.continue_()
    page.unroute("**/api/scenarios/preview")
    page.wait_for_timeout(700)
    check("a late answer does not draw over the next page", bool(held) and page.locator("#start-form").count() == 0)
    page.goto(f"{BASE}#/start?flow=pair", wait_until="networkidle")
    page.wait_for_selector(".pick")

    # --- a logged-out tool: log in here, and carry on -----------------------------------------------------
    (HOME / "claude-in").unlink()
    pick(page, "flow:pair")
    page.click("#start-logins")
    login = page.locator('[data-role="reviewer"] [data-start-login="claude"]')
    expect(login).to_be_visible(timeout=20000)
    check("a logged-out tool stops it and says so", page.locator("#start-go").is_disabled()
          and "Log in to Claude Code first." in page.inner_text("#start-why"))
    page.screenshot(path=str(SHOTS / "start-login.png"), full_page=True)
    login.click()
    expect(page.locator("#login-text")).to_be_focused(timeout=20000)
    page.keyboard.type("demo-ok")
    page.keyboard.press("Enter")
    expect(page.locator("#login-dialog")).to_have_attribute("data-phase", "done", timeout=20000)
    page.click('[data-login-act="done"]')
    expect(page.locator('[data-role="reviewer"] [data-state="completed"]')).to_have_text("Ready", timeout=20000)
    check("and it can go on, with the task still there",
          page.locator("#start-go").is_enabled() and page.input_value("#start-task") == TASK)

    # --- more options: the flow's own page has the task ------------------------------------------------------
    page.click("#start-details")
    page.wait_for_selector('#flow-form [data-field="goal"]')
    check("the details page has the task", page.input_value('#flow-form [data-field="goal"]') == TASK)
    page.go_back()
    page.wait_for_selector(".pick")

    # --- starting: this check stands in for a host that can ---------------------------------------------------
    previews, starts = [], []

    def flows(route):
        response = route.fetch()
        body = response.json()
        body["host"]["start_available"] = True
        for row in body["flows"]:
            row["start"] = {"supported": True, "reasons": []}
        route.fulfill(response=response, body=json.dumps(body))

    def preview(route):
        response = route.fetch()
        body = response.json()
        if route.request.post_data_json["starter_id"] == "run-flow":
            body["authority"] = {**body["authority"], "can_start": True, "diagnostics": []}
            previews.append(body)
        route.fulfill(response=response, body=json.dumps(body))

    def start(route):
        starts.append(route.request.post_data_json)
        if len(starts) == 1:
            route.abort("connectionreset")  # the answer is lost: the run may have been admitted
        elif len(starts) == 2:
            route.fulfill(status=409, content_type="application/json",
                          body='{"error": {"code": "starter.preview_changed", "message": "starter.preview_changed: x"}}')
        else:
            route.fulfill(status=202, content_type="application/json", body=json.dumps(
                {"operation_id": starts[-1]["operation_id"], "status": "running", "session_id": "20000000-0000-4000-8000-000000000001"}))

    page.route("**/api/flows?**", flows)
    page.route("**/api/scenarios/preview", preview)
    page.route("**/api/scenarios/start", start)
    page.goto(f"{BASE}#/start?flow=pair", wait_until="networkidle")
    page.reload(wait_until="networkidle")
    page.wait_for_selector("#start-go")
    check("a host that can start says Start", page.inner_text("#start-go") == "Start")
    page.screenshot(path=str(SHOTS / "start-ready.png"), full_page=True)
    expected["on"] = True
    page.click("#start-go")
    expect(page.locator("#start-result .notice")).to_be_visible(timeout=10000)
    page.wait_for_selector("#start-go:not([disabled])")
    page.click("#start-go")
    expect(page.locator("#start-result")).to_contain_text("Press Start again", timeout=20000)
    check("a changed file is said in plain words", True)
    page.wait_for_selector("#start-go:not([disabled])")
    page.dblclick("#start-go")
    page.wait_for_function("() => location.hash.indexOf('#/sessions/20000000-0000-4000-8000-000000000001?operation=') === 0", timeout=20000)
    last = starts[-1]
    check("one start per click", len(starts) == 3, str(len(starts)))
    check("a lost answer is retried as the same start", len({s["operation_id"] for s in starts}) == 1)
    check("it starts exactly the preview it read", last["preview_digest"] == previews[-1]["plan"]["digest"]
          and last["authority_digest"] == previews[-1]["authority"]["digest"]
          and last["inputs"] == {"flow": "pair", "goal": TASK}, str(last)[:300])
    page.unroute_all()
    page.evaluate("sessionStorage.removeItem('garuda_operations')")
    page.goto(f"{BASE}#/usage", wait_until="networkidle")
    expected["on"] = False
    page.goto(f"{BASE}#/start", wait_until="networkidle")
    page.wait_for_selector(".pick")
    check("the task is gone once it started", page.input_value("#start-task") == "")

    # --- a phone, dark, and read-only ------------------------------------------------------------------------------
    page.set_viewport_size({"width": 390, "height": 844})
    check("nothing overflows a phone", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{RO_BASE}#t={TOKEN}", wait_until="networkidle")
    page.goto(f"{RO_BASE}#/start?flow=pair", wait_until="networkidle")
    page.wait_for_selector("#start-go")
    check("read-only: copies, and says how to start from here", page.inner_text("#start-go") == "Copy command"
          and "without --read-only" in page.inner_text("#start-why"), page.inner_text("#start-panel"))

    # --- one tool for coder and reviewer: said, with what to do ----------------------------------------------------
    config = SETTINGS.with_name("garuda.yaml")
    good = config.read_text(encoding="utf-8")
    config.write_text(good.replace("harness: codex", "harness: claude"), encoding="utf-8")
    page.goto(f"{RO_BASE}#/usage", wait_until="networkidle")
    page.goto(f"{RO_BASE}#/start?flow=pair", wait_until="networkidle")
    page.wait_for_selector("#start-needs")
    needs = page.locator("#start-needs")
    check("a reviewer that is not independent has a next step", "would not be independent" in needs.inner_text()
          and needs.locator('a[href="#/connections"]').is_visible()
          and "garuda.yaml" in needs.inner_text(), needs.inner_text())

    # --- a broken settings file is said, never papered over --------------------------------------------------------
    config.write_text(good + "\nroles: [", encoding="utf-8")
    page.goto(f"{RO_BASE}#/usage", wait_until="networkidle")
    page.goto(f"{RO_BASE}#/start", wait_until="networkidle")
    expect(page.locator("#start-config-error, .blank[data-kind=error]").first).to_be_visible(timeout=10000)
    check("a broken settings file is said", "garuda.yaml" in page.inner_text("#view")
          and page.locator("#start-setup, .pick").count() == 0, page.inner_text("#view")[:300])
    page.screenshot(path=str(SHOTS / "start-broken-config.png"), full_page=True)
    config.write_text(good, encoding="utf-8")
    browser.close()

if problems:
    print("\nFAILED:\n  " + "\n  ".join(problems))
    raise SystemExit(1)
print("\nOK: Start leads from a fresh install to a command or a started flow.")
