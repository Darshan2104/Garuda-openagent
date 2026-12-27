"""The Runs page's charts (static/runs_charts.js), executed by the shipped script in Node.

The interaction itself (hover, focus, click, resize) is driven in a real browser by
tests/browser/check_runs_charts.py; these pin what the markup must say: axes in units, a run
that recorded nothing drawn as a gap and counted, how runs ended, why nothing could be priced,
and every run-supplied string escaped.
"""

import json
import shutil
import subprocess

import pytest

from garuda.interfaces.web.http import STATIC_DIR

HOSTILE = '<img src=x onerror="window.__pwned=1">'


def _node(script: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the shipped chart renderer")
    prelude = r"""
const fs = require("fs"), vm = require("vm");
const context = vm.createContext({sessionStorage: {getItem: () => ""}, location: {hash: ""}});
for (const name of ["core.js", "runs_charts.js"]) {
  vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), context);
}
const state = (outcome, extra) => Object.assign({process: "exited", work: "done", outcome: outcome,
  verification: {status: "unavailable"}}, extra || {});
"""
    result = subprocess.run([node, "-e", prelude + script, str(STATIC_DIR)], capture_output=True,
                            text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


RUNS = r"""
const runs = [
  {session_id: "r3", task: "newest", agent: "claude", model: "acp:claude", state: state("completed"),
   prompt_tokens: null, completion_tokens: null, total_tokens: null, cost_usd: null, duration_ms: null,
   created_at: "2026-12-14T10:00:00+00:00"},
  {session_id: "r2", task: "middle", agent: "build", model: "local/qwen", state: state("failed"),
   prompt_tokens: 44100, completion_tokens: 5200, total_tokens: 49300, cost_usd: null, duration_ms: 1785000,
   created_at: "2026-12-13T10:00:00+00:00"},
  {session_id: "r1", task: "oldest", agent: "build", model: "m", state: state("cancelled"),
   prompt_tokens: 18200, completion_tokens: 2100, total_tokens: 20300, cost_usd: 0.0812, duration_ms: 174000,
   created_at: "2026-12-12T10:00:00+00:00"}
];
"""


def test_bar_axes_carry_units_and_a_missing_run_is_a_tick_not_a_bar():
    out = _node(RUNS + r"""
const oldest = runs.slice().reverse();
const tokens = context.rcBarSvg("tokens", oldest, 600);
const duration = context.rcBarSvg("duration", oldest, 600);
console.log(JSON.stringify({tokens, duration,
  ticks: context.rcTimeTicks(1785000).ticks.map(context.rcDurationTick),
  big: context.rcNiceTicks(49300).ticks.map(v => context.rcCompact(v, 60000)),
  small: context.rcNiceTicks(4200).ticks.map(v => context.rcCompact(v, 6000))}));
""")
    assert out["ticks"] == ["0", "10m", "20m", "30m"]
    assert out["big"] == ["0", "20k", "40k", "60k"]
    assert out["small"] == ["0", "2,000", "4,000", "6,000"]
    # Two recorded runs (a prompt and a completion segment each), one gap tick on the axis.
    assert out["tokens"].count('class="rc-mark rc-prompt"') == 2
    assert out["tokens"].count('class="rc-mark rc-completion"') == 2
    assert out["tokens"].count('class="rc-missing"') == 1
    assert ">20k<" in out["tokens"] and "NaN" not in out["tokens"] + out["duration"]
    assert out["duration"].count('class="rc-mark rc-duration"') == 2
    assert "median 29m 45s" in out["duration"]  # the upper median of two
    # Dates on the x axis: the first and the last run.
    assert ">Dec 12<" in out["tokens"] and ">Dec 14<" in out["tokens"]


def test_a_bar_is_rounded_at_its_end_and_square_on_the_baseline():
    out = _node(r"""
console.log(JSON.stringify({round: context.rcBarPath(10, 20, 12, 100, true),
                            flat: context.rcBarPath(10, 20, 12, 100, false)}));
""")
    assert out["round"].startswith("M10,120V24A4,4") and out["round"].endswith("V120Z")
    assert "A" not in out["flat"]


def test_the_outcome_bar_counts_how_runs_ended_and_the_caption_is_not_verification():
    out = _node(RUNS + r"""
runs.push({session_id: "r0", task: "killed", stale: true, state: {process: "exited", work: "working", outcome: null}});
runs.push({session_id: "r9", task: "refused", state: state("refused")});
const parts = context.rcOutcomeParts(runs);
console.log(JSON.stringify({parts, html: context.rcOutcomesHtml(runs)}));
""")
    counts = {p["key"]: p["count"] for p in out["parts"]}
    assert counts == {"completed": 1, "failed": 1, "stopped": 2, "active": 0, "none": 1}
    stopped = next(p for p in out["parts"] if p["key"] == "stopped")
    assert stopped["split"] == {"refused": 1, "cancelled": 1}
    assert "1 of 4</strong> finished runs completed (25%)" in out["html"]
    assert "not a check of its result" in out["html"]
    assert 'data-outcome="active"' not in out["html"]  # a part with no runs is not listed


def test_no_priced_run_says_why_and_where_prices_come_from():
    out = _node(RUNS + r"""
runs.forEach(r => { r.cost_usd = null; });
runs[1].model = '""" + HOSTILE + r"""';
console.log(JSON.stringify({html: context.runsChartsHtml(runs)}));
""")
    html = out["html"]
    assert "No run could be priced." in html
    assert "1 run</strong> recorded no token usage" in html
    assert "2 runs</strong> recorded tokens, but Garuda knows no price for their models" in html
    assert "GARUDA_TOKEN_PRICES" in html and "pricing snapshot" in html
    assert "&lt;img" in html and HOSTILE not in html


def test_charts_escape_run_text_and_render_one_plot_per_measure():
    out = _node(RUNS + r"""
runs[0].task = '""" + HOSTILE + r"""';
console.log(JSON.stringify({html: context.runsChartsHtml(runs)}));
""")
    html = out["html"]
    assert HOSTILE not in html and "&lt;img" in html
    for kind in ("tokens", "duration", "cost", "outcomes"):
        assert f'data-plot="{kind}"' in html
    # Focusable, labelled, announced; a table twin for each per-run chart.
    assert html.count('class="rc-plot" tabindex="0"') == 4
    assert html.count('aria-live="polite"') == 4
    assert html.count("<summary>Table view</summary>") == 3
    assert "not recorded (1)" in html and "not timed (1)" in html and "not priced (2)" in html


def test_a_run_with_no_tokens_at_all_leaves_an_explained_empty_tokens_chart():
    out = _node(RUNS + r"""
const only = [runs[0]];
console.log(JSON.stringify({html: context.runsChartsHtml(only)}));
""")
    assert "No run recorded token counts" in out["html"]
    assert 'data-plot="tokens"' not in out["html"]


def test_the_median_label_takes_a_gap_between_bars_or_goes_above_the_plot():
    out = _node(r"""
const text = "median 4m 20s";
// A tall bar at the right edge, a wide gap left of it: the label takes the gap.
const gap = context.rcRefLabelSpot([[50, 60, 20], [560, 580, 20]], 48, 592, text, 100);
// Tall bars every 20px: no gap fits, so the label goes above the top gridline.
const dense = [];
for (let x = 48; x < 592; x += 20) dense.push([x, x + 16, 20]);
const full = context.rcRefLabelSpot(dense, 48, 592, text, 100);
// Short bars below the line do not block it: the label stays at the right end.
const low = context.rcRefLabelSpot([[560, 580, 140]], 48, 592, text, 100);
console.log(JSON.stringify({gap, full, low}));
""")
    assert out["gap"]["where"] == "line" and out["gap"]["x"] == 557 and out["gap"]["y"] == 95
    assert out["full"]["where"] == "top" and out["full"]["y"] < 18
    assert out["low"] == {"where": "line", "x": 592, "y": 95}


def test_a_time_never_shows_sixty_seconds():
    """``39m 60s`` was on the Numbers page: the seconds were rounded after the minutes were cut."""
    out = _node("""console.log(JSON.stringify(
[900, 59949, 59999, 60000, 2399900, 2400000, 732000].map(ms => context.fmt.duration(ms))));""")
    assert out == ["900ms", "59.9s", "1m", "1m", "40m", "40m", "12m 12s"]
