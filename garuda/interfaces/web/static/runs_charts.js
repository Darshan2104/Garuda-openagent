/* The Runs list's charts: tokens, duration and cost per run, and how the runs ended.
 *
 * Every bar chart has one bar per run on one shared x axis, oldest left, so a run sits at
 * the same place in all three; hovering or focusing it in one highlights it in the others.
 * Runs are discrete events, so a run is a bar, never a point on a line: a line between two
 * runs would draw values that nobody measured. A run that did not record the measure is a
 * short tick under the axis, never a bar of height zero and never silently dropped.
 *
 * The hover layer: the whole column of a run (its slot, the full plot height and the axis
 * band) is its hit target, so the pointer only has to be over the run, not on a 3px bar.
 * The tooltip leads with the values and then names the run. Click opens the run, as the
 * row's task link does. Each plot is one tab stop: arrow keys step through the runs and
 * show the same tooltip, Enter opens the run, Escape hides the tooltip.
 *
 * Every value a tooltip shows is also in the chart's table view (and the list below).
 *
 * The SVG is drawn at the plot's measured width, one viewBox unit per pixel, and redrawn
 * when the card resizes, so tick labels stay 11px at every width instead of scaling with
 * the card. The CSP forbids style attributes in markup: colours are CSS classes (app.css),
 * and the tooltip is placed through the CSSOM, which the CSP allows. */

"use strict";

var RC_PLOT_H = 140;   // the bars' plot height
var RC_PAD_T = 18;     // headroom: the top tick label, and the reference label when no gap fits
var RC_AXIS_B = 28;    // under the baseline: missing-run ticks, then the date labels
var RC_PAD_L = 48;     // the y tick labels
var RC_PAD_R = 8;
var RC_GAP = 2;        // surface gap between neighbouring bars and between stacked segments
var RC_BAR_MAX = 24;
var RC_MIN_SLOT = 3;   // below this a bar is no longer a bar: plot the newest runs that fit
var RC_SEG_H = 28;     // the outcome bar

/* How a run ended, in bar order. Refused and cancelled are one part ("stopped"); its tooltip
 * splits it. `filter` is the status filter a click applies ("" = none matches exactly). */
var RC_OUTCOMES = [
  { key: "completed", label: "completed", filter: "completed" },
  { key: "failed", label: "failed", filter: "failed" },
  { key: "stopped", label: "refused or cancelled", filter: "" },
  { key: "active", label: "in progress", filter: "" },
  { key: "none", label: "no outcome", filter: "no_outcome" }
];

function rcOutcome(r) {
  var outcome = r.state && r.state.outcome;
  if (outcome === "completed" || outcome === "failed") return outcome;
  if (outcome === "refused" || outcome === "cancelled") return "stopped";
  if (outcome) return "none";
  // No outcome yet: a run at work, waiting or queued is in progress; one that is not known
  // to be (crashed, abandoned, unknown) never recorded how it ended.
  return r.stale || r.crashed ? "none" : "active";
}

/* The one word for a run's state, everywhere it is named: the row's pill, a chart's tooltip
 * and the trace's header. The server decides it (`run_state`, reads.py); a finished run's is
 * its outcome, so native `success` and a flow's `completed` read the same. */
function rcStatusWord(r) {
  if (r.pause && typeof pauseLabel === "function") return pauseLabel(r.pause);
  return r.run_state || (r.state && r.state.outcome) || r.status || "unknown";
}

function rcWhen(iso) {
  if (!iso) return "";
  var then = new Date(iso);
  if (isNaN(then.getTime())) return "";
  return then.toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit",
                                        minute: "2-digit", hourCycle: "h23" });
}

function rcPlural(n, word) {
  return n.toLocaleString("en-US") + " " + word + (n === 1 ? "" : "s");
}

/* --- number formats ----------------------------------------------------------------------- */

function rcTrim(text) { return text.replace(/\.0+$/, "").replace(/(\.\d*?)0+$/, "$1"); }

/* Axis ticks: in full under 10,000, compact (k, M) on an axis that reaches it. */
function rcCompact(value, top) {
  if (top < 10000) return Math.round(value).toLocaleString("en-US");
  if (value >= 1e6) return rcTrim((value / 1e6).toFixed(1)) + "M";
  if (value >= 1e3) return rcTrim((value / 1e3).toFixed(1)) + "k";
  return String(Math.round(value));
}

function rcDurationTick(ms) {
  if (ms === 0) return "0";
  if (ms < 60000) return Math.round(ms / 1000) + "s";
  if (ms < 3600000) {
    var m = Math.floor(ms / 60000), s = Math.round((ms % 60000) / 1000);
    return m + "m" + (s ? " " + s + "s" : "");
  }
  var h = Math.floor(ms / 3600000), mm = Math.round((ms % 3600000) / 60000);
  return h + "h" + (mm ? " " + mm + "m" : "");
}

function rcMoney(value, step) {
  if (value === 0) return "$0";
  var digits = step >= 1 ? 0 : Math.min(6, Math.ceil(-Math.log10(step)));
  return "$" + value.toFixed(digits);
}

/* 1-2-2.5-5 steps, three or four of them up to the largest value. */
function rcNiceTicks(max) {
  if (!(max > 0)) max = 1;
  var raw = max / 3;
  var power = Math.pow(10, Math.floor(Math.log10(raw)));
  var m = raw / power;
  var step = (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * power;
  return rcTicksOf(max, step);
}

/* Steps a clock reads cleanly, so the labels are 30s, 1m, 2m, 1h - never 1m 23s. */
var RC_TIME_STEPS = [1e3, 2e3, 5e3, 1e4, 15e3, 3e4, 6e4, 12e4, 3e5, 6e5, 9e5, 18e5, 36e5,
                     72e5, 108e5, 216e5, 432e5, 864e5];

function rcTimeTicks(max) {
  if (!(max > 0)) max = 1000;
  var step = RC_TIME_STEPS[RC_TIME_STEPS.length - 1];
  for (var i = 0; i < RC_TIME_STEPS.length; i++) {
    if (RC_TIME_STEPS[i] * 3 >= max) { step = RC_TIME_STEPS[i]; break; }
  }
  return rcTicksOf(max, step);
}

function rcTicksOf(max, step) {
  var top = Math.ceil(max / step - 1e-9) * step;
  var ticks = [];
  for (var v = 0; v <= top + step / 2; v += step) ticks.push(v);
  return { top: top, step: step, ticks: ticks };
}

/* --- the three per-run measures ----------------------------------------------------------- */

function rcNum(value) { return typeof value === "number" && isFinite(value) && value >= 0; }

function rcUnpricedReason(r) {
  if (!rcNum(r.total_tokens) && !rcNum(r.prompt_tokens) && !rcNum(r.completion_tokens)) {
    return "no token usage recorded";
  }
  return r.model ? "no price known for " + r.model : "no model recorded";
}

var RC_SPECS = {
  tokens: {
    title: "Tokens",
    label: "Tokens per run",
    ticks: rcNiceTicks,
    tick: function (v, scale) { return rcCompact(v, scale.top); },
    missing: "not recorded",
    series: [{ cls: "rc-prompt", label: "prompt" }, { cls: "rc-completion", label: "completion" }],
    value: function (r) {
      if (rcNum(r.prompt_tokens) || rcNum(r.completion_tokens)) {
        return [{ cls: "rc-prompt", v: r.prompt_tokens || 0 }, { cls: "rc-completion", v: r.completion_tokens || 0 }];
      }
      // A total without its split: one neutral bar, said so in the tooltip and legend.
      if (rcNum(r.total_tokens)) return [{ cls: "rc-total", v: r.total_tokens }];
      return null;
    },
    rows: function (r) {
      if (rcNum(r.prompt_tokens) || rcNum(r.completion_tokens)) {
        var total = rcNum(r.total_tokens) ? r.total_tokens : (r.prompt_tokens || 0) + (r.completion_tokens || 0);
        return [
          { value: total.toLocaleString("en-US"), label: "tokens in all", strong: true },
          { value: rcNum(r.prompt_tokens) ? r.prompt_tokens.toLocaleString("en-US") : "—", label: "prompt", key: "rc-prompt" },
          { value: rcNum(r.completion_tokens) ? r.completion_tokens.toLocaleString("en-US") : "—", label: "completion", key: "rc-completion" }
        ];
      }
      if (rcNum(r.total_tokens)) {
        return [{ value: r.total_tokens.toLocaleString("en-US"), label: "tokens in all", strong: true, key: "rc-total" },
                { value: "", label: "prompt / completion split not recorded" }];
      }
      return [{ value: "not recorded", label: "tokens", strong: true }];
    },
    table: [["Prompt", function (r) { return rcNum(r.prompt_tokens) ? r.prompt_tokens.toLocaleString("en-US") : "—"; }],
            ["Completion", function (r) { return rcNum(r.completion_tokens) ? r.completion_tokens.toLocaleString("en-US") : "—"; }],
            ["Total", function (r) { return rcNum(r.total_tokens) ? r.total_tokens.toLocaleString("en-US") : "—"; }]]
  },
  duration: {
    title: "Duration",
    label: "Duration per run",
    ticks: rcTimeTicks,
    tick: function (v) { return rcDurationTick(v); },
    missing: "not timed",
    series: [{ cls: "rc-duration", label: "wall-clock time" }],
    reference: "median",
    value: function (r) { return rcNum(r.duration_ms) ? [{ cls: "rc-duration", v: r.duration_ms }] : null; },
    rows: function (r) {
      var rows = [{ value: rcNum(r.duration_ms) ? fmt.duration(r.duration_ms) : "not timed", label: "wall-clock", strong: true }];
      if (rcNum(r.turns)) rows.push({ value: rcPlural(r.turns, "turn"), label: "" });
      return rows;
    },
    table: [["Duration", function (r) { return fmt.duration(rcNum(r.duration_ms) ? r.duration_ms : null); }],
            ["Turns", function (r) { return fmt.num(rcNum(r.turns) ? r.turns : null); }]]
  },
  cost: {
    title: "Cost per run",
    label: "Cost per run",
    ticks: rcNiceTicks,
    tick: function (v, scale) { return rcMoney(v, scale.step); },
    missing: "not priced",
    series: [{ cls: "rc-cost", label: "estimated cost" }],
    value: function (r) { return rcNum(r.cost_usd) ? [{ cls: "rc-cost", v: r.cost_usd }] : null; },
    rows: function (r) {
      if (rcNum(r.cost_usd)) {
        var rows = [{ value: fmt.cost(r.cost_usd), label: "estimated", strong: true }];
        if (rcNum(r.total_tokens)) rows.push({ value: fmt.tokens(r.total_tokens), label: "tokens" });
        return rows;
      }
      return [{ value: "not priced", label: "", strong: true }, { value: "", label: rcUnpricedReason(r) }];
    },
    table: [["Cost", function (r) { return fmt.cost(rcNum(r.cost_usd) ? r.cost_usd : null); }],
            ["Model", function (r) { return r.model || "—"; }]]
  }
};

/* --- markup: the card shells (drawn once per render; the SVG is drawn at mount) ---------- */

function rcSummary(kind, runs) {
  var have = runs.filter(function (r) { return RC_SPECS[kind].value(r) !== null; });
  var missing = runs.length - have.length;
  if (kind === "tokens") {
    var sum = have.reduce(function (s, r) {
      return s + (rcNum(r.total_tokens) ? r.total_tokens : (r.prompt_tokens || 0) + (r.completion_tokens || 0));
    }, 0);
    return have.length ? fmt.tokens(sum) + " over " + rcPlural(have.length, "run") +
                         (missing ? " · " + missing + " not recorded" : "") : "";
  }
  if (kind === "duration") {
    var times = have.map(function (r) { return r.duration_ms; }).sort(function (a, b) { return a - b; });
    return times.length ? "median " + fmt.duration(times[Math.floor(times.length / 2)]) +
                          (missing ? " · " + missing + " untimed" : "") : "";
  }
  var spend = have.reduce(function (s, r) { return s + r.cost_usd; }, 0);
  return have.length ? fmt.cost(spend) + " over " + rcPlural(have.length, "priced run") +
                       (missing ? " · " + missing + " unpriced" : "") : "";
}

function rcFigure(kind, runs, body) {
  var spec = kind === "outcomes" ? { title: "Outcomes" } : RC_SPECS[kind];
  var summary = kind === "outcomes" ? "" : rcSummary(kind, runs);
  return (
    '<div class="card rc-card" data-chart="' + kind + '"><figure>' +
    '<figcaption><span class="rc-title">' + esc(spec.title) + "</span>" +
    (summary ? '<span class="rc-sum">' + esc(summary) + "</span>" : "") + "</figcaption>" +
    body + "</figure></div>"
  );
}

function rcPlotHtml(kind, label) {
  return (
    '<div class="rc-plot" tabindex="0" role="group" aria-roledescription="chart" data-plot="' + kind +
    '" aria-label="' + esc(label) + '"></div>' +
    '<p class="rc-sr" aria-live="polite"></p>'
  );
}

/* The table view: every value the chart and its tooltips show, newest first like the list. */
function rcTableHtml(kind, runs) {
  var spec = RC_SPECS[kind];
  var head = "<tr><th>Run</th><th>Status</th>" + spec.table.map(function (c) {
    return '<th class="num">' + esc(c[0]) + "</th>";
  }).join("") + "</tr>";
  var rows = runs.map(function (r) {
    return "<tr><td><a href=\"#/runs/" + esc(encodeURIComponent(r.session_id)) + '" title="' + esc(r.task || "") + '">' +
      esc(fmt.truncate(r.task || r.session_id, 48)) + "</a></td><td>" + esc(rcStatusWord(r)) + "</td>" +
      spec.table.map(function (c) { return '<td class="num">' + esc(c[1](r)) + "</td>"; }).join("") + "</tr>";
  }).join("");
  return '<details class="rc-details"><summary>Table view</summary><div class="rc-table-wrap">' +
    '<table class="rc-table"><thead>' + head + "</thead><tbody>" + rows + "</tbody></table></div></details>";
}

function rcLegendHtml(kind, runs) {
  var spec = RC_SPECS[kind];
  var items = [];
  var values = runs.map(spec.value);
  if (spec.series.length > 1) {
    spec.series.forEach(function (s) {
      items.push('<span class="legend-item"><span class="rc-swatch ' + s.cls + '"></span>' + esc(s.label) + "</span>");
    });
  }
  if (values.some(function (v) { return v && v.length === 1 && v[0].cls === "rc-total"; })) {
    items.push('<span class="legend-item"><span class="rc-swatch rc-total"></span>total, split not recorded</span>');
  }
  var missing = values.filter(function (v) { return v === null; }).length;
  if (missing) {
    items.push('<span class="legend-item"><span class="rc-tick-key"></span>' + esc(spec.missing) +
               " (" + missing + ")</span>");
  }
  if (spec.reference) items.push('<span class="legend-item"><span class="rc-ref-key"></span>median</span>');
  return items.length ? '<div class="legend rc-legend">' + items.join("") + "</div>" : "";
}

/* Why no run could be priced, and where prices come from: the cost chart's empty state. */
function rcCostNoteHtml(runs) {
  var unpriced = runs.filter(function (r) { return !rcNum(r.cost_usd); });
  var untokened = unpriced.filter(function (r) { return rcUnpricedReason(r) === "no token usage recorded"; });
  var tokened = unpriced.length - untokened.length;
  var models = [];
  unpriced.forEach(function (r) {
    if (rcUnpricedReason(r) !== "no token usage recorded" && r.model && models.indexOf(r.model) === -1) models.push(r.model);
  });
  var lines = [];
  if (untokened.length) {
    lines.push("<li><strong>" + rcPlural(untokened.length, "run") + "</strong> recorded no token usage, so there is " +
               "nothing to price. External harnesses and flows do not report tokens.</li>");
  }
  if (tokened) {
    lines.push("<li><strong>" + rcPlural(tokened, "run") + "</strong> recorded tokens, but Garuda knows no price for " +
               (models.length === 1 ? "its model " : "their models ") +
               models.slice(0, 3).map(function (m) { return "<code>" + esc(m) + "</code>"; }).join(", ") +
               (models.length > 3 ? " and " + (models.length - 3) + " more" : "") + ".</li>");
  }
  return '<div class="rc-empty" id="rc-cost-empty"><p><strong>No run could be priced.</strong></p>' +
    (lines.length ? "<ul>" + lines.join("") + "</ul>" : "") +
    '<p class="stat-sub">A run is priced from what its provider charged, else from ' +
    "<code>GARUDA_TOKEN_PRICES</code> (USD per million tokens, per model), else from Garuda's " +
    "built-in pricing snapshot.</p></div>";
}

function runsChartsHtml(runs) {
  var series = runs.slice().reverse();  // oldest first: the charts read left to right in time
  var parts = [];
  ["tokens", "duration", "cost"].forEach(function (kind) {
    var spec = RC_SPECS[kind];
    var any = series.some(function (r) { return spec.value(r) !== null; });
    var body;
    if (!any) {
      body = kind === "cost" ? rcCostNoteHtml(series) :
        '<div class="rc-empty"><p>' + (kind === "tokens"
          ? "No run recorded token counts. External harnesses and flows do not report them."
          : "No run recorded a start and an end time.") + "</p></div>";
    } else {
      body = rcPlotHtml(kind, spec.label + ", one bar per run, oldest first. Arrow keys step through the runs; Enter opens one.") +
        rcLegendHtml(kind, series) + '<p class="rc-note stat-sub" data-note="' + kind + '" hidden></p>' +
        rcTableHtml(kind, runs);
    }
    parts.push(rcFigure(kind, series, body));
  });
  parts.push(rcFigure("outcomes", series, rcOutcomesHtml(series)));
  return parts.join("");
}

/* --- the outcome bar ------------------------------------------------------------------------ */

function rcOutcomeParts(runs) {
  var counts = {};
  var split = { refused: 0, cancelled: 0 };
  runs.forEach(function (r) {
    var key = rcOutcome(r);
    counts[key] = (counts[key] || 0) + 1;
    var outcome = r.state && r.state.outcome;
    if (outcome === "refused" || outcome === "cancelled") split[outcome] += 1;
  });
  return RC_OUTCOMES.map(function (o) {
    return { key: o.key, label: o.label, filter: o.filter, count: counts[o.key] || 0, split: o.key === "stopped" ? split : null };
  });
}

function rcOutcomesHtml(runs) {
  if (!runs.length) return '<div class="rc-empty"><p>No runs.</p></div>';
  var parts = rcOutcomeParts(runs);
  var count = function (key) { return parts.filter(function (p) { return p.key === key; })[0].count; };
  var finished = count("completed") + count("failed") + count("stopped");
  var verified = runs.filter(function (r) {
    return r.state && r.state.verification && r.state.verification.status === "passed";
  }).length;
  var legend = parts.filter(function (p) { return p.count; }).map(function (p) {
    return '<span class="legend-item" data-outcome="' + p.key + '"><span class="rc-swatch rc-oc-' + p.key + '"></span>' +
      esc(p.label) + ' <span class="rc-count">' + p.count.toLocaleString("en-US") + "</span></span>";
  }).join("");
  var unfinished = runs.length - finished;
  return (
    rcPlotHtml("outcomes", "How the " + rcPlural(runs.length, "run") + " ended. Arrow keys step through the parts; " +
               "Enter filters the list to one.") +
    '<div class="legend rc-legend">' + legend + "</div>" +
    '<p class="rc-caption" id="rc-outcome-caption"><strong>' + count("completed") + " of " + finished +
    "</strong> finished runs completed" +
    (finished ? " (" + Math.round((count("completed") / finished) * 100) + "%)" : "") +
    " · " + verified + " verified" +
    (unfinished ? " · " + unfinished + " not finished" : "") +
    '.<span class="stat-sub"> Completed is how a run ended, not a check of its result.</span></p>'
  );
}

/* --- drawing -------------------------------------------------------------------------------- */

function rcF(n) { return (Math.round(n * 10) / 10).toString(); }

/* A bar: rounded at its data end, square on the baseline. */
function rcBarPath(x, top, w, h, round) {
  var b = top + h;
  var r = round ? Math.min(4, w / 2, h) : 0;
  if (r < 0.5) return "M" + rcF(x) + "," + rcF(b) + "V" + rcF(top) + "H" + rcF(x + w) + "V" + rcF(b) + "Z";
  return "M" + rcF(x) + "," + rcF(b) + "V" + rcF(top + r) +
    "A" + rcF(r) + "," + rcF(r) + " 0 0 1 " + rcF(x + r) + "," + rcF(top) +
    "H" + rcF(x + w - r) + "A" + rcF(r) + "," + rcF(r) + " 0 0 1 " + rcF(x + w) + "," + rcF(top + r) +
    "V" + rcF(b) + "Z";
}

function rcGeometry(width, n) {
  var plotW = Math.max(40, width - RC_PAD_L - RC_PAD_R);
  var slot = plotW / Math.max(1, n);
  var bar = Math.max(1, Math.min(RC_BAR_MAX, slot - RC_GAP));
  return { width: width, plotW: plotW, slot: slot, bar: bar, base: RC_PAD_T + RC_PLOT_H,
           height: RC_PAD_T + RC_PLOT_H + RC_AXIS_B };
}

/* When a run was last active: what the list is ordered by and its When column shows, so the
 * axis reads in the order the bars stand. A start time ran backwards when a long run
 * overlapped short ones. */
function rcStamp(r) { return r.updated_at || r.created_at; }

/* The x labels: when the first and last plotted runs ended (a day apart or more, the date;
 * within a day, the time), plus the middle run's when there is room for three. */
function rcXLabels(runs, g) {
  if (!runs.length) return "";
  var stamps = runs.map(function (r) { return rcStamp(r) ? new Date(rcStamp(r)) : null; });
  var first = stamps[0], last = stamps[stamps.length - 1];
  var sameDay = first && last && first.toDateString() === last.toDateString();
  var label = function (d) {
    if (!d || isNaN(d.getTime())) return "";
    return sameDay ? d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
                   : d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  };
  var y = g.base + 22;
  var at = function (i, anchor) {
    var text = label(stamps[i]);
    if (!text) return "";
    var x = anchor === "start" ? RC_PAD_L : anchor === "end" ? RC_PAD_L + g.plotW : RC_PAD_L + g.slot * (i + 0.5);
    return '<text class="rc-xtick" x="' + rcF(x) + '" y="' + y + '" text-anchor="' + anchor + '">' + esc(text) + "</text>";
  };
  var out = at(0, "start");
  if (runs.length > 1) out += at(runs.length - 1, "end");
  // A middle label only where it cannot touch the end labels (each is at most ~48px wide).
  if (runs.length > 2 && g.plotW >= 320) {
    var mid = Math.floor((runs.length - 1) / 2);
    var midLabel = label(stamps[mid]);
    if (midLabel && midLabel !== label(first) && midLabel !== label(last)) out += at(mid, "middle");
  }
  return out;
}

/* Where the reference line's label goes: just above the line, in the right-most gap between
 * bars wide enough for it (a bar that reaches into the label's box blocks that stretch); when
 * no gap is wide enough, above the plot's top gridline at the right, where no bar can reach.
 * The label never sits on a bar. Its width is an estimate on the generous side (11px, 500). */
var RC_LABEL_CHAR = 6.8;

function rcRefLabelSpot(spans, left, right, text, lineY) {
  var width = text.length * RC_LABEL_CHAR + 6;
  var baseline = lineY - 5;
  var boxTop = baseline - 11, boxBottom = baseline + 3;
  var blocked = spans.filter(function (s) { return s[2] < boxBottom; })
    .map(function (s) { return [s[0] - 3, s[1] + 3]; })
    .sort(function (a, b) { return a[0] - b[0]; });
  if (boxTop >= 0) {
    var free = [], cursor = left;
    blocked.forEach(function (b) {
      if (b[0] > cursor) free.push([cursor, b[0]]);
      cursor = Math.max(cursor, b[1]);
    });
    if (cursor < right) free.push([cursor, right]);
    for (var i = free.length - 1; i >= 0; i--) {
      if (free[i][1] - free[i][0] >= width) return { where: "line", x: free[i][1], y: baseline };
    }
  }
  return { where: "top", x: right, y: RC_PAD_T - 6 };
}

function rcBarSvg(kind, runs, width) {
  var spec = RC_SPECS[kind];
  var g = rcGeometry(width, runs.length);
  var values = runs.map(spec.value);
  var max = 0;
  values.forEach(function (segs) {
    if (!segs) return;
    var total = segs.reduce(function (s, seg) { return s + seg.v; }, 0);
    if (total > max) max = total;
  });
  var scale = spec.ticks(max);
  var yOf = function (v) { return g.base - (v / scale.top) * RC_PLOT_H; };
  var heightOf = function (v) { return (v / scale.top) * RC_PLOT_H; };
  var spans = [];  // [left, right, top] of every bar, for placing the reference label clear of them
  var out = "";
  scale.ticks.forEach(function (t) {
    var y = rcF(yOf(t));
    if (t > 0) out += '<line class="rc-grid" x1="' + RC_PAD_L + '" y1="' + y + '" x2="' + rcF(RC_PAD_L + g.plotW) + '" y2="' + y + '"></line>';
    out += '<text class="rc-ytick" x="' + (RC_PAD_L - 8) + '" y="' + rcF(yOf(t) + 4) + '" text-anchor="end">' + esc(spec.tick(t, scale)) + "</text>";
  });
  // The hovered run's column, behind the bars.
  out += '<rect class="rc-hl" x="0" y="' + (RC_PAD_T - 6) + '" width="' + rcF(g.slot) + '" height="' + (RC_PLOT_H + 6) +
         '" rx="3" visibility="hidden"></rect>';
  for (var i = 0; i < runs.length; i++) {
    var x = RC_PAD_L + g.slot * i + (g.slot - g.bar) / 2;
    var segs = values[i];
    if (!segs) {
      var cx = rcF(RC_PAD_L + g.slot * (i + 0.5));
      out += '<line class="rc-missing" data-i="' + i + '" x1="' + cx + '" y1="' + (g.base + 3) + '" x2="' + cx + '" y2="' + (g.base + 9) + '"></line>';
      continue;
    }
    var drawn = segs.filter(function (s) { return s.v > 0; });
    var total = drawn.reduce(function (s, seg) { return s + seg.v; }, 0);
    // A recorded value too small to see still gets a 1px bar: recorded is not missing.
    var full = Math.max(total > 0 ? 1 : 0, heightOf(total));
    spans.push([x, x + g.bar, g.base - Math.max(1, full)]);
    if (!drawn.length) {
      out += '<path class="rc-mark ' + segs[0].cls + '" data-i="' + i + '" d="' + rcBarPath(x, g.base - 1, g.bar, 1, false) + '"></path>';
      continue;
    }
    var hs = drawn.map(function (seg) { return heightOf(seg.v); });
    var sum = hs.reduce(function (s, h) { return s + h; }, 0);
    if (sum < full) hs[hs.length - 1] += full - sum;
    var cur = g.base;
    for (var k = 0; k < drawn.length; k++) {
      var top = cur - hs[k];
      // The segment above another gives up its bottom 2px to the surface gap.
      var gap = k > 0 ? Math.min(RC_GAP, Math.max(0, hs[k] - 1)) : 0;
      out += '<path class="rc-mark ' + drawn[k].cls + '" data-i="' + i + '" d="' +
             rcBarPath(x, top, g.bar, Math.max(0.5, hs[k] - gap), k === drawn.length - 1) + '"></path>';
      cur = top;
    }
  }
  out += '<line class="rc-base" x1="' + RC_PAD_L + '" y1="' + g.base + '" x2="' + rcF(RC_PAD_L + g.plotW) + '" y2="' + g.base + '"></line>';
  if (spec.reference === "median") {
    var known = values.filter(Boolean).map(function (s) { return s[0].v; }).sort(function (a, b) { return a - b; });
    if (known.length > 1) {
      var median = known[Math.floor(known.length / 2)];
      var lineY = yOf(median);
      var my = rcF(lineY);
      var text = "median " + fmt.duration(median);
      var place = rcRefLabelSpot(spans, RC_PAD_L, RC_PAD_L + g.plotW, text, lineY);
      out += '<line class="rc-ref" x1="' + RC_PAD_L + '" y1="' + my + '" x2="' + rcF(RC_PAD_L + g.plotW) + '" y2="' + my + '"></line>' +
             '<text class="rc-ref-text" data-place="' + place.where + '" x="' + rcF(place.x) + '" y="' + rcF(place.y) +
             '" text-anchor="end">' + esc(text) + "</text>";
    }
  }
  out += rcXLabels(runs, g);
  return '<svg class="rc-svg" viewBox="0 0 ' + rcF(g.width) + " " + g.height + '" width="' + rcF(g.width) +
         '" height="' + g.height + '" aria-hidden="true">' + out + "</svg>";
}

function rcOutcomeGeometry(parts, width) {
  var shown = parts.filter(function (p) { return p.count > 0; });
  var total = shown.reduce(function (s, p) { return s + p.count; }, 0);
  var gaps = RC_GAP * Math.max(0, shown.length - 1);
  var usable = Math.max(10, width - gaps);
  var x = 0;
  return shown.map(function (p) {
    var w = Math.max(2, (p.count / total) * usable);
    var box = { part: p, x: x, w: w, share: p.count / total, total: total };
    x += w + RC_GAP;
    return box;
  });
}

function rcOutcomeSvg(parts, width) {
  var boxes = rcOutcomeGeometry(parts, width);
  var out = "";
  boxes.forEach(function (b, i) {
    out += '<rect class="rc-mark rc-oc-' + b.part.key + '" data-i="' + i + '" x="' + rcF(b.x) + '" y="0" width="' +
           rcF(b.w) + '" height="' + RC_SEG_H + '" rx="4"></rect>';
    var text = Math.round(b.share * 100) + "%";
    // Printed inside only where it fits with room on both sides; else the tooltip and legend carry it.
    if (b.w >= text.length * 7.5 + 16) {
      out += '<text class="rc-seg-text" x="' + rcF(b.x + 8) + '" y="' + (RC_SEG_H / 2 + 4.5) + '">' + text + "</text>";
    }
  });
  return '<svg class="rc-svg" viewBox="0 0 ' + rcF(width) + " " + RC_SEG_H + '" width="' + rcF(width) +
         '" height="' + RC_SEG_H + '" aria-hidden="true">' + out + "</svg>";
}

/* --- the tooltip --------------------------------------------------------------------------- */

function rcTipNode(rows, title, meta, hint) {
  var tip = document.createElement("div");
  tip.className = "rc-tip";
  // Line keys only when some row names a series; then every row keeps the column, aligned.
  var keyed = rows.some(function (row) { return row.key; });
  rows.forEach(function (row) {
    var line = document.createElement("div");
    line.className = "rc-tip-row" + (row.strong ? " rc-tip-strong" : "");
    if (keyed) {
      var key = document.createElement("span");
      key.className = "rc-tip-key" + (row.key ? " " + row.key : "");
      line.appendChild(key);
    }
    if (row.value) {
      var value = document.createElement("b");
      value.textContent = row.value;
      line.appendChild(value);
    }
    if (row.label) {
      var label = document.createElement("span");
      label.textContent = row.label;
      line.appendChild(label);
    }
    tip.appendChild(line);
  });
  if (title) {
    var name = document.createElement("div");
    name.className = "rc-tip-title";
    name.textContent = title;
    tip.appendChild(name);
  }
  if (meta) {
    var sub = document.createElement("div");
    sub.className = "rc-tip-meta";
    sub.textContent = meta;
    tip.appendChild(sub);
  }
  if (hint) {
    var foot = document.createElement("div");
    foot.className = "rc-tip-hint";
    foot.textContent = hint;
    tip.appendChild(foot);
  }
  return tip;
}

/* Beside the anchor, flipped to the other side when it would leave the card, and above or
 * below it when neither side has room (a phone). */
function rcPlaceTip(plot, tip, ax, ay, below) {
  var pw = plot.clientWidth, ph = plot.clientHeight;
  var tw = tip.offsetWidth, th = tip.offsetHeight;
  var x, y;
  if (below) {
    tip.style.left = Math.round(Math.max(0, Math.min(pw - tw, ax - tw / 2))) + "px";
    tip.style.top = Math.round(ay) + "px";
    return;
  }
  if (ax + 14 + tw <= pw) x = ax + 14;
  else if (ax - 14 - tw >= 0) x = ax - 14 - tw;
  else {
    x = Math.max(0, Math.min(pw - tw, ax - tw / 2));
    y = ay - th - 12 >= -RC_PAD_T ? ay - th - 12 : ay + 16;
  }
  if (y === undefined) y = Math.max(-RC_PAD_T, Math.min(ph - th, ay - th / 2));
  tip.style.left = Math.round(x) + "px";
  tip.style.top = Math.round(y) + "px";
}

/* --- behaviour ----------------------------------------------------------------------------- */

function rcOpenRun(run) {
  location.hash = "#/runs/" + encodeURIComponent(run.session_id);
}

/* Mount the charts runsChartsHtml drew into `root`. `runs` is newest first, as the list has
 * it; `options.onFilter(status)` applies a status filter (the outcome bar's click). */
function mountRunsCharts(root, runs, options) {
  if (!root) return null;
  options = options || {};
  var all = runs.slice().reverse();
  var group = { root: root, all: all, plotted: all, active: null, source: null, charts: [], width: 0 };
  root.querySelectorAll(".rc-plot").forEach(function (plot) {
    var kind = plot.getAttribute("data-plot");
    var chart = { kind: kind, plot: plot, card: plot.closest(".rc-card"), tip: null, active: null, boxes: null,
                  live: plot.parentNode.querySelector(".rc-sr"), pointer: "mouse" };
    group.charts.push(chart);
    rcWire(group, chart, options);
  });
  rcDraw(group);
  if (window.ResizeObserver) {
    var pending = false;
    var observer = new ResizeObserver(function () {
      if (!root.isConnected) { observer.disconnect(); return; }
      if (pending) return;
      pending = true;
      requestAnimationFrame(function () { pending = false; if (root.isConnected) rcDraw(group); });
    });
    observer.observe(root);
    group.observer = observer;
  }
  root.__runsCharts = group;
  return group;
}

/* Draw every chart at its plot's width. The bar charts share one set of plotted runs: as
 * many of the newest as fit RC_MIN_SLOT px each in the narrowest of them. */
function rcDraw(group) {
  var bars = group.charts.filter(function (c) { return c.kind !== "outcomes"; });
  var widths = group.charts.map(function (c) { return c.plot.clientWidth; });
  var key = widths.join(",");
  if (key === group.width) return;
  group.width = key;
  if (bars.length) {
    var narrowest = Math.min.apply(null, bars.map(function (c) { return c.plot.clientWidth; }));
    var fit = Math.max(10, Math.floor((narrowest - RC_PAD_L - RC_PAD_R) / RC_MIN_SLOT));
    group.plotted = group.all.length > fit ? group.all.slice(-fit) : group.all;
  }
  group.charts.forEach(function (chart) {
    var width = chart.plot.clientWidth;
    if (!width) return;
    if (chart.kind === "outcomes") {
      chart.parts = rcOutcomeParts(group.all);
      chart.boxes = rcOutcomeGeometry(chart.parts, width);
      chart.plot.innerHTML = rcOutcomeSvg(chart.parts, width);
    } else {
      chart.plot.innerHTML = rcBarSvg(chart.kind, group.plotted, width);
      var note = chart.card.querySelector(".rc-note");
      if (note) {
        var cut = group.all.length - group.plotted.length;
        note.hidden = !cut;
        note.textContent = cut ? "Showing the newest " + group.plotted.length + " of " + group.all.length +
          " loaded runs at this width; the table view has every one." : "";
      }
    }
    chart.tip = null;
  });
  // Keep what was highlighted across a redraw (a resize mid-hover).
  if (group.active !== null && group.active < group.plotted.length) rcActivate(group, group.source, group.active, false);
  group.charts.forEach(function (c) {
    if (c.kind === "outcomes" && c.active !== null) rcActivateOutcome(c, c.active, document.activeElement === c.plot);
  });
}

function rcIndexAt(group, chart, clientX, clientY) {
  var rect = chart.plot.getBoundingClientRect();
  var x = clientX - rect.left, y = clientY - rect.top;
  if (chart.kind === "outcomes") {
    if (y < -4 || y > RC_SEG_H + 4) return null;
    for (var i = 0; i < chart.boxes.length; i++) {
      var b = chart.boxes[i];
      if (x >= b.x - RC_GAP / 2 && x < b.x + b.w + RC_GAP / 2) return i;
    }
    return null;
  }
  var g = rcGeometry(rect.width, group.plotted.length);
  if (x < RC_PAD_L || x >= RC_PAD_L + g.plotW || y < 0 || y > g.height) return null;
  return Math.max(0, Math.min(group.plotted.length - 1, Math.floor((x - RC_PAD_L) / g.slot)));
}

function rcWire(group, chart, options) {
  var plot = chart.plot;
  var isOutcomes = chart.kind === "outcomes";
  var count = function () { return isOutcomes ? (chart.boxes || []).length : group.plotted.length; };
  var show = function (i, withTip) {
    if (isOutcomes) rcActivateOutcome(chart, i, withTip);
    else rcActivate(group, chart, i, withTip);
  };
  var clear = function () {
    if (isOutcomes) rcClearOutcome(chart);
    else rcClear(group);
  };
  var open = function (i) {
    if (isOutcomes) {
      var part = chart.boxes[i] && chart.boxes[i].part;
      if (part && part.filter && options.onFilter) options.onFilter(part.filter);
    } else if (group.plotted[i]) {
      rcOpenRun(group.plotted[i]);
    }
  };
  plot.addEventListener("pointerdown", function (event) { chart.pointer = event.pointerType || "mouse"; });
  plot.addEventListener("pointermove", function (event) {
    if (event.pointerType === "touch") return;
    var i = rcIndexAt(group, chart, event.clientX, event.clientY);
    if (i === null) { if (document.activeElement !== plot) clear(); return; }
    var current = isOutcomes ? chart.active : (group.source === chart ? group.active : null);
    if (i !== current) show(i, true);
  });
  plot.addEventListener("pointerleave", function () {
    if (document.activeElement !== plot) clear();
  });
  plot.addEventListener("click", function (event) {
    var i = rcIndexAt(group, chart, event.clientX, event.clientY);
    if (i === null) return;
    var current = isOutcomes ? chart.active : (group.source === chart ? group.active : null);
    // On touch the first tap shows the tooltip; a second tap on the same run opens it.
    if (chart.pointer === "touch" && i !== current) { show(i, true); return; }
    open(i);
  });
  plot.addEventListener("focus", function () {
    // A click or tap focuses the plot too; only keyboard focus picks a run by itself.
    var keyboard = true;
    try { keyboard = plot.matches(":focus-visible"); } catch (err) { keyboard = true; }
    if (!keyboard) return;
    var n = count();
    if (!n) return;
    var current = isOutcomes ? chart.active : (group.source === chart ? group.active : null);
    show(current !== null && current < n ? current : n - 1, true);
    rcAnnounce(group, chart);
  });
  plot.addEventListener("blur", function () { clear(); });
  plot.addEventListener("keydown", function (event) {
    var n = count();
    if (!n) return;
    var current = isOutcomes ? chart.active : (group.source === chart ? group.active : null);
    if (current === null) current = n - 1;
    var next = null;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") next = Math.min(n - 1, current + 1);
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = Math.max(0, current - 1);
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = n - 1;
    else if (event.key === "PageUp") next = Math.max(0, current - 10);
    else if (event.key === "PageDown") next = Math.min(n - 1, current + 10);
    else if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(current); return; }
    else if (event.key === "Escape") { if (chart.tip) chart.tip.hidden = true; return; }
    if (next === null) return;
    event.preventDefault();
    show(next, true);
    rcAnnounce(group, chart);
  });
}

function rcAnnounce(group, chart) {
  if (!chart.live || !chart.tip) return;
  chart.live.textContent = chart.tip.textContent ? Array.prototype.map.call(chart.tip.children, function (node) {
    return node.textContent;
  }).join(". ") : "";
}

/* Highlight run `i` in every bar chart; the tooltip shows only in the chart it came from. */
function rcActivate(group, source, i, withTip) {
  group.active = i;
  group.source = source;
  var run = group.plotted[i];
  group.charts.forEach(function (chart) {
    if (chart.kind === "outcomes") return;
    var svg = chart.plot.querySelector("svg");
    if (!svg) return;
    var g = rcGeometry(chart.plot.clientWidth, group.plotted.length);
    var hl = svg.querySelector(".rc-hl");
    hl.setAttribute("x", rcF(RC_PAD_L + g.slot * i));
    hl.setAttribute("visibility", "visible");
    svg.classList.add("has-active");
    svg.querySelectorAll(".is-active").forEach(function (node) { node.classList.remove("is-active"); });
    svg.querySelectorAll('[data-i="' + i + '"]').forEach(function (node) { node.classList.add("is-active"); });
    if (chart !== source) { if (chart.tip) chart.tip.hidden = true; return; }
    if (!withTip) return;
    var spec = RC_SPECS[chart.kind];
    var meta = [run.agent, rcStatusWord(run), rcWhen(rcStamp(run))].filter(Boolean).join(" · ");
    var tip = rcTipNode(spec.rows(run), fmt.truncate(run.task || run.session_id, 90), meta,
                        chart.pointer === "touch" ? "Tap again to open the run" : "Click or press Enter to open the run");
    if (chart.tip) chart.tip.remove();
    chart.tip = tip;
    chart.plot.appendChild(tip);
    // The anchor: the top of the run's bar, or the baseline for a missing run.
    var marks = svg.querySelectorAll('.rc-mark[data-i="' + i + '"]');
    var top = g.base;
    marks.forEach(function (m) { var box = m.getBBox(); if (box.y < top) top = box.y; });
    rcPlaceTip(chart.plot, tip, RC_PAD_L + g.slot * (i + 0.5) + Math.min(g.bar, 12) / 2, top);
  });
}

function rcClear(group) {
  group.active = null;
  group.source = null;
  group.charts.forEach(function (chart) {
    if (chart.kind === "outcomes") return;
    var svg = chart.plot.querySelector("svg");
    if (svg) {
      svg.classList.remove("has-active");
      svg.querySelectorAll(".is-active").forEach(function (node) { node.classList.remove("is-active"); });
      var hl = svg.querySelector(".rc-hl");
      if (hl) hl.setAttribute("visibility", "hidden");
    }
    if (chart.tip) { chart.tip.remove(); chart.tip = null; }
  });
}

function rcActivateOutcome(chart, i, withTip) {
  var box = chart.boxes && chart.boxes[i];
  if (!box) return;
  chart.active = i;
  var svg = chart.plot.querySelector("svg");
  svg.classList.add("has-active");
  svg.querySelectorAll(".is-active").forEach(function (node) { node.classList.remove("is-active"); });
  svg.querySelectorAll('[data-i="' + i + '"]').forEach(function (node) { node.classList.add("is-active"); });
  if (!withTip) return;
  var p = box.part;
  var rows = [{ value: rcPlural(p.count, "run"), label: p.label, key: "rc-oc-" + p.key, strong: true },
              { value: Math.round(box.share * 100) + "%", label: "of " + rcPlural(box.total, "run") }];
  if (p.split) {
    if (p.split.refused) rows.push({ value: String(p.split.refused), label: "refused" });
    if (p.split.cancelled) rows.push({ value: String(p.split.cancelled), label: "cancelled" });
  }
  var hint = p.filter ? "Click or press Enter to list only " + p.label + " runs" :
    p.key === "none" ? "Killed or crashed before recording how it ended" : "";
  var tip = rcTipNode(rows, "", "", hint);
  if (chart.tip) chart.tip.remove();
  chart.tip = tip;
  chart.plot.appendChild(tip);
  rcPlaceTip(chart.plot, tip, box.x + box.w / 2, RC_SEG_H + 8, true);
}

function rcClearOutcome(chart) {
  chart.active = null;
  var svg = chart.plot.querySelector("svg");
  if (svg) {
    svg.classList.remove("has-active");
    svg.querySelectorAll(".is-active").forEach(function (node) { node.classList.remove("is-active"); });
  }
  if (chart.tip) { chart.tip.remove(); chart.tip = null; }
}
