/* Usage: what was used, what it cost and how close a limit is (#1272), over the usage ledger
 * for a rolling UTC window. The first screen draws `overview`, `limits` and `active_sessions`
 * of /api/usage; the full tables and the exports are under Details.
 *
 * Units stay apart: tokens, metered cost and the cost a harness reported are never added
 * together, and native calls, ACP turns and snapshots are different measures. The server says
 * which figure may lead (`overview.lead`): a token count most sessions never reported does not.
 * Unknown is drawn as unknown, never as 0. The numbers are a report and never a routing input. */

"use strict";

var USAGE_RANGES = ["24h", "7d", "30d"];

/* A tile's figure: the number large, a " known + N …" qualifier under it in the same text. */
function tileFigureHtml(text) {
  var at = String(text).indexOf(" known + ");
  return at < 0 ? esc(text) : esc(text.slice(0, at)) + ' <span class="tile-qual">' + esc(text.slice(at + 1)) + "</span>";
}

function costText(cost) {
  if (!cost || cost.state === "none") return "—";
  if (cost.state === "unknown") return "unknown";
  return fmt.cost(cost.known_usd) + (cost.state === "partial" ? " known + " + cost.unpriced_records + " unpriced" : "");
}

/* What the harnesses said their sessions cost: their own estimate, so it has its own line and
 * is never added to the metered cost above it. */
function reportedCostHtml(reported) {
  if (!reported || reported.state === "none") return "";
  var text = "Reported by the harness: " + (reported.state === "partial" ? "at least " : "") +
    (reported.state === "unknown" ? "unknown" : fmt.cost(reported.known_usd)) + " from " + reported.sessions +
    " session" + (reported.sessions === 1 ? "" : "s") +
    (reported.state === "partial" ? ", " + reported.sessions_unknown + " incomplete" : "");
  return '<div class="stat-sub" id="tile-cost-reported" title="' + esc(reported.note) + '">' + esc(text) + "</div>";
}

/* Tokens as the ledger recorded them. The statistics sum missing counts as 0, so the server
 * says per row whether its records carried any (`tokens_state`); unknown is never 0. */
function tokensText(m) {
  if (m.tokens_state === "none") return "—";
  if (m.tokens_state === "unknown") return "unknown";
  if (m.tokens_state === "partial") return fmt.tokens(m.total_tokens) + " known + " + m.tokens_unknown + " unrecorded";
  return fmt.tokens(m.total_tokens);
}

/* ACP usage is recorded as adapter snapshots until an adapter version is proved to report
 * per turn, so a 0 here means "not metered", not "no turns ran". */
function acpTurnsTile(s) {
  var reports = s.acp_reports || { snapshots: 0, sessions: 0, per_turn_metered: false };
  var value = reports.per_turn_metered || !reports.snapshots ? String(s.measures.acp_turns) : "not metered";
  var sub = reports.snapshots ? reports.snapshots + " adapter report(s) from " + reports.sessions +
    " session(s): running figures, never summed" : "";
  return '<div class="tile"><div class="tile-label">ACP turns</div><div class="tile-value" id="tile-acp">' + esc(value) + "</div>" +
    (sub ? '<div class="stat-sub" id="tile-acp-sub">' + esc(sub) + "</div>" : "") + "</div>";
}

var USAGE_RANGE_WORDS = { "24h": "24 hours", "7d": "7 days", "30d": "30 days" };

function usageRangeLinks(active) {
  return '<nav class="segments" aria-label="Period">' + USAGE_RANGES.map(function (r) {
    return '<a data-range="' + r + '" href="#/usage?range=' + r + '"' + (r === active ? ' aria-current="true"' : "") + ">" +
      USAGE_RANGE_WORDS[r] + "</a>";
  }).join("") + "</nav>";
}

function measureRowHtml(label, m) {
  return "<tr><td>" + label + '</td><td class="num" data-th="Native calls">' + esc(m.native_calls) +
    '</td><td class="num" data-th="ACP turns">' + esc(m.acp_turns) + '</td><td class="num" data-th="Tokens">' +
    esc(tokensText(m)) + '</td><td class="num" data-th="Cost">' + esc(costText(m.cost)) + "</td></tr>";
}

/* "1.2k tokens, 177ms"; "tokens unknown (not every call recorded tokens), 177ms". */
function medianCallText(s) {
  var tokens = s.median.tokens_per_native_call === null ? "— tokens"
    : s.measures.tokens_state === "known" ? fmt.tokens(s.median.tokens_per_native_call) + " tokens"
    : "tokens unknown (not every call recorded tokens)";
  return tokens + ", " + (s.median.native_call_duration_ms === null ? "—" : fmt.duration(s.median.native_call_duration_ms));
}

/* --- the figures of the first screen ------------------------------------------------------ */

function usageCount(n, word) { return n.toLocaleString("en-US") + " " + word + (n === 1 ? "" : "s"); }

/* Money to read at a glance; Details keeps every digit. */
function usageMoney(value) {
  if (value > 0 && value < 0.01) return "<$0.01";
  return "$" + value.toFixed(value >= 1000 ? 0 : 2).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function usageTokens(value) {
  return value >= 999.95e6 ? (value / 1e9).toFixed(1) + "B" : fmt.tokens(value);
}

/* The four measures a page can lead with, over any `overview` row (the total, a model, a day). */
var USAGE_LEADS = {
  tokens: { chart: "Tokens", text: usageTokens, noun: " tokens",
            value: function (m) { return m.tokens.known; }, state: function (m) { return m.tokens.state; } },
  reported: { chart: "Reported cost", text: usageMoney, noun: "",
              value: function (m) { return m.reported.known_usd; }, state: function (m) { return m.reported.state; } },
  metered: { chart: "Metered cost", text: usageMoney, noun: "",
             value: function (m) { return m.metered.known_usd; }, state: function (m) { return m.metered.state; } },
  sessions: { chart: "Sessions", text: String, noun: " sessions",
              value: function (m) { return m.sessions; }, state: function (m) { return m.sessions ? "known" : "none"; } }
};

/* "3.6M tokens", "at least $4.10", "not reported". */
function usageMeasureText(lead, m) {
  var state = lead.state(m);
  if (state === "none") return "nothing";
  if (state === "unknown") return "not reported";
  return (state === "partial" ? "at least " : "") + lead.text(lead.value(m)) + lead.noun;
}

function usageHarnessName(s, id) {
  if (id === "native") return "Garuda native";
  var row = (s.limits || []).filter(function (l) { return l.harness === id; })[0];
  return row ? row.name : id;
}

/* Who reported the cost: the harness by name when there is only one. */
function usageReporter(s) {
  var names = s.overview.harnesses.filter(function (h) { return h !== "native"; });
  return names.length === 1 ? usageHarnessName(s, names[0]) : "the harnesses";
}

/* What the large figure leaves out, or "" when it is whole. */
function usageLeadNote(s) {
  var o = s.overview, t = o.tokens, r = o.reported;
  if (o.lead === "tokens" && t.state === "partial") {
    return "Not complete: " + [t.sessions_none ? t.sessions_none + " of " + usageCount(o.sessions, "session") + " reported no tokens" : "",
      t.sessions_partial ? t.sessions_partial + (t.sessions_none ? "" : " of " + usageCount(o.sessions, "session")) + " only part of theirs" : ""]
      .filter(Boolean).join(", ") + ".";
  }
  if (o.lead === "reported") {
    return (o.harnesses.filter(function (h) { return h !== "native"; }).length === 1 ? "Its own estimate" : "Their own estimates") + ", not a bill." + (r.state === "partial"
      ? " Not complete: " + r.sessions_unknown + " of " + usageCount(r.sessions, "session") + " gave no final cost." : "");
  }
  if (o.lead === "metered" && o.metered.state === "partial") {
    return "Not complete: " + usageCount(o.metered.unpriced_records, "native call") + " had no price.";
  }
  if (o.lead === "sessions") return "They reported neither tokens nor cost.";
  return "";
}

function usageLeadHtml(s, range) {
  var o = s.overview, lead = USAGE_LEADS[o.lead], span = " in the last " + USAGE_RANGE_WORDS[range];
  if (!lead) {
    return '<header class="lead"><p class="lead-line"><span>Nothing ran' + esc(span) + ".</span></p></header>";
  }
  var least = lead.state(o) === "partial" ? "at least, " : "";
  var unit = { tokens: "tokens recorded" + span, sessions: (o.sessions === 1 ? "session" : "sessions") + span,
               reported: least + "reported by " + usageReporter(s) + span, metered: least + "metered" + span }[o.lead];
  var note = usageLeadNote(s);
  return '<header class="lead"><div class="lead-figure" id="usage-lead" data-lead="' + esc(o.lead) + '" data-state="' + esc(lead.state(o)) + '">' +
    esc(lead.text(lead.value(o))) + '</div><p class="lead-unit">' + esc(unit) + "</p>" +
    (note ? '<p class="lead-sub" id="usage-lead-note">' + esc(note) + "</p>" : "") + "</header>";
}

function usageFactHtml(id, name, text, note) {
  return '<div id="' + id + '"><dt>' + esc(name) + "</dt><dd" + (text === "unknown" ? " data-unknown" : "") + ">" + esc(text) + "</dd>" +
    (note ? '<dd class="fact-note">' + esc(note) + "</dd>" : "") + "</div>";
}

function usageFactsHtml(s) {
  var o = s.overview, m = s.measures, out = "";
  if (o.lead !== "tokens" && o.lead !== "none") {
    out += usageFactHtml("fact-tokens", "tokens recorded", o.tokens.known === null ? "unknown" : usageTokens(o.tokens.known),
      o.tokens.state === "partial" ? "from " + (o.sessions - o.tokens.sessions_none) + " of " + usageCount(o.sessions, "session") : "");
  }
  if (o.lead !== "metered" && o.metered.state !== "none") {
    out += usageFactHtml("fact-metered", "metered cost", o.metered.known_usd === null ? "unknown" : usageMoney(o.metered.known_usd),
      o.metered.unpriced_records ? (o.metered.known_usd === null ? "" : "at least: ") + usageCount(o.metered.unpriced_records, "native call") + " had no price" : "native calls");
  }
  if (o.lead !== "reported" && o.reported.state !== "none") {
    out += usageFactHtml("fact-reported", "reported cost", o.reported.known_usd === null ? "unknown" : usageMoney(o.reported.known_usd),
      o.reported.state === "known" ? "by " + usageReporter(s) + ", not metered"
        : (o.reported.known_usd === null ? "" : "at least: ") + o.reported.sessions_unknown + " of " + usageCount(o.reported.sessions, "session") + " gave no final cost");
  }
  var counted = m.native_calls + m.acp_turns;
  if (counted) {
    out += usageFactHtml("fact-cache", "read from cache", m.cache_hit_rate === null ? "unknown" : Math.round(m.cache_hit_rate * 100) + "%",
      m.cache_hit_rate !== null && m.cache_read_unknown ? m.cache_read_unknown + " of " + counted + " calls did not say" : "");
  }
  if (o.native) {
    out += usageFactHtml("fact-speed", "tokens, native calls", o.speed ? (o.speed.tokens_per_second < 10 ? o.speed.tokens_per_second.toFixed(1)
      : Math.round(o.speed.tokens_per_second)) + "/s" : "unknown", o.speed ? "last " + usageCount(o.speed.records, "call") : "");
  }
  return '<dl class="facts" id="usage-facts">' + out +
    usageFactHtml("fact-active", s.active_sessions === 1 ? "active session" : "active sessions", String(s.active_sessions), "now") + "</dl>";
}

/* --- the split by model --------------------------------------------------------------------- */

/* A model id is often provider/vendor/model: its last part, unless two models share it. */
function usageModelNames(s) {
  var tails = {};
  s.overview.models.forEach(function (m) { if (m.model) { var t = m.model.split("/").pop(); tails[t] = (tails[t] || 0) + 1; } });
  return function (m) {
    if (!m.model) return usageHarnessName(s, m.harnesses[0]) + ", model not named";
    var tail = m.model.split("/").pop();
    return tail && tails[tail] === 1 ? tail : m.model;
  };
}

/* {parts: [{name, title, cls, value, text}], missing: [model row]}: five models by size, the rest
 * together, and those with work but no figure apart. */
function usageSplit(s) {
  var lead = USAGE_LEADS[s.overview.lead], nameOf = usageModelNames(s);
  if (!lead) return { parts: [], missing: [] };
  var known = s.overview.models.filter(function (m) { return typeof lead.value(m) === "number" && lead.state(m) !== "none"; })
    .sort(function (a, b) { return lead.value(b) - lead.value(a); });
  var parts = known.slice(0, 5).map(function (m, i) {
    return { name: nameOf(m), title: m.model || "", cls: "s" + (i + 1), value: lead.value(m), partial: lead.state(m) === "partial" };
  });
  var rest = known.slice(5);
  if (rest.length) {
    parts.push({ name: rest.length === 1 ? "1 other model" : rest.length + " other models", title: rest.map(nameOf).join(", "), cls: "s-rest",
                 value: rest.reduce(function (sum, m) { return sum + lead.value(m); }, 0),
                 partial: rest.some(function (m) { return lead.state(m) === "partial"; }) });
  }
  parts.forEach(function (p) {
    p.text = (p.partial ? "at least " : "") + (lead === USAGE_LEADS.sessions ? usageCount(p.value, "session") : lead.text(p.value));
  });
  return { parts: parts, missing: s.overview.models.filter(function (m) { return lead.state(m) === "unknown"; })
    .map(function (m) { return { name: nameOf(m), title: m.model || "", sessions: m.sessions }; }) };
}

/* A box with only the outer corners of the bar rounded. */
function usageBarPath(x, w, h, left, right) {
  var l = Math.min(left ? 8 : 0, w), r = Math.min(right ? 8 : 0, w - l);
  return "M" + (x + l).toFixed(1) + " 0H" + (x + w - r).toFixed(1) + (r ? "a" + r + " " + r + " 0 0 1 " + r + " " + r : "") + "V" + (h - r) +
    (r ? "a" + r + " " + r + " 0 0 1 -" + r + " " + r : "") + "H" + (x + l).toFixed(1) +
    (l ? "a" + l + " " + l + " 0 0 1 -" + l + " -" + l : "") + "V" + l + (l ? "a" + l + " " + l + " 0 0 1 " + l + " -" + l : "") + "z";
}

function usageSplitSvg(split, width) {
  var parts = split.parts.filter(function (p) { return p.value > 0; });
  var total = parts.reduce(function (sum, p) { return sum + p.value; }, 0);
  var gap = split.missing.length ? 64 : 0, x = 0, out = "";
  var room = width - gap - 2 * Math.max(0, parts.length - 1);
  // A sliver still shows as 3px; the large parts give up what it takes.
  var small = parts.filter(function (p) { return p.value / total * room < 3; });
  var share = total - small.reduce(function (sum, p) { return sum + p.value; }, 0);
  parts.forEach(function (p, i) {
    var w = p.value / total * room < 3 ? 3 : p.value / share * (room - 3 * small.length);
    out += '<path class="' + p.cls + '" d="' + usageBarPath(x, w, 40, i === 0, !gap && i === parts.length - 1) + '"><title>' + esc(p.name + ": " + p.text) + "</title></path>";
    x += w + 2;
  });
  if (!parts.length && !gap) out = '<path class="fig-track" d="' + usageBarPath(0, width, 40, true, true) + '"></path>';
  if (gap) {
    var left = parts.length ? width - gap + 2 : 1, wide = parts.length ? gap - 3 : width - 2;
    out += '<rect class="fig-unknown" x="' + left + '" y="1" width="' + wide + '" height="38" rx="8"><title>' +
      esc(split.missing.map(function (m) { return m.name; }).join(", ") + ": not reported") + '</title></rect><text text-anchor="middle" x="' + (left + wide / 2) + '" y="24">?</text>';
  }
  return '<svg class="fig" height="40" viewBox="0 0 ' + width + ' 40" aria-hidden="true">' + out + "</svg>";
}

/* The names and numbers of the bar: what a reader who does not see it gets. */
function usageKeyHtml(split, what) {
  var rows = split.parts.map(function (p) {
    return '<li><span class="key-mark ' + p.cls + '"></span><span class="usage-model" title="' + esc(p.title) + '">' + esc(p.name) + "</span> <b>" + esc(p.text) + "</b></li>";
  });
  var missing = split.missing.length > 3
    ? [{ name: split.missing.length + " models", title: split.missing.map(function (m) { return m.name; }).join(", "),
         sessions: 0 }] : split.missing;
  missing.forEach(function (m) {
    rows.push('<li><span class="key-mark unknown"></span><span class="usage-model" title="' + esc(m.title) + '">' + esc(m.name) + "</span> <b>not reported</b>" +
      (m.sessions ? ", " + esc(usageCount(m.sessions, "session")) : "") + "</li>");
  });
  return rows.length ? '<ul class="key" id="usage-key" aria-label="' + esc(what) + ' by model">' + rows.join("") + "</ul>" : "";
}

/* --- limits ----------------------------------------------------------------------------------- */

/* A reset time in the reader's own time: "18:40", "Mon 09:00", "Jan 4". */
function usageClock(epoch) {
  var at = new Date(epoch * 1000), away = epoch - Date.now() / 1000;
  var time = at.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  if (at.toDateString() === new Date().toDateString()) return time;
  return away < 6 * 86400 ? at.toLocaleDateString("en-US", { weekday: "short" }) + " " + time
    : at.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

var USAGE_LIMIT_WORDS = { available: "Available", near: "Close to the limit", reached: "Limit reached" };

function usageWindowHtml(w) {
  var of = w.label ? " <small>of " + esc(w.label) + "</small>" : "", side = "", html;
  if (typeof w.left_fraction === "number") {
    var pct = w.left_fraction > 0 && w.left_fraction < 0.01 ? "<1" : String(Math.floor(w.left_fraction * 100));
    html = "<span>" + esc(pct) + "% left" + of + '</span><svg class="fig meter" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">' +
      '<rect class="fig-track" width="100" height="8"></rect><rect class="' + (w.left_fraction < 0.25 ? "fig-low" : "fig-fill") +
      '" width="' + (w.left_fraction * 100).toFixed(1) + '" height="8"></rect></svg>';
  } else if (w.passed) {
    html = "<span>Not read since it reset" + of + "</span>";
  } else {
    var word = USAGE_LIMIT_WORDS[w.status] || (w.status ? String(w.status).replace(/_/g, " ") : "Unknown");
    html = '<span data-limit="' + esc(w.status || "unknown") + '">' + esc(word) + " <small>" + (w.label ? esc(w.label) + ", " : "") +
      "no percentage given</small></span>";
  }
  if (w.resets_at) side = (w.passed ? "reset " : "resets ") + usageClock(w.resets_at);
  return '<div class="usage-window">' + html + (side ? '<span class="usage-reset" title="' + esc(new Date(w.resets_at * 1000).toLocaleString()) + '">' + esc(side) + "</span>" : "") + "</div>";
}

function usageLimitRowHtml(row) {
  // The tightest windows first; a harness with many keeps the rest on its own page.
  var windows = row.windows.slice().sort(function (a, b) {
    var left = function (w) { return w.status === "reached" ? -1 : typeof w.left_fraction === "number" ? w.left_fraction : 2; };
    return left(a) - left(b);
  });
  var known = windows.some(function (w) { return w.status || w.passed; });
  var body = known ? windows.slice(0, 2).map(usageWindowHtml).join("") + (windows.length > 2
      ? '<a href="#/providers">' + esc(usageCount(windows.length - 2, "more window")) + "</a>" : "")
    : '<div class="usage-window"><span data-limit="unknown">Unknown <small>' + esc(row.reason || "no reading") + "</small></span></div>";
  return '<li class="usage-limit" data-harness="' + esc(row.harness) + '"><div><b>' + esc(row.name) + "</b>" +
    (row.observed_at ? "<small>read " + esc(ageText(row.age_seconds)) + "</small>" : "") + "</div><div>" + body +
    (row.logged_out ? '<a href="#/connections">Logged out: log in on Connections</a>' : "") + "</div></li>";
}

function usageLimitsHtml(s) {
  var rows = s.limits || [];
  return '<section class="panel" id="usage-limits"><div class="section-head"><h2>Limits</h2><span class="meta">last recorded readings</span>' +
    '<a href="#/connections">Check again on Connections</a></div>' +
    (rows.length ? "<ul>" + rows.map(usageLimitRowHtml).join("") + "</ul>" : '<p class="meta">No harness has run or reported a limit in the last 30 days.</p>') + "</section>";
}

/* --- activity per day or hour (UTC) -------------------------------------------------------------- */

function usageBucketName(bucket, seconds, last) {
  if (seconds < 86400) return new Date(bucket.start * 1000).toISOString().slice(11, 16);
  if (last) return "Today";
  return new Date(bucket.start * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}

function usageBucketText(s, i) {
  var o = s.overview, b = o.buckets[i], lead = USAGE_LEADS[o.lead], hourly = o.bucket_seconds < 86400;
  var name = (hourly ? b.date.slice(5) + " " : "") + usageBucketName(b, o.bucket_seconds, i === o.buckets.length - 1);
  return name + ": " + usageMeasureText(lead, b) + (b.sessions && o.lead !== "sessions" ? ", " + usageCount(b.sessions, "session") : "");
}

var USAGE_CHART_H = 212;

function usageChartSvg(s, width) {
  var o = s.overview, lead = USAGE_LEADS[o.lead], list = o.buckets, base = USAGE_CHART_H - 26, room = base - 22;
  var top = Math.max.apply(null, list.map(function (b) { return lead.value(b) || 0; })), slot = width / list.length;
  var bar = Math.max(3, Math.min(46, slot * 0.66)), every = Math.ceil((o.bucket_seconds < 86400 ? 50 : 56) / slot), marked = false;
  var out = '<path class="fig-axis" d="M0 ' + base + ".5H" + width + '"></path>';
  list.forEach(function (b, i) {
    var state = lead.state(b), value = lead.value(b), x = slot * i + (slot - bar) / 2, mid = slot * i + slot / 2, fromEnd = list.length - 1 - i;
    out += '<g data-i="' + i + '"><rect class="usage-hit" x="' + (slot * i).toFixed(1) + '" y="0" width="' + slot.toFixed(1) + '" height="' + base + '"></rect>';
    if (state === "unknown") {
      out += '<rect class="fig-unknown" x="' + (x + 0.5).toFixed(1) + '" y="' + (base - 26) + '" width="' + (bar - 1).toFixed(1) + '" height="25" rx="' + Math.min(5, bar / 3).toFixed(1) + '"></rect>';
      if (bar >= 12) out += '<text class="fig-value" text-anchor="middle" x="' + mid.toFixed(1) + '" y="' + (base - 9) + '">?</text>';
    } else if (state !== "none") {
      var h = top ? Math.max(value ? 2 : 0, value / top * room) : 0, r = Math.min(5, bar / 3, h);
      if (h) out += '<path class="fig-fill" d="M' + x.toFixed(1) + " " + base + "V" + (base - h + r).toFixed(1) + "q0-" + r + " " + r + "-" + r + "h" + (bar - 2 * r).toFixed(1) +
        "q" + r + " 0 " + r + " " + r + "V" + base + 'z"></path>';
      // The rest of a partly recorded day: a dashed cap of one size, never to scale.
      if (state === "partial") out += '<rect class="fig-unknown" x="' + (x + 0.5).toFixed(1) + '" y="' + (base - h - 10).toFixed(1) + '" width="' + (bar - 1).toFixed(1) + '" height="8" rx="2"></rect>';
      if (value === top && value && !marked) {
        marked = true;
        out += '<text class="fig-value" text-anchor="' + (mid < 24 ? "start" : mid > width - 24 ? "end" : "middle") + '" x="' + (mid < 24 ? 0 : mid > width - 24 ? width : mid).toFixed(1) +
          '" y="' + (base - h - (state === "partial" ? 14 : 7)).toFixed(1) + '">' + esc(lead.text(value)) + "</text>";
      }
    }
    // A label that would run over the left edge is left out.
    if (fromEnd % every === 0 && mid > 18) {
      out += '<text class="usage-tick" text-anchor="' + (fromEnd || slot > 44 ? "middle" : "end") + '" x="' + (fromEnd || slot > 44 ? mid : width).toFixed(1) + '" y="' + (USAGE_CHART_H - 6) + '">' +
        esc(usageBucketName(b, o.bucket_seconds, !fromEnd)) + "</text>";
    }
    out += "</g>";
  });
  return '<svg class="fig" height="' + USAGE_CHART_H + '" viewBox="0 0 ' + width + " " + USAGE_CHART_H + '" aria-hidden="true">' + out + "</svg>";
}

function usageChartHtml(s) {
  var o = s.overview, lead = USAGE_LEADS[o.lead], per = o.bucket_seconds < 86400 ? " per hour" : " per day";
  var short = o.buckets.filter(function (b) { return lead.state(b) === "unknown" || lead.state(b) === "partial"; }).length;
  return '<section class="panel" id="usage-chart"><div class="section-head"><h2>' + lead.chart + per + '</h2><span class="meta">UTC</span></div>' +
    '<p class="usage-read" id="usage-read" aria-live="polite"></p>' +
    '<div id="usage-plot" class="usage-plot" tabindex="0" role="group" aria-roledescription="chart" aria-label="' +
    esc(lead.chart + per + ", " + o.buckets.length + " bars. Use the arrow keys to read them.") + '"></div>' +
    (short ? '<p class="meta" id="usage-dashed"><span class="key-mark unknown"></span>Dashed: some or all of it was not reported</p>' : "") + "</section>";
}

/* Hover, tap or arrow keys: one bar is read out in the line above the chart. */
function mountUsageChart(s) {
  var plot = el("usage-plot"), read = el("usage-read"), last = s.overview.buckets.length - 1, at = -1;
  if (!plot) return;
  var rest = "Pick a bar to read it";
  read.textContent = rest;
  drawFitted(plot, function (width) { return usageChartSvg(s, width); });
  function show(i) {
    at = i;
    var on = plot.querySelector("g[data-on]"), next = i < 0 ? null : plot.querySelector('g[data-i="' + i + '"]');
    if (on) on.removeAttribute("data-on");
    if (next) next.setAttribute("data-on", "");
    read.textContent = i < 0 ? rest : usageBucketText(s, i);
  }
  function under(event) {
    var g = event.target.closest && event.target.closest("g[data-i]");
    if (g && Number(g.getAttribute("data-i")) !== at) show(Number(g.getAttribute("data-i")));
  }
  plot.addEventListener("pointermove", under);
  plot.addEventListener("pointerdown", under);
  plot.addEventListener("pointerleave", function (event) { if (event.pointerType === "mouse" && document.activeElement !== plot) show(-1); });
  plot.addEventListener("focus", function () { if (at < 0) show(last); });
  plot.addEventListener("blur", function () { show(-1); });
  plot.addEventListener("keydown", function (event) {
    var to = { ArrowLeft: Math.max(0, at - 1), ArrowRight: Math.min(last, at + 1), Home: 0, End: last }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    show(to);
  });
}

/* --- all time ---------------------------------------------------------------------------------------- */

function usageDate(iso) {
  return new Date(iso + "T00:00:00Z").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
}

/* The ledger keeps 13 months, so "all time" begins at its first record and says so. */
function usageHistoryHtml(h) {
  if (!h.since) return "";
  var byTokens = h.ranked_by === "tokens", day = h.busiest_day, model = h.top_model;
  function amount(g) { return byTokens ? usageTokens(g.tokens) + " tokens" : usageCount(g.sessions, "session"); }
  function row(name, value, note) { return "<div><dt>" + esc(name) + "</dt><dd>" + value + (note ? " <small>" + esc(note) + "</small>" : "") + "</dd></div>"; }
  return '<div class="section-head"><h2>Since ' + esc(usageDate(h.since)) + '</h2><span class="meta">everything still on record; ' + esc(h.keep_months) + " months are kept</span></div><dl>" +
    row("Busiest day", esc(usageDate(day.date)), amount(day)) +
    row("Most used model", model ? '<span title="' + esc(model.model) + '">' + esc(model.model.split("/").pop() || model.model) + "</span>" : "unknown", model ? amount(model) : "") +
    row("Days with work", esc(h.days_with_work + " of " + h.days)) +
    row("Tokens recorded", h.tokens === null ? "unknown" : esc(usageTokens(h.tokens)),
        h.sessions_without_tokens ? h.sessions_without_tokens + " of " + usageCount(h.sessions, "session") + " reported none" : usageCount(h.sessions, "session")) + "</dl>";
}

function loadUsageHistory() {
  var host = el("usage-history");
  return api("/api/usage/history").then(function (h) { host.innerHTML = usageHistoryHtml(h); }).catch(function (err) {
    if (isSuperseded(err)) return;
    host.innerHTML = '<p class="meta">All-time figures could not be read: ' + esc(err.message) + "</p>";
  });
}

/* --- Details: every table, the spend limits and the exports ------------------------------------------------ */

var USAGE_NONE = '<p class="stat-sub">No usage in this range.</p>';

function usageTable(id, rows, nameOf) {
  if (!rows.length) return USAGE_NONE;
  return '<div class="table-wrap"><table class="table table-stack" id="' + id + '"><thead><tr><th>Name</th><th class="num">Native calls</th><th class="num">ACP turns</th>' +
    '<th class="num">Tokens</th><th class="num">Cost</th></tr></thead><tbody>' +
    rows.map(function (r) { return measureRowHtml(esc(nameOf(r)), r); }).join("") + "</tbody></table></div>";
}

/* The chart and the split bar as rows: every measure of every day or hour, and of every model. */
function usageOverviewTable(id, head, rows) {
  if (!rows.length) return USAGE_NONE;
  function cell(name, lead, m) {
    return '<td class="num" data-th="' + name + '">' + esc(lead.state(m) === "none" ? "—" : lead.state(m) === "unknown" ? "unknown"
      : (lead.state(m) === "partial" ? "at least " : "") + (lead === USAGE_LEADS.tokens ? fmt.tokens(lead.value(m)) : fmt.cost(lead.value(m)))) + "</td>";
  }
  return '<div class="table-wrap"><table class="table table-stack" id="' + id + '"><thead><tr><th>' + head + '</th><th class="num">Sessions</th><th class="num">Tokens</th>' +
    '<th class="num">Metered cost</th><th class="num">Reported cost</th></tr></thead><tbody>' + rows.map(function (r) {
      return "<tr><td>" + esc(r.name) + '</td><td class="num" data-th="Sessions">' + esc(r.row.sessions) + "</td>" + cell("Tokens", USAGE_LEADS.tokens, r.row) +
        cell("Metered cost", USAGE_LEADS.metered, r.row) + cell("Reported cost", USAGE_LEADS.reported, r.row) + "</tr>";
    }).join("") + "</tbody></table></div>";
}

function usageDetailsHtml(s, range) {
  var share = s.work_type_share, o = s.overview, hourly = o.bucket_seconds < 86400;
  var days = o.buckets.filter(function (b) { return b.sessions; }).reverse().map(function (b) {
    return { name: b.date + (hourly ? " " + usageBucketName(b, o.bucket_seconds) : ""), row: b };
  });
  return '<div class="usage-export"><button type="button" class="btn" id="export-csv">Export CSV</button>' +
    '<button type="button" class="btn" id="export-json">Export JSON</button></div>' +
    '<p class="stat-sub" id="usage-note">' + esc(s.note) + " Rolling UTC window of " + esc(range) + ".</p>" +
    '<div class="grid cols-4" id="usage-tiles">' +
    '<div class="tile"><div class="tile-label">Native calls</div><div class="tile-value" id="tile-native">' + esc(s.measures.native_calls) + "</div></div>" +
    acpTurnsTile(s) +
    '<div class="tile"><div class="tile-label">Tokens</div><div class="tile-value" id="tile-tokens">' + tileFigureHtml(tokensText(s.measures)) + "</div></div>" +
    '<div class="tile"><div class="tile-label">Cost</div><div class="tile-value" id="tile-cost">' + tileFigureHtml(costText(s.measures.cost)) + "</div>" +
    reportedCostHtml(s.reported_cost) + "</div></div>" +
    '<p class="stat-sub" id="usage-excluded">Left out: ' + esc(s.excluded.snapshots) + " snapshot(s) — " + esc(s.excluded.reason) +
    ". Median per native call: " + esc(medianCallText(s)) + ".</p>" +
    '<div class="card"><h2>Work type share</h2><p class="stat-sub">Share of ' + esc(share.unit) + " (" + esc(share.denominator) + "); " +
    esc(share.excluded_acp_turns) + " ACP turn(s) are a different unit and not in this denominator.</p>" +
    (share.rows.length ? '<table class="table" id="share-table"><tbody>' + share.rows.map(function (r) {
      return "<tr><td>" + esc(r.work_type) + '</td><td class="num">' + esc(r.native_calls) + '</td><td class="num">' +
             (r.share === null ? "—" : esc(Math.round(r.share * 1000) / 10) + "%") + "</td></tr>";
    }).join("") + "</tbody></table>" : '<p class="stat-sub">No native calls in this range.</p>') + "</div>" +
    '<div class="card"><h2>By model</h2>' + usageOverviewTable("model-table", "Model", o.models.map(function (m) {
      return { name: m.model || usageHarnessName(s, m.harnesses[0]) + ", model not named", row: m };
    })) + "</div>" +
    '<div class="card"><h2>Harness × model</h2>' + (!s.harness_model.length ? USAGE_NONE : '<div class="table-wrap"><table class="table table-stack" id="harness-model-table"><thead><tr><th>Harness</th><th>Model</th><th class="num">Native calls</th><th class="num">ACP turns</th><th class="num">Tokens</th><th class="num">Cost</th></tr></thead><tbody>' +
    s.harness_model.map(function (r) {
      return '<tr><td data-th="Harness">' + esc(r.harness) + '</td><td data-th="Model">' + esc(r.model) +
             '</td><td class="num" data-th="Native calls">' + esc(r.native_calls) + '</td><td class="num" data-th="ACP turns">' + esc(r.acp_turns) +
             '</td><td class="num" data-th="Tokens">' + esc(tokensText(r)) + '</td><td class="num" data-th="Cost">' + esc(costText(r.cost)) + "</td></tr>";
    }).join("") + "</tbody></table></div>") + "</div>" +
    '<div class="card"><h2>By ' + (hourly ? "hour" : "day") + " (UTC)</h2>" + usageOverviewTable("day-table", hourly ? "Hour" : "Day", days) + "</div>" +
    '<div class="card"><h2>By role</h2>' + usageTable("role-table", s.by_role, function (r) { return r.role; }) + "</div>" +
    '<div class="card"><h2>By origin</h2><p class="stat-sub">Who made the calls: the run itself, a subagent, a flow step or a consulted role. These are the original events, so the rows add up to the total.</p>' + usageTable("origin-table", s.by_origin, function (r) { return r.origin; }) + "</div>" +
    '<div class="card"><h2>By project</h2>' + usageTable("project-table", s.by_project, function (r) { return r.project || r.project_id; }) + "</div>" +
    '<div class="card" id="usage-spend"><h2>Session spend limits</h2>' +
    '<p class="stat-sub">Recorded native run-tree snapshots from up to 200 recent sessions, independent of the UTC window. Resumed trees overlap; these rows are not additive. Dollar caps stop on reported spend.</p>' +
    '<div id="usage-spend-snapshots"><p class="stat-sub">Loading spend snapshots…</p></div></div>';
}

function loadUsageSpend() {
  var snapshots = el("usage-spend-snapshots");
  return api("/api/sessions?limit=200").then(function (payload) {
    var sessions = payload.sessions.filter(function (row) { return row.spend !== null; });
    snapshots.innerHTML = sessions.length ? sessions.map(function (row) {
      return '<div><a href="#/sessions/' + encodeURIComponent(row.session_id) + '">' + esc(row.name || row.session_id) +
        '</a><div class="chips">' + spendHtml(row.spend) + "</div></div>";
    }).join("") : '<p class="stat-sub">No recorded spend snapshots.</p>';
  }).catch(function (err) {
    if (isSuperseded(err)) return;
    snapshots.innerHTML = '<p class="stat-sub">' + esc("spend snapshots unavailable") + ": " + esc(err.message) + "</p>";
  });
}

/* --- the page ---------------------------------------------------------------------------------------------- */

var USAGE_LOADING = '<div class="usage-head"><h1>Usage</h1></div><div class="lead" role="status"><span class="visually-hidden">Loading</span>' +
  '<svg class="bone" height="520" aria-hidden="true"><rect width="26%" height="92" rx="10"></rect><rect y="112" width="20%" height="20" rx="8"></rect>' +
  '<rect y="160" width="100%" height="40" rx="10"></rect><rect y="250" width="49%" height="260" rx="18"></rect><rect x="51%" y="250" width="49%" height="260" rx="18"></rect></svg></div>';

function usageBlankHtml() {
  // The waiting flow belongs to flow_picture.js (#1270).
  var shape = typeof flowline === "function" ? flowline([{ name: "Plan", state: "queued" }, { name: "Build", state: "queued", tasks: ["queued", "queued", "queued"] },
    { name: "Review", state: "queued" }], Math.min(640, view().clientWidth - 32), { label: "A flow waiting to start" }) : "";
  return '<div class="usage-head"><h1>Usage</h1></div><section class="blank" id="usage-blank">' + shape + "<h2>No usage recorded yet</h2>" +
    "<p>Tokens, cost and limits appear here after the first run. The record is kept for 13 months.</p>" +
    '<div class="blank-actions"><a class="btn btn-primary btn-large" href="#/start">Start something</a></div></section>';
}

/* Details stays open while the period changes. */
var USAGE_OPEN = { details: false };

function usageView(range) {
  range = USAGE_RANGES.indexOf(range) >= 0 ? range : "7d";
  var shown = el("usage-root"), onRange = shown && shown.contains && shown.contains(document.activeElement);
  // Only the first load shows its shape; another period keeps the page until its figures are here.
  if (shown && shown.isConnected) shown.setAttribute("aria-busy", "true");
  else render(USAGE_LOADING);
  return api("/api/usage?range=" + range).then(function (s) {
    if (s.ledger_empty && s.overview.lead === "none") { render(usageBlankHtml()); return null; }
    var split = usageSplit(s), chart = s.overview.lead !== "none";
    render('<div id="usage-root"><div class="usage-head"><h1>Usage</h1>' + usageRangeLinks(range) + "</div>" +
      '<div class="usage-top">' + usageLeadHtml(s, range) + usageFactsHtml(s) + "</div>" +
      (chart ? '<div id="usage-split"></div>' + usageKeyHtml(split, USAGE_LEADS[s.overview.lead].chart) : "") +
      '<div class="usage-grid"' + (chart ? "" : " data-single") + ">" + usageLimitsHtml(s) + (chart ? usageChartHtml(s) : "") + "</div>" +
      '<section class="usage-history" id="usage-history"><p class="meta">Reading the whole record…</p></section>' +
      '<details class="usage-details" id="usage-details"' + (USAGE_OPEN.details ? " open" : "") + "><summary>Details and export</summary>" +
      usageDetailsHtml(s, range) + "</details></div>");
    if (chart) {
      drawFitted(el("usage-split"), function (width) { return usageSplitSvg(split, width); });
      mountUsageChart(s);
    }
    el("usage-details").addEventListener("toggle", function () { USAGE_OPEN.details = this.open; });
    el("export-csv").addEventListener("click", function () { downloadUsage(range, "csv"); });
    el("export-json").addEventListener("click", function () { downloadUsage(range, "json"); });
    if (onRange) {
      var chosen = document.querySelector('.segments a[aria-current="true"]');
      if (chosen) chosen.focus({ preventScroll: true });
    }
    return Promise.all([loadUsageSpend(), loadUsageHistory()]);
  }).catch(function (err) {
    if (isSuperseded(err)) return;
    if (err.status === 401) { render(tokenRequiredPanel()); return; }
    render('<div class="usage-head"><h1>Usage</h1></div><section class="blank" data-kind="error" id="usage-error"><h2>Could not load usage</h2><p>' + esc(err.message) +
      ' Your runs and their records are not affected.</p><div class="blank-actions"><button type="button" class="btn btn-primary btn-large" id="usage-retry">Try again</button></div></section>');
    el("usage-retry").addEventListener("click", function () { usageView(range); });
  });
}

/* The export is a download, so it goes through fetch (the token travels in a header, which a
 * plain link cannot send) and is handed to the browser as a file. */
function downloadUsage(range, format) {
  return fetch("/api/usage/export?range=" + range + "&format=" + format, { headers: { "X-Garuda-Token": TOKEN } })
    .then(function (response) {
      if (!response.ok) throw new Error("export failed (" + response.status + ")");
      return response.blob();
    }).then(function (blob) {
      var link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = "garuda-usage-" + range + "." + format;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
    }).catch(function (err) { if (isSuperseded(err)) return; toast(err.message); });
}
