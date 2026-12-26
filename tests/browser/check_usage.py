"""The Usage page over different kinds of use (#1272), in a real browser.

Totals, the model split and the limits fit one 1440x900 screen; the lead figure is one most
sessions reported; unknown and partial figures say so; the chart reads by keyboard; nothing
scrolls sideways at 390 px; opening the page only reads.
"""

import json
import os
import tempfile
from pathlib import Path

from browser_support import launch, open_usage_details
from playwright.sync_api import sync_playwright

BASES = json.loads(os.environ["GARUDA_CHECK_USAGE"])
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
LEADS = {"native": "tokens", "claude": "tokens", "unmetered": "reported", "mixed": "tokens",
         "codex": "sessions"}
problems: list[str] = []


def check(label, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + label + ("" if ok else f"  [{detail}]"))
    if not ok:
        problems.append(label)


def text(page, selector):
    return page.locator(selector).inner_text()


def open_page(browser, name, width, height, scheme="light", query=""):
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                  reduced_motion="reduce")
    page = context.new_page()
    page.on("console", lambda m: problems.append(f"{name} console.{m.type}: {m.text}")
            if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: problems.append(f"{name} pageerror: {e}"))
    page.on("request", lambda r: problems.append(f"{name}: the page sent {r.method} {r.url}")
            if r.method != "GET" else None)
    page.goto(f"{BASES[name]}#t={TOKEN}", wait_until="load")
    page.wait_for_function("() => location.hash === '#/'")
    page.goto(f"{BASES[name]}#/usage{query}", wait_until="load")
    page.wait_for_selector("#usage-history dl, #usage-blank")
    return page


with sync_playwright() as p:
    browser = launch(p)
    for name, lead in LEADS.items():
        for scheme in ("light", "dark"):
            page = open_page(browser, name, 1440, 900, scheme)
            page.screenshot(path=str(SHOTS / f"usage-{name}-{scheme}.png"))
            check(f"{name}: the lead figure is {lead}",
                  page.locator("#usage-lead").get_attribute("data-lead") == lead, text(page, ".usage-top"))
            bottoms = page.evaluate("""() => ['#usage-lead', '#usage-split', '#usage-key', '#usage-limits', '#usage-chart']
                .map(s => Math.round(document.querySelector(s).getBoundingClientRect().bottom))""")
            check(f"{name}: totals, split and limits fit a 1440x900 screen", max(bottoms) <= 900, str(bottoms))
            page.context.close()
        page = open_page(browser, name, 390, 844)
        open_usage_details(page)
        check(f"{name}: no sideways scroll at 390 px, Details open",
              page.evaluate("document.documentElement.scrollWidth") <= 390)
        page.context.close()

    page = open_page(browser, "native", 1440, 900)
    check("an unpriced native cost reads unknown", text(page, "#fact-metered dd[data-unknown]") == "unknown",
          text(page, "#fact-metered"))
    check("native use has a speed and no reported cost", "/s" in text(page, "#fact-speed")
          and page.locator("#fact-reported").count() == 0)
    page.context.close()

    page = open_page(browser, "claude", 1440, 900)
    check("Claude-only use shows its reported cost and no metered one or speed",
          "$" in text(page, "#fact-reported") and "Claude Code" in text(page, "#fact-reported")
          and page.locator("#fact-metered, #fact-speed").count() == 0, text(page, "#usage-facts"))
    row = text(page, '.usage-limit[data-harness="claude"]')
    check("a harness without a percentage shows its status and reset time",
          "Available" in row and "resets" in row and "%" not in row, row)
    page.context.close()

    page = open_page(browser, "unmetered", 1440, 900)
    check("tokens few sessions reported are a side figure that says so",
          "from 1 of" in text(page, "#fact-tokens"), text(page, "#fact-tokens"))
    page.context.close()

    page = open_page(browser, "mixed", 1440, 900)
    key = text(page, "#usage-key")
    check("13 metered models: five by name, the rest together, the unknown one apart",
          page.locator("#usage-key li").count() == 7 and "8 other models" in key
          and "gpt-codex not reported" in key, key)
    check("the lead says what it leaves out", "Not complete" in text(page, "#usage-lead-note"))
    check("the two costs stay apart", page.locator("#fact-metered").count() == 1
          and page.locator("#fact-reported").count() == 1)
    limit = text(page, '.usage-limit[data-harness="codex"]')
    check("limits show what is left and when they were read", "18% left of 5 hours" in limit
          and "81% left of 7 days" in limit and "read 3m ago" in limit, limit)
    page.focus("#usage-plot")
    first = text(page, "#usage-read")
    page.keyboard.press("ArrowLeft")
    check("the arrow keys read the chart", first.startswith("Today: ") and "tokens" in first
          and text(page, "#usage-read") != first, first)
    page.focus('a[data-range="30d"]')
    open_usage_details(page)
    page.focus('a[data-range="30d"]')
    page.keyboard.press("Enter")
    page.wait_for_selector('#usage-root:not([aria-busy]) a[data-range="30d"][aria-current]')
    check("another period keeps the focus and Details open",
          page.evaluate("document.activeElement.dataset.range") == "30d"
          and page.locator("#usage-details[open]").count() == 1)
    check("Details holds every model", page.locator("#model-table tbody tr").count() == 14,
          str(page.locator("#model-table tbody tr").count()))
    page.context.close()

    page = open_page(browser, "codex", 1440, 900)
    check("neither tokens nor cost is ever 0", text(page, "#fact-tokens dd[data-unknown]") == "unknown"
          and text(page, "#fact-reported dd[data-unknown]") == "unknown", text(page, "#usage-facts"))
    page.context.close()

    page = open_page(browser, "quiet", 1440, 900)
    check("a quiet week says so and keeps the all-time figures", "Nothing ran in the last 7 days." in
          text(page, ".usage-top") and "Busiest day" in text(page, "#usage-history")
          and page.locator("#usage-lead").count() == 0)
    page.context.close()

    page = open_page(browser, "empty", 390, 844)
    check("an empty ledger offers the next step", page.locator("#usage-blank a.btn-primary").count() == 1
          and "0" not in text(page, "#usage-blank h2"))
    page.context.close()
    browser.close()

if problems:
    print("PROBLEMS:", *problems, sep="\n  ")
    raise SystemExit(1)
print("usage page ok")
