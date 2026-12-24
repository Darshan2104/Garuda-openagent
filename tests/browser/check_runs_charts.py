"""Drive the Runs page's charts: hover, keyboard, click, filters and resize.

Seeded by seed_runs_charts.py (its manifest is GARUDA_CHECK_CHARTS_MANIFEST): thirty runs
over two days, with and without token counts, timed and untimed, priced and not, ending
every way a run can. Asserts:

* each bar chart has a y axis in its unit (tokens in k, durations in m, cost in $) and a
  missing run is a tick under the axis, counted in the legend, never a bar of height 0;
* hovering a run anywhere in its column shows one tooltip with its values first, then the
  task, agent, status and start time; the same run lights up in the other bar charts;
* a run that recorded no tokens says "not recorded" in its tooltip;
* clicking a bar opens that run; the keyboard reaches each plot, arrow keys step through
  the runs with the same tooltip (and the live region says it), Enter opens the run;
* the outcome bar counts how the runs ended; clicking a part filters the list to it;
* the filters re-render every chart over the same slice: an agent with no token counts
  and no priced run says why, rather than drawing empty axes;
* the charts redraw at their new width when the window resizes, and fit a phone.

Fails on any console error or page error.
"""

import json
import os
import tempfile
from pathlib import Path

from browser_support import NAV_TIMEOUT_MS, launch, settle
from playwright.sync_api import sync_playwright

BASE = os.environ.get("GARUDA_CHECK_BASE", "http://127.0.0.1:8897/")
TOKEN = os.environ.get("GARUDA_CHECK_TOKEN", "check-token")
SHOTS = Path(os.environ.get("GARUDA_CHECK_SHOTS", tempfile.mkdtemp(prefix="garuda-check-")))
MANIFEST = json.loads(Path(os.environ["GARUDA_CHECK_CHARTS_MANIFEST"]).read_text())
RUNS = {r["id"]: r for r in MANIFEST["runs"]}
PAD_L, PAD_R = 48, 8  # runs_charts.js RC_PAD_L / RC_PAD_R

problems: list[str] = []


def check(label, cond, detail=""):
    print(f"{label}: {'ok' if cond else 'FAIL'} {detail}")
    if not cond:
        problems.append(label)


def open_runs(page, query=""):
    page.goto(f"{BASE}#/runs{query}", wait_until="load")
    page.wait_for_selector("#charts .rc-card")
    settle(page, "() => { const b = document.getElementById('runs-body');"
                 " return !!b && !b.hasAttribute('aria-busy') && !!document.getElementById('charts'); }")


def plotted(page):
    return page.evaluate("() => document.getElementById('charts').__runsCharts.plotted.map(r => r.session_id)")


def hover(page, kind, index, y=60):
    """Move the pointer over run `index`'s column (not onto its bar) in the `kind` plot."""
    box = page.locator(f'.rc-plot[data-plot="{kind}"]').bounding_box()
    n = len(plotted(page))
    x = box["x"] + PAD_L + (box["width"] - PAD_L - PAD_R) / n * (index + 0.5)
    page.mouse.move(x, box["y"] + y)
    page.wait_for_timeout(150)
    return x, box["y"] + y


MEDIAN_CLEAR = """() => {
    const svg = document.querySelector('.rc-plot[data-plot="duration"] svg');
    const label = svg.querySelector('.rc-ref-text').getBBox();
    const hits = [...svg.querySelectorAll('.rc-mark')].map(m => m.getBBox()).filter(b =>
        b.x < label.x + label.width && label.x < b.x + b.width && b.y < label.y + label.height && label.y < b.y + b.height);
    return {hits: hits.length, place: svg.querySelector('.rc-ref-text').dataset.place,
            inside: label.x >= 0 && label.x + label.width <= svg.viewBox.baseVal.width && label.y >= 0};
}"""


def median_clear(page, label):
    """The median line's label overlaps no bar and stays inside the chart."""
    got = page.evaluate(MEDIAN_CLEAR)
    check(f"{label}: the median label sits clear of every bar", got["hits"] == 0 and got["inside"], str(got))


def tip(page, kind):
    found = page.locator(f'.rc-plot[data-plot="{kind}"] .rc-tip')
    return found.inner_text() if found.count() and found.is_visible() else ""


with sync_playwright() as p:
    browser = launch(p)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.set_default_navigation_timeout(NAV_TIMEOUT_MS)
    page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}")
            if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.goto(f"{BASE}#t={TOKEN}", wait_until="load")
    open_runs(page)

    # --- four charts; axes in units; missing runs drawn and counted ----------------------------
    kinds = page.eval_on_selector_all(".rc-card", "cards => cards.map(c => c.dataset.chart)")
    check("four charts: tokens, duration, cost, outcomes", kinds == ["tokens", "duration", "cost", "outcomes"], str(kinds))
    order = plotted(page)
    check("every loaded run is on the shared x axis", sorted(order) == sorted(RUNS), f"{len(order)}")
    no_tokens = [i for i, sid in enumerate(order) if RUNS[sid]["prompt"] is None and RUNS[sid]["kind"] != "total"]
    untimed = [i for i, sid in enumerate(order) if not RUNS[sid]["seconds"]]
    ticks = {k: page.eval_on_selector_all(f'.rc-plot[data-plot="{k}"] .rc-ytick', "n => n.map(t => t.textContent)")
             for k in ("tokens", "duration", "cost")}
    check("the tokens axis is compact (k)", any(t.endswith("k") for t in ticks["tokens"]), str(ticks["tokens"]))
    check("the duration axis is in time units", any(t.endswith("m") for t in ticks["duration"]), str(ticks["duration"]))
    check("the cost axis is in dollars", all(t.startswith("$") for t in ticks["cost"]), str(ticks["cost"]))
    missing = page.locator('.rc-plot[data-plot="tokens"] .rc-missing').count()
    check("a run with no token count is a tick under the axis", missing == len(no_tokens), f"{missing} vs {len(no_tokens)}")
    legend = page.locator('[data-chart="tokens"] .rc-legend').inner_text()
    check("the legend names both series and counts the missing runs",
          "prompt" in legend and "completion" in legend and f"not recorded ({len(no_tokens)})" in legend, legend)
    check("the duration chart counts its untimed runs",
          f"not timed ({len(untimed)})" in page.locator('[data-chart="duration"] .rc-legend').inner_text())
    check("the duration chart marks the median", "median" in page.locator('[data-plot="duration"] .rc-ref-text').text_content())
    median_clear(page, "at 1440 px")
    page.screenshot(path=str(SHOTS / "runs-charts-1440.png"), full_page=True)

    # --- hover: values first, then the run; the run lights up everywhere --------------------------
    target = next(i for i, sid in enumerate(order) if RUNS[sid]["kind"] == "local" and RUNS[sid]["outcome"] == "failed")
    run = RUNS[order[target]]
    hover(page, "tokens", target, y=20)  # high above a short bar: the column is the target
    text = tip(page, "tokens")
    total = run["prompt"] + run["completion"]
    check("hovering a run's column shows its tokens",
          f"{total:,}" in text and f"{run['prompt']:,}" in text and f"{run['completion']:,}" in text, text)
    check("the tooltip names the run, its agent and status",
          run["task"] in text and "build" in text and "failed" in text, text)
    check("values lead the tooltip", text.strip().startswith(f"{total:,}"), text[:40])
    lit = page.evaluate("i => ['duration', 'cost'].map(k => document.querySelector("
                        "`.rc-plot[data-plot=\"${k}\"] svg`).querySelector(`[data-i=\"${i}\"].is-active`) !== null)", target)
    check("the same run lights up in the other bar charts", all(lit), str(lit))
    check("only the hovered chart shows a tooltip", not tip(page, "duration") and not tip(page, "cost"))
    hover(page, "duration", target)
    check("its duration reads as a clock", "29m 45s" in tip(page, "duration"), tip(page, "duration"))
    hover(page, "cost", target)
    check("an unpriced run says why", "no price known for local/qwen3.5-4b" in tip(page, "cost"), tip(page, "cost"))
    hover(page, "tokens", no_tokens[0])
    check("a run with no tokens says not recorded", "not recorded" in tip(page, "tokens"), tip(page, "tokens"))
    page.screenshot(path=str(SHOTS / "runs-charts-hover.png"))
    page.mouse.move(2, 2)
    page.wait_for_timeout(150)
    check("leaving the plot hides the tooltip", not tip(page, "tokens"))

    # --- click opens the run -----------------------------------------------------------------------
    x, y = hover(page, "tokens", target)
    page.mouse.click(x, y)
    settle(page, "s => location.hash === '#/runs/' + s", order[target])
    check("clicking a run's bar opens it", page.evaluate("location.hash") == f"#/runs/{order[target]}",
          page.evaluate("location.hash"))

    # --- keyboard: one tab stop per plot, arrows, the live region, Enter --------------------------
    open_runs(page)
    page.locator("#f-agent").focus()
    stops = []
    for _ in range(4):
        page.keyboard.press("Tab")
        stops.append(page.evaluate("document.activeElement.getAttribute('data-plot') || document.activeElement.tagName"))
        if stops[-1] == "tokens":
            break
    check("Tab reaches the tokens plot", stops[-1] == "tokens", str(stops))
    n = len(order)
    check("keyboard focus shows the newest run's tooltip", RUNS[order[n - 1]]["task"] in tip(page, "tokens"),
          tip(page, "tokens")[:80])
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    page.wait_for_timeout(100)
    want = RUNS[order[n - 3]]["task"]
    check("arrow keys step through the runs", want in tip(page, "tokens"), tip(page, "tokens")[:80])
    live = page.locator('[data-chart="tokens"] .rc-sr').inner_text()
    check("the live region says what the tooltip shows", want in live, live[:80])
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    check("the focused plot shows a focus ring", outline not in ("", "none"), outline)
    page.keyboard.press("Enter")
    settle(page, "s => location.hash === '#/runs/' + s", order[n - 3])
    check("Enter opens the focused run", page.evaluate("location.hash") == f"#/runs/{order[n - 3]}")

    # --- the outcome bar ----------------------------------------------------------------------------
    open_runs(page)
    want = {"completed": sum(r["outcome"] in ("completed", "verified") for r in RUNS.values()),
            "failed": sum(r["outcome"] == "failed" for r in RUNS.values()),
            "stopped": sum(r["outcome"] in ("cancelled", "refused") for r in RUNS.values()),
            "none": sum(r["outcome"] == "abandoned" for r in RUNS.values())}
    got = page.eval_on_selector_all('[data-chart="outcomes"] .legend-item',
                                    "items => Object.fromEntries(items.map(i => [i.dataset.outcome, "
                                    "Number(i.querySelector('.rc-count').textContent)]))")
    check("the outcome bar counts how the runs ended", got == want, f"{got} vs {want}")
    caption = page.locator("#rc-outcome-caption").inner_text()
    finished = want["completed"] + want["failed"] + want["stopped"]
    check("its caption is readable and says completed is not verification",
          f"{want['completed']} of {finished}" in caption and "2 verified" in caption and "not a check" in caption
          and float(page.eval_on_selector("#rc-outcome-caption", "n => parseFloat(getComputedStyle(n).fontSize)")) >= 12.5,
          caption)
    bar = page.locator('.rc-plot[data-plot="outcomes"]').bounding_box()
    boxes = page.evaluate("() => document.getElementById('charts').__runsCharts.charts"
                          ".find(c => c.kind === 'outcomes').boxes.map(b => [b.part.key, b.x, b.w])")
    failed = next(b for b in boxes if b[0] == "failed")
    page.mouse.move(bar["x"] + failed[1] + failed[2] / 2, bar["y"] + 14)
    page.wait_for_timeout(150)
    text = tip(page, "outcomes")
    check("hovering a part shows its count and share", f"{want['failed']} runs" in text and "failed" in text
          and "%" in text, text)
    page.mouse.click(bar["x"] + failed[1] + failed[2] / 2, bar["y"] + 14)
    settle(page, "() => location.hash.includes('status=failed')")
    open_runs(page, "?status=failed")
    check("clicking a part filters the list", page.input_value("#f-status") == "failed"
          and page.locator("#runs-table tbody tr").count() == want["failed"])
    check("the charts follow the filter", len(plotted(page)) == want["failed"], str(len(plotted(page))))

    # The grey part too: runs that never recorded how they ended (RUNS-4).
    open_runs(page)
    boxes = page.evaluate("() => document.getElementById('charts').__runsCharts.charts"
                          ".find(c => c.kind === 'outcomes').boxes.map(b => [b.part.key, b.x, b.w])")
    grey = next(b for b in boxes if b[0] == "none")
    bar = page.locator('.rc-plot[data-plot="outcomes"]').bounding_box()
    page.mouse.click(bar["x"] + grey[1] + grey[2] / 2, bar["y"] + 14)
    settle(page, "() => location.hash.includes('status=no_outcome')")
    open_runs(page, "?status=no_outcome")
    check("clicking the grey part lists exactly its runs",
          page.locator("#runs-table tbody tr").count() == want["none"]
          and page.input_value("#f-status") == "no_outcome", page.evaluate("location.hash"))

    # --- filters: an agent with no tokens and no prices says why -----------------------------------
    open_runs(page)
    page.select_option("#f-agent", "claude")
    settle(page, "() => location.hash.includes('agent=claude') && document.querySelectorAll('#runs-table tbody tr').length"
                 " === %d" % sum(r["agent"] == "claude" for r in RUNS.values()))
    settle(page, "() => !document.getElementById('runs-body').hasAttribute('aria-busy')")
    tokens_card = page.locator('[data-chart="tokens"]').inner_text()
    check("no token counts: the tokens chart says so instead of empty axes",
          "No run recorded token counts" in tokens_card and page.locator('[data-plot="tokens"]').count() == 0, tokens_card)
    cost = page.locator("#rc-cost-empty").inner_text() if page.locator("#rc-cost-empty").count() else ""
    claude_runs = sum(r["agent"] == "claude" for r in RUNS.values())
    check("no priced run: the cost card says why and where prices come from",
          "No run could be priced." in cost and f"{claude_runs} runs recorded no token usage" in cost
          and "GARUDA_TOKEN_PRICES" in cost, cost)
    check("the duration chart covers the filtered runs", len(plotted(page)) == claude_runs)
    page.screenshot(path=str(SHOTS / "runs-charts-agent-claude.png"))

    # --- resize: redrawn at the new width; fits a phone ---------------------------------------------
    open_runs(page)
    page.set_viewport_size({"width": 900, "height": 1000})
    page.wait_for_timeout(400)
    fit = page.evaluate("""() => [...document.querySelectorAll('.rc-plot')].map(p => {
        const svg = p.querySelector('svg');
        return Math.abs(Number(svg.getAttribute('width')) - p.clientWidth) <= 1; })""")
    check("the charts redraw at their new width", all(fit), str(fit))
    median_clear(page, "at 900 px")
    page.close()
    for theme in ("light", "dark"):
        phone = browser.new_page(viewport={"width": 390, "height": 844})
        phone.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        phone.goto(f"{BASE}#t={TOKEN}", wait_until="load")
        phone.evaluate("t => localStorage.setItem('garuda_theme', t)", theme)
        open_runs(phone)
        phone.reload(wait_until="load")
        phone.wait_for_selector(".rc-plot svg")
        sizes = phone.evaluate("""() => ({page: document.documentElement.scrollWidth - innerWidth,
            cards: [...document.querySelectorAll('.rc-card')].map(c => c.scrollWidth - c.clientWidth),
            tick: parseFloat(getComputedStyle(document.querySelector('.rc-ytick')).fontSize)})""")
        check(f"at 390 px ({theme}) the charts fit and their labels stay 11px",
              sizes["page"] <= 0 and max(sizes["cards"]) <= 0 and sizes["tick"] >= 11, str(sizes))
        median_clear(phone, f"at 390 px ({theme})")
        phone.screenshot(path=str(SHOTS / f"runs-charts-390-{theme}.png"), full_page=True)
        phone.close()
    browser.close()

if problems:
    print("\nFAILED:\n  " + "\n  ".join(problems))
    raise SystemExit(1)
print("\nOK: the Runs charts hover, focus, open, filter and resize.")
