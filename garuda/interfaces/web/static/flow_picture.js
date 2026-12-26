/* The flow drawn as a wing (#1270): the strip (`flowline`) and the full picture (`wing`).
 *
 *   flowline(steps, width, opts) -> svg string
 *     steps  a list of groups; a group is the steps that run at the same time:
 *            [[{name, state, tasks: [state, ...]}, ...], ...]. `tasks` only for a step with tasks.
 *     width  the width in pixels the strip will be shown at; text is drawn at that size.
 *     opts   {bare: only the shape (no state, no names, no task count), label: its accessible
 *             name, by default "Step 3 of 5, Build, working, 7 of 12 tasks done",
 *             h: height, 86 by default}
 *
 *   wing(flow, width, opts) -> svg string        the full picture
 *     flow   the answer of GET /api/sessions/<id>/picture (garuda/interfaces/web/flow_picture.py)
 *     opts   {picked: a work, role or harness id to follow, since: seconds since the answer}
 *   wingUpdate(svg, flow, opts)                   changes a drawn picture in place
 *   flowSteps(flow) -> the `steps` of flowline(), from the same answer
 *
 * The same input gives the same string, so a live page replaces a strip only when the string
 * changed. States: running, waiting, queued, completed, failed, crashed, paused, cancelled; a
 * missing state is queued, any other word is drawn as unknown. Everything is SVG attributes and
 * classes: the CSP forbids inline styles. The strip uses only esc() from core.js; the picture is
 * patched with morphChildren() from views_orchestrate.js. The page around it is views_flow.js. */

"use strict";

var FLOW_STATES = {
  running: "Working", waiting: "Needs you", queued: "Waiting its turn", completed: "Done",
  failed: "Failed", crashed: "Crashed", paused: "Paused", cancelled: "Stopped", unknown: "Unknown"
};
/* What stands for several pieces of work in one mark: the first of these that any of them is in. */
var FLOW_LOUDEST = ["waiting", "running", "failed", "crashed", "paused", "unknown", "cancelled"];

function flowState(state) {
  if (state === undefined || state === null || state === "") return "queued";
  return Object.prototype.hasOwnProperty.call(FLOW_STATES, state) ? state : "unknown";
}

/* One state for a list of states: the loudest, else done when all are, else queued. */
function flowStateOf(states) {
  var list = states.map(flowState);
  for (var i = 0; i < FLOW_LOUDEST.length; i++) if (list.indexOf(FLOW_LOUDEST[i]) >= 0) return FLOW_LOUDEST[i];
  return list.length && list.every(function (s) { return s === "completed"; }) ? "completed" : "queued";
}

/* --- text that fits: measured on a canvas, estimated where there is none (tests) --- */
var FLOW_FONT = { name: "600 13.5px ", task: "550 12.5px ", small: "12.5px ", strip: "600 12.5px " };
var flowCanvas = null;

function flowTextWidth(text, font) {
  if (flowCanvas === null) {
    var canvas = typeof document !== "undefined" && document.createElement ? document.createElement("canvas") : null;
    flowCanvas = (canvas && canvas.getContext && canvas.getContext("2d")) || false;
  }
  if (!flowCanvas) return String(text).length * 7.2;
  flowCanvas.font = font + "system-ui, -apple-system, \"Segoe UI\", Roboto, \"Helvetica Neue\", Arial, sans-serif";
  return flowCanvas.measureText(text).width;
}

function flowFit(text, width, font) {
  text = String(text);
  if (flowTextWidth(text, font) <= width) return text;
  var chars = Array.from(text), low = 1, high = chars.length;
  while (low < high) {
    var mid = Math.ceil((low + high) / 2);
    if (flowTextWidth(chars.slice(0, mid).join("").trim() + "…", font) <= width) low = mid; else high = mid - 1;
  }
  return chars.slice(0, low).join("").trim() + "…";
}

/* --- shared strokes --- */
function flowNum(n) { return Math.round(n * 10) / 10; }

function flowCurve(x1, y1, x2, y2) {
  var m = flowNum((x1 + x2) / 2);
  x1 = flowNum(x1); y1 = flowNum(y1); x2 = flowNum(x2); y2 = flowNum(y2);
  if (y1 === y2) return "M" + x1 + " " + y1 + "H" + x2;
  return "M" + x1 + " " + y1 + "C" + m + " " + y1 + " " + m + " " + y2 + " " + x2 + " " + y2;
}

function flowEdge(state, d, attrs) {
  return '<path class="wing-edge" data-state="' + state + '"' + (attrs || "") + ' d="' + d + '"/>';
}

/* --- the strip ------------------------------------------------------------ */

/* A station in its state's shape: a diamond crashed, two bars paused, else a circle. */
function flowStation(state, x, y, r) {
  var a = '<path class="station" data-state="' + state + '" d="M';
  x = flowNum(x); y = flowNum(y);
  if (state === "crashed") return a + x + " " + flowNum(y - r - 1) + "l" + (r + 1) + " " + (r + 1) + "l-" + (r + 1) + " " + (r + 1) + "l-" + (r + 1) + "-" + (r + 1) + 'z"/>';
  if (state === "paused") {
    var w = flowNum(r * 0.7), bar = "h" + w + "v" + r * 2 + "h-" + w + "z";
    return a + flowNum(x - r * 0.9) + " " + (y - r) + bar + "M" + flowNum(x + r * 0.2) + " " + (y - r) + bar + '"/>';
  }
  return '<circle class="station" data-state="' + state + '" cx="' + x + '" cy="' + y + '" r="' + r + '"/>';
}

/* Which of a crew's states get a dot when not all fit: the ones to notice first, in task order. */
function flowCrewShown(states, room) {
  if (states.length <= room) return states;
  var rank = FLOW_LOUDEST.concat(["queued", "completed"]);
  return states.map(function (s, i) { return [rank.indexOf(s), i, s]; })
    .sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; }).slice(0, room)
    .sort(function (a, b) { return a[1] - b[1]; }).map(function (row) { return row[2]; });
}

/* "Step 3 of 5, Build, working, 7 of 12 tasks done" */
function flowlineLabel(steps, bare) {
  var many = steps.length + (steps.length === 1 ? " step" : " steps");
  if (bare) return "Flow with " + many;
  var at = -1, rank = 99;
  steps.forEach(function (group, i) {
    var r = FLOW_LOUDEST.indexOf(flowStateOf(group.map(function (s) { return s.state; })));
    if (r >= 0 && r < rank) { rank = r; at = i; }
  });
  if (at < 0) {
    var done = steps.length && steps.every(function (g) { return g.every(function (s) { return flowState(s.state) === "completed"; }); });
    return "Flow with " + many + (done ? ", all done" : ", waiting its turn");
  }
  return "Step " + (at + 1) + " of " + steps.length + ", " + steps[at].map(function (s) {
    var tasks = (s.tasks || []).map(flowState), done = tasks.filter(function (t) { return t === "completed"; }).length;
    return s.name + ", " + FLOW_STATES[flowState(s.state)].toLowerCase() + (tasks.length ? ", " + done + " of " + tasks.length + " tasks done" : "");
  }).join("; ");
}

function flowline(steps, width, opts) {
  opts = opts || {};
  steps = (steps || []).filter(function (g) { return g && g.length; });
  width = Math.max(40, Math.floor(width) || 0);
  var bare = !!opts.bare, h = opts.h || 86, cy = bare ? h / 2 : 32, n = steps.length;
  var room = bare ? h - 8 : 56, edges = "", marks = "", x = 0;
  var hotStates = ["waiting", "running", "failed", "crashed", "paused"];

  // Each group is one or more lanes. A lane is a station, or a capsule of dots: the tasks of a
  // step, or the steps themselves when more than four run together.
  var groups = steps.map(function (group) {
    var state = function (s) { return bare ? "completed" : flowState(s.state); };
    var lanes = group.length > 4
      ? [{ state: flowStateOf(group.map(state)), crew: group.map(state) }]
      : group.map(function (s) {
        var tasks = s.tasks && s.tasks.length ? s.tasks.map(function (t) { return bare ? "completed" : flowState(t); }) : null;
        return { state: state(s), crew: tasks };
      });
    return { lanes: lanes, steps: group, hot: group.filter(function (s) { return hotStates.indexOf(flowState(s.state)) >= 0; })[0] };
  });

  // Capsules share the width that stations and readable lines leave.
  var margin = bare ? 6 : Math.min(40, width / Math.max(n, 1) / 2 - 8), gapMin = Math.min(bare ? 16 : 36, width / Math.max(n, 1) / 2);
  var withCrew = groups.filter(function (g) { return g.lanes.some(function (l) { return l.crew; }); }).length;
  var share = withCrew ? (width - margin * 2 - gapMin * (n - 1) - 14 * (n - withCrew)) / withCrew : 0;
  groups.forEach(function (g) {
    var laneH = g.lanes.length > 1 ? Math.min(g.lanes.length === 2 ? 30 : 20, room / g.lanes.length) : room;
    g.half = 7;
    g.lanes.forEach(function (lane, k) {
      lane.y = cy + (k - (g.lanes.length - 1) / 2) * laneH;
      lane.r = bare ? 5 : Math.min(7, Math.floor(laneH / 2 - 2));
      lane.half = lane.r;
      if (!lane.crew) return;
      var rows = laneH >= 30 ? 2 : 1, columns = Math.floor((share - 11) / 13), total = lane.crew.length;
      if (columns < 2) { lane.crew = null; return; }              // no room: one station for them all
      var fits = columns * rows >= total, counter = fits || bare ? 0 : 3;  // columns the "+28" takes
      if (!fits && columns < counter + 1) { lane.crew = null; return; }
      lane.crew = flowCrewShown(lane.crew, (columns - counter) * rows);
      lane.more = bare ? 0 : total - lane.crew.length;
      lane.rows = rows;
      lane.half = ((Math.ceil(lane.crew.length / rows) + (lane.more ? counter : 0)) * 13 + 11) / 2;
    });
    g.lanes.forEach(function (lane) { g.half = Math.max(g.half, lane.half); });
  });
  var used = groups.reduce(function (sum, g) { return sum + g.half * 2; }, 0);
  var gap = n > 1 ? (width - margin * 2 - used) / (n - 1) : 0;
  x = n > 1 ? margin : width / 2 - (n ? groups[0].half : 0);
  groups.forEach(function (g) { g.x = x + g.half; x += g.half * 2 + gap; });

  groups.forEach(function (g, i) {
    var before = i ? groups[i - 1] : null;
    var from = before ? before.lanes : [];
    // Several lanes into several: fold into one point first, so the lines never make a net.
    var fold = from.length > 1 && g.lanes.length > 1 ? (before.x + before.half + g.x - g.half) / 2 : null;
    if (fold !== null) from.forEach(function (p) {
      edges += flowEdge(flowStateOf(g.lanes.map(function (l) { return l.state; })), flowCurve(before.x + p.half + 1, p.y, fold, cy));
    });
    g.lanes.forEach(function (lane) {
      (fold !== null ? [{ x: fold, y: cy }] : from.map(function (p) { return { x: before.x + p.half + 1, y: p.y }; })).forEach(function (p) {
        edges += flowEdge(lane.state, flowCurve(p.x, p.y, g.x - lane.half - 1, lane.y));
      });
      if (!lane.crew) {
        if (lane.state === "running" && !bare) marks += '<circle class="halo" cx="' + flowNum(g.x) + '" cy="' + flowNum(lane.y) + '" r="' + lane.r * 2 + '"/>';
        marks += flowStation(lane.state, g.x, lane.y, lane.r);
        return;
      }
      var height = lane.rows === 2 ? 32 : 18, left = g.x - lane.half;
      marks += '<rect class="crew" x="' + flowNum(left) + '" y="' + flowNum(lane.y - height / 2) + '" width="' + flowNum(lane.half * 2) + '" height="' + height + '" rx="' + (lane.rows === 2 ? 12 : 9) + '"/>';
      lane.crew.forEach(function (state, t) {
        var dx = left + 12 + Math.floor(t / lane.rows) * 13, dy = lane.rows === 2 ? lane.y - 6.5 + (t % 2) * 13 : lane.y;
        if (state === "running") marks += '<circle class="halo" cx="' + flowNum(dx) + '" cy="' + flowNum(dy) + '" r="7.5"/>';
        marks += flowStation(state, dx, dy, 4);
      });
      if (lane.more) marks += '<text text-anchor="end" x="' + flowNum(g.x + lane.half - 9) + '" y="' + flowNum(lane.y + 4.5) + '">+' + lane.more + "</text>";
    });
  });

  // Names under the stations; where they do not all fit, only the one to look at now.
  if (!bare && n) {
    var tight = n > 1 && gap + 14 < 90, hot = null;
    hotStates.forEach(function (s) { groups.forEach(function (g) { if (!hot && g.hot && flowState(g.hot.state) === s) hot = g; }); });
    groups.forEach(function (g, i) {
      if (tight && g !== hot) return;
      var space = tight || n === 1 ? width : 2 * Math.min(
        i ? (g.x - groups[i - 1].x) / 2 - 5 : Infinity, i < n - 1 ? (groups[i + 1].x - g.x) / 2 - 5 : Infinity);
      var name = tight ? g.hot.name : g.steps.map(function (s) { return s.name; }).join(", ");
      var text = flowFit(name, space, FLOW_FONT.strip), half = Math.min(width, flowTextWidth(text, FLOW_FONT.strip)) / 2;
      marks += '<text text-anchor="middle" x="' + flowNum(Math.max(half, Math.min(width - half, g.x))) + '" y="' + (h - 6) + '" data-state="' + (g.hot ? flowState(g.hot.state) : "") + '">' + esc(text) + "</text>";
    });
  }
  return '<svg class="flowline" viewBox="0 0 ' + width + " " + h + '" role="img" aria-label="' +
    esc(opts.label || flowlineLabel(steps, bare)) + '">' + edges + marks + "</svg>";
}

/* --- the flow's own data ---------------------------------------------------
 * A "work" is one session's worth of doing: a step, a lead or a task. Everything the picture and
 * the details panel say about roles and harnesses is counted from the works. */

function flowSteps(flow) {
  return (flow.groups || []).map(function (group) {
    return group.map(function (step) {
      var out = { name: step.step || "unknown", state: step.state };
      if (step.tasks && step.tasks.length) out.tasks = step.tasks.map(function (t) { return t.state; });
      return out;
    });
  });
}

/* Every work with where it is drawn: {id, kind, work, step, node}. `folded` tasks share a node. */
function flowWorks(flow) {
  var works = [];
  (flow.groups || []).forEach(function (group) {
    group.forEach(function (step) {
      var id = "step|" + step.id, crew = step.lead || (step.tasks && step.tasks.length);
      if (crew) {
        if (step.lead) works.push({ id: "lead|" + step.lead.id, kind: "lead", work: step.lead, step: step });
        (step.tasks || []).forEach(function (t) { works.push({ id: "task|" + t.id, kind: "task", work: t, step: step }); });
      } else if ((step.planned_members || []).length) {
        step.planned_members.forEach(function (m) {
          works.push({ id: id, kind: "plan", work: { state: step.state, word: step.word, role: m.role, harness: m.harness, planned: true }, step: step });
        });
      } else if (step.role || step.harness || (step.state !== "queued" && step.kind !== "check" && step.kind !== "signoff")) {
        works.push({ id: id, kind: "step", work: step, step: step, earlier: (step.attempts || []).slice(0, -1) });
      }
    });
  });
  return works;
}

/* Seconds a work took, or has taken so far; null when a time it needs is not recorded. */
function flowSeconds(work, now) {
  if (typeof work.sec === "number") return work.sec;
  if (typeof work.started_at !== "number") return null;
  var live = work.state === "running" || work.state === "waiting";
  var end = typeof work.finished_at === "number" ? work.finished_at : live ? now : null;
  return end === null ? null : Math.max(0, end - work.started_at);
}

/* The time of several works together, earlier tries included: {sec, rate: how many are still
 * running, known}. */
function flowTimeOf(works, now) {
  var sec = 0, rate = 0, known = 0;
  works.forEach(function (w) {
    (w.earlier || []).forEach(function (a) {
      if (a.harness === w.work.harness && a.role === w.work.role && typeof a.sec === "number") { sec += a.sec; known += 1; }
    });
    var s = flowSeconds(w.work, now);
    if (s === null) return;
    sec += s; known += 1;
    if (w.work.state === "running" || w.work.state === "waiting") rate += 1;
  });
  return { sec: sec, rate: rate, known: known };
}

function flowClock(sec) {
  sec = Math.max(0, Math.floor(sec));
  var h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return h ? h + "h " + String(m).padStart(2, "0") + "m" : m + ":" + String(s).padStart(2, "0");
}

function flowSpan(sec) {
  if (sec < 1) return "under 1s";
  var whole = Math.round(sec);
  if (whole < 60) return whole + "s";
  if (whole >= 3600) return flowClock(whole);
  return Math.floor(whole / 60) + "m" + (whole % 60 ? " " + whole % 60 + "s" : "");
}

/* A clock that ticks by itself (flowTick in views_flow.js); `rate` works run at once. */
function flowTicking(tag, sec, rate, attrs) {
  return "<" + tag + (attrs || "") + ' data-tick="' + flowNum(sec) + '" data-rate="' + (rate || 1) + '">' + flowClock(sec) + "</" + tag + ">";
}

function flowWord(work) { return work.word || FLOW_STATES[flowState(work.state)]; }

/* A lead between two turns waits for its tasks: it has run, and will again. */
function flowBetween(work) { return flowState(work.state) === "queued" && !!work.session_id; }

/* What a role or harness is doing, from its works. A task that failed is over once its step
 * went on without it, so it does not mark a finished role as failed (its own node still does). */
function flowMix(works) {
  var states = works.map(function (w) {
    var s = flowBetween(w.work) ? "completed" : flowState(w.work.state);
    var over = flowState(w.step.state);
    return ["failed", "paused", "unknown", "crashed"].indexOf(s) >= 0 && (over === "completed" || over === "running" || over === "waiting") ? "completed" : s;
  });
  var loud = flowStateOf(states);
  return loud === "queued" && states.indexOf("completed") >= 0 ? "completed" : loud;
}

/* --- usage in words: "at least" for a sum with a gap, never a zero for an unknown --- */

function flowTokens(n) { return n < 1000 ? String(n) : n < 999500 ? Math.round(n / 1000) + "k" : (n / 1e6).toFixed(n < 99.5e6 ? 1 : 0) + "M"; }
function flowUsd(n) { return "$" + (n === 0 ? "0" : n < 0.01 ? n.toFixed(4) : n.toFixed(2)); }

function flowTokensText(usage) {
  if (!usage || usage.tokens_state === "none") return "nothing yet";
  if (usage.tokens === null) return "not reported";
  return (usage.tokens_state === "partial" ? "at least " : "") + flowTokens(usage.tokens);
}

/* The two costs, each on its own: what Garuda metered and what a harness said of itself are
 * different kinds of figure. They are never added. */
function flowCosts(usage) {
  return ["metered", "reported"].filter(function (kind) { return usage && typeof usage[kind + "_usd"] === "number"; })
    .map(function (kind) { return { kind: kind, usd: usage[kind + "_usd"], partial: !!usage[kind + "_partial"] }; });
}

function flowCostText(usage) {
  if (!usage || usage.cost_state === "none") return "nothing yet";
  var parts = [];
  flowCosts(usage).forEach(function (c) { parts.push((c.partial ? "at least " : "") + flowUsd(c.usd) + " " + c.kind); });
  return parts.length ? parts.join(", ") : "unknown";
}

/* The usage of a harness in short lines: its tokens, then its costs. */
function flowUsageLines(usage) {
  if (!usage) return ["usage unknown"];
  if (!usage.sessions) return ["not started"];
  var lines = [], costs = flowCosts(usage).map(function (c) { return flowUsd(c.usd) + (c.partial ? "+" : "") + " " + c.kind; });
  if (usage.tokens !== null) lines.push(flowTokens(usage.tokens) + (usage.tokens_state === "partial" ? "+" : "") + " tokens");
  if (costs.length) lines.push(costs.join(", "));
  return lines.length ? lines : ["usage not reported"];
}

/* --- the full picture ------------------------------------------------------- */

var WING = { top: 28, node: 44, task: 27, row: 32, harness: 64, spine: 10, left: 38, foldAbove: 24 };

/* The tasks to draw one by one, and the folds that stand for the rest: finished ones first,
 * then the ones still waiting their turn. Every folded task is listed in the details panel. */
function wingTasks(step) {
  var tasks = step.tasks || [], folds = [];
  [["completed", " done"], ["queued", " waiting their turn"]].forEach(function (kind) {
    var some = tasks.filter(function (t) { return flowState(t.state) === kind[0]; });
    if (tasks.length <= WING.foldAbove || some.length < 3) return;
    tasks = tasks.filter(function (t) { return some.indexOf(t) < 0; });
    folds.push({ id: "fold|" + step.id + "|" + kind[0], state: kind[0], tasks: some, name: some.length + kind[1] });
  });
  return { tasks: tasks, folds: folds };
}

function wingCrossings(edges, a, b) {
  var n = 0;
  for (var i = 0; i < edges.length; i++) for (var j = i + 1; j < edges.length; j++) {
    if ((a[edges[i][0]] - a[edges[j][0]]) * (b[edges[i][1]] - b[edges[j][1]]) < 0) n += 1;
  }
  return n;
}

/* Order a column so that its lines cross as little as swapping neighbours can make them. */
function wingOrder(list, edgeSets) {
  function cost() {
    var pos = {};
    list.forEach(function (o, i) { pos[o.id] = i; });
    return edgeSets(pos);
  }
  list.sort(function (a, b) { return a.want - b.want || (a.id < b.id ? -1 : 1); });
  var best = cost();
  for (var pass = 0; pass < 6 && best; pass++) {
    var before = best;
    for (var i = 0; i + 1 < list.length; i++) {
      var keep = list[i]; list[i] = list[i + 1]; list[i + 1] = keep;
      var now = cost();
      if (now < best) best = now; else { list[i + 1] = list[i]; list[i] = keep; }
    }
    if (best === before) break;
  }
}

/* Tops for a column in its order: each near the middle of its lines, none overlapping. */
function wingPlace(list, h, gap, bottom) {
  var at = WING.top;
  list.forEach(function (o) { o.y = Math.max(at, o.want - h / 2); at = o.y + h + gap; });
  for (var i = list.length - 1; i >= 0; i--) {
    var limit = i === list.length - 1 ? bottom - h : list[i + 1].y - h - gap;
    list[i].y = Math.max(WING.top + i * (h + gap), Math.min(list[i].y, limit));
  }
}

/* Where lines meet a node's side: in the order of what they come from, so none cross there. */
function wingPorts(edges, side, node, other) {
  var by = {};
  edges.forEach(function (e) { (by[e[node]] = by[e[node]] || []).push(e); });
  Object.keys(by).forEach(function (id) {
    var list = by[id].sort(function (a, b) { return a[other + "Y"] - b[other + "Y"]; });
    list.forEach(function (e, i) { e[side] = (i + 1) / (list.length + 1); });
  });
}

function wingLayout(flow, width) {
  var works = flowWorks(flow), groups = flow.groups || [];
  var crewed = groups.some(function (g) { return g.some(function (s) { return s.lead || (s.tasks && s.tasks.length); }); });
  function share(part, low, high) { return Math.round(Math.max(low, Math.min(high, width * part))); }
  var sw = crewed ? share(0.15, 142, 170) : share(0.21, 150, 236);
  var rw = crewed ? share(0.148, 146, 176) : share(0.18, 140, 196);
  var hw = crewed ? share(0.17, 160, 200) : share(0.23, 176, 240);
  var tw = crewed ? share(0.345, 270, 440) : 0;
  var free = Math.max(0, width - WING.left - sw - rw - hw - tw - 2);
  var sx = WING.left, tx = crewed ? Math.round(sx + sw + free * 0.16) : sx + sw;
  var rx = crewed ? Math.round(tx + tw + free * 0.46) : Math.round(tx + free * 0.5), hx = width - hw - 1;
  var nodes = [], byId = {}, stations = [], boxes = [], y = WING.top;

  function add(node) { nodes.push(node); byId[node.id] = node; return node; }

  groups.forEach(function (group, i) {
    var top = y, ids = [];
    group.forEach(function (step) {
      var id = "step|" + step.id;
      ids.push(id);
      if (!step.lead && !(step.tasks && step.tasks.length)) {
        add({ id: id, kind: "step", x: sx, y: y, w: sw, h: WING.node, step: step, state: flowState(step.state) });
        y += WING.node + 8;
        return;
      }
      var shown = wingTasks(step), cells = shown.tasks.map(function (t) {
        return { id: "task|" + t.id, kind: "task", work: t, step: step, state: flowState(t.state) };
      }).concat(shown.folds.map(function (f) { return { id: f.id, kind: "fold", fold: f, step: step, state: f.state }; }));
      var across = cells.length > 4 ? 2 : 1;  // a few tasks have room for their whole names
      var cw = Math.floor((tw - 22 - (across - 1) * 8) / across), row = 0, h = 28 + 8 + (step.lead ? WING.row : 0) + Math.ceil(cells.length / across) * WING.row;
      h = Math.max(h, WING.node + 8);
      var box = { x: tx, y: y, w: tw, h: h, step: step, id: id };
      boxes.push(box);
      add({ id: id, kind: "step", x: sx, y: y + h / 2 - WING.node / 2, w: sw, h: WING.node, step: step, state: flowState(step.state) });
      if (step.lead) {
        add({ id: "lead|" + step.lead.id, kind: "lead", x: tx + 11, y: y + 28, w: tw - 22, h: WING.task, work: step.lead, step: step, state: flowState(step.lead.state), box: box });
        row = 1;
      }
      cells.forEach(function (c, k) {  // row by row: a new round is added below, nothing moves
        c.x = tx + 11 + (k % across) * (cw + 8); c.y = y + 28 + (row + Math.floor(k / across)) * WING.row; c.w = cw; c.h = WING.task; c.box = box;
        add(c);
        if (c.fold) c.fold.tasks.forEach(function (t) { byId["task|" + t.id] = c; });
      });
      y += h + 8;
    });
    stations.push({ y: Math.round((top + y - 8) / 2), state: flowStateOf(group.map(function (s) { return s.state; })), ids: ids });
    y += 12;
  });
  var bottom = Math.max(y - 20, WING.top + WING.node);

  // Lines: from a step or its task box to a role, then to a harness, one per pair.
  var toRole = {}, toHarness = {}, roles = {}, harnesses = {};
  works.forEach(function (w) {
    var at = byId[w.id];
    if (!at) return;
    var from = at.box ? "box|" + at.step.id : at.id, fromY = at.box ? at.box.y + at.box.h / 2 : at.y + at.h / 2;
    var role = "role|" + (w.work.role || ""), key = from + ">" + role;
    var e = toRole[key] = toRole[key] || { id: key, from: from, to: role, fromY: fromY, works: [], box: at.box, node: at };
    e.works.push(w);
    var r = roles[role] = roles[role] || { id: role, kind: "role", name: w.work.role || null, works: [], ys: {} };
    r.works.push(w); r.ys[from] = fromY;
    if (!w.work.harness && flowState(w.work.state) === "queued") return;  // not decided, not unknown
    var harness = "harness|" + (w.work.harness || ""), pair = role + ">" + harness;
    (toHarness[pair] = toHarness[pair] || { id: pair, from: role, to: harness, works: [] }).works.push(w);
    var k = harnesses[harness] = harnesses[harness] || { id: harness, kind: "harness", spec: (flow.harnesses || {})[w.work.harness] || {}, works: [], ys: {} };
    k.works.push(w);
  });
  var first = Object.keys(toRole).map(function (k) { return toRole[k]; }), second = Object.keys(toHarness).map(function (k) { return toHarness[k]; });
  function mean(ys) { var v = Object.keys(ys).map(function (k) { return ys[k]; }); return v.reduce(function (a, b) { return a + b; }, 0) / v.length; }
  var roleList = Object.keys(roles).map(function (k) { return roles[k]; }), harnessList = Object.keys(harnesses).map(function (k) { return harnesses[k]; });
  var sourceY = {};
  first.forEach(function (e) { sourceY[e.from] = e.fromY; });
  var pairs1 = first.map(function (e) { return [e.from, e.to]; }), pairs2 = second.map(function (e) { return [e.from, e.to]; });
  roleList.forEach(function (r) { r.want = mean(r.ys); });
  wingOrder(roleList, function (pos) {
    // The harness column follows the roles: count its lines at the order it would then take.
    var want = {}, n = {};
    pairs2.forEach(function (p) { want[p[1]] = (want[p[1]] || 0) + pos[p[0]]; n[p[1]] = (n[p[1]] || 0) + 1; });
    Object.keys(want).forEach(function (k) { want[k] /= n[k]; });
    return wingCrossings(pairs1, sourceY, pos) + wingCrossings(pairs2, pos, want);
  });
  // One height for all: a line more when some harness has both tokens and a cost to show.
  var hh = WING.harness + (harnessList.some(function (k) { return flowUsageLines(k.spec.usage).length > 1; }) ? 16 : 0);
  bottom = Math.max(bottom, WING.top + roleList.length * (WING.node + 14) - 14, WING.top + harnessList.length * (hh + 16) - 16);
  wingPlace(roleList, WING.node, 14, bottom);
  var roleY = {};
  roleList.forEach(function (r) {
    r.x = rx; r.w = rw; r.h = WING.node; r.state = flowMix(r.works); roleY[r.id] = r.y + r.h / 2; add(r);
  });
  second.forEach(function (e) { harnesses[e.to].ys[e.from] = roleY[e.from]; });
  harnessList.forEach(function (k) { k.want = mean(k.ys); });
  wingOrder(harnessList, function (pos) { return wingCrossings(pairs2, roleY, pos); });
  wingPlace(harnessList, hh, 16, bottom);
  harnessList.forEach(function (k) { k.x = hx; k.w = hw; k.h = hh; k.state = flowMix(k.works); add(k); });

  // Ports, then the lines themselves.
  first.forEach(function (e) { e.toY = roleY[e.to]; });
  second.forEach(function (e) { e.fromY = roleY[e.from]; e.toY = byId[e.to].y + hh / 2; });
  wingPorts(first, "out", "from", "to"); wingPorts(first, "in", "to", "from");
  wingPorts(second, "out", "from", "to"); wingPorts(second, "in", "to", "from");
  function port(top, h, part) { return top + 6 + (h - 12) * part; }
  first.forEach(function (e) {
    var y2 = port(roles[e.to].y, WING.node, e["in"]), y1, x1;
    if (e.box) { x1 = e.box.x + e.box.w; y1 = port(e.box.y, e.box.h, e.out); } else { x1 = e.node.x + e.node.w; y1 = e.node.y + e.node.h / 2; }
    // A step without tasks runs level past the Tasks column and bends after it.
    var bend = !e.box && crewed ? tx + tw + 8 : x1;
    e.d = (bend > x1 ? "M" + flowNum(x1) + " " + flowNum(y1) + "H" + bend : "") + flowCurve(bend, y1, rx, y2).replace(bend > x1 ? /^M[\d.]+ [\d.]+/ : /^$/, "");
    e.state = flowMix(e.works);
  });
  second.forEach(function (e) {
    var r = roles[e.from], k = byId[e.to];
    e.d = flowCurve(r.x + r.w, port(r.y, r.h, e.out), k.x, port(k.y, k.h, e["in"]));
    e.state = flowMix(e.works);
  });
  var columns = [[sx, "Steps"]];
  if (crewed) columns.push([tx, "Tasks"]);
  if (roleList.length) columns.push([rx, "Roles"]);
  if (harnessList.length) columns.push([hx, "Harness and model"]);
  return { width: width, height: Math.ceil(bottom + 6), nodes: nodes, byId: byId, stations: stations, boxes: boxes, edges: first.concat(second),
           columns: columns, works: works };
}

/* What a picked node follows: the works it stands for, and with them their steps, roles,
 * harnesses and lines. */
function wingFollow(layout, picked) {
  var node = picked ? layout.byId[picked] : null;
  if (!node) return null;
  var works = layout.works.filter(function (w) {
    if (node.kind === "role" || node.kind === "harness") return node.works.indexOf(w) >= 0;
    if (picked.indexOf("step|") === 0) return "step|" + w.step.id === picked;
    if (node.kind === "fold" && node.id === picked) return node.fold.tasks.indexOf(w.work) >= 0;
    return w.id === picked;
  });
  var on = {};
  on[node.id] = true;
  works.forEach(function (w) {
    [layout.byId[w.id].id, "step|" + w.step.id, "role|" + (w.work.role || ""), "harness|" + (w.work.harness || "")].forEach(function (id) { on[id] = true; });
  });
  return { node: node.id, on: on, edge: function (e) { return e.works.some(function (w) { return works.indexOf(w) >= 0; }); } };
}

function flowMark(state, x, y) {
  var a = ' class="w-mark" data-state="' + state + '"';
  x = flowNum(x); y = flowNum(y);
  if (state === "paused") return "<path" + a + ' d="M' + (x - 4) + " " + (y - 4) + "h3v8h-3zM" + (x + 1) + " " + (y - 4) + 'h3v8h-3z"/>';
  if (state === "crashed") return "<path" + a + ' d="M' + x + " " + (y - 5) + 'l5 5l-5 5l-5-5z"/>';
  return "<circle" + a + ' cx="' + x + '" cy="' + y + '" r="' + (state === "queued" || state === "unknown" ? 3.6 : 4.2) + '"/>';
}

/* "coder on Codex, gpt-codex"; what is not recorded is said, never filled in. */
function flowWho(flow, work) {
  var h = (flow.harnesses || {})[work.harness];
  return (work.role || "role unknown") + " on " + (h ? h.name + ", " + (h.model || "model unknown") : "a harness not recorded");
}

/* A started time a reader can keep: "started 14:02". The label must not change each second,
 * or a screen reader would say a focused node again and again. */
function flowStarted(work) {
  if (typeof work.started_at !== "number") return "start time unknown";
  return "started " + new Date(work.started_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function flowTimeLabel(work, now) {
  var state = flowState(work.state), sec = flowSeconds(work, now);
  if (state === "queued") return "";
  if (state === "running" || state === "waiting") return ", " + flowStarted(work);
  return ", " + (sec === null ? "time unknown" : "took " + flowSpan(sec));
}

function flowRoleWords(works) {
  function count(state) { return works.filter(function (w) { return flowState(w.work.state) === state && !flowBetween(w.work); }).length; }
  var out = [], asks = count("waiting"), next = count("queued");
  if (asks) out.push(asks + (asks === 1 ? " needs you" : " need you"));
  [["running", " working"], ["failed", " failed"], ["paused", " paused"], ["crashed", " crashed"], ["cancelled", " stopped"], ["unknown", " unfinished"]].forEach(function (s) {
    if (count(s[0])) out.push(count(s[0]) + s[1]);
  });
  if (next === works.length) return "not started";
  if (out.length) return out.join(", ");
  return works.some(function (w) { return flowBetween(w.work); }) ? "between turns" :
    next ? next + (works.some(function (w) { return w.work.word === "Not run"; }) ? " not run" : " next") : "done";
}

function wingNodeLabel(flow, n, now) {
  if (n.kind === "role") {
    var spent = flowTimeOf(n.works, now);
    return "Role " + (n.name || "unknown") + ", " + flowRoleWords(n.works) + ", " + n.works.length + (n.works.length === 1 ? " piece of work" : " pieces of work") +
      (spent.known && !spent.rate ? ", " + flowSpan(spent.sec) + " of working time" : "");
  }
  if (n.kind === "harness") {
    var usage = n.spec.usage;
    return "Harness " + (n.spec.name || "unknown") + ", model " + (n.spec.model || "unknown") + ", " + FLOW_STATES[n.state] +
      (usage && usage.sessions ? ", tokens " + flowTokensText(usage) + ", cost " + flowCostText(usage) : "");
  }
  if (n.kind === "fold") return n.fold.name.replace(/^(\d+) /, "$1 tasks ") + ", step " + n.step.step;
  if (n.kind === "step") {
    var tasks = n.step.tasks || [], done = tasks.filter(function (t) { return t.state === "completed"; }).length;
    return "Step " + n.step.step + ", " + flowWord(n.step) + flowTimeLabel(n.step, now) + (n.step.attempt > 1 ? ", try " + n.step.attempt : "") +
      (tasks.length ? ", " + done + " of " + tasks.length + " tasks done" : n.step.role ? ", " + flowWho(flow, n.step) : "");
  }
  return (n.kind === "lead" ? "Lead " + (n.work.turn ? "turn " + n.work.turn : "") : "Task " + (n.work.name || "unknown") + (n.work.round > 1 ? ", round " + n.work.round : "")) +
    ", " + flowWord(n.work) + flowTimeLabel(n.work, now) + ", " + flowWho(flow, n.work);
}

function wingText(cls, x, y, html, attrs) {
  return "<text" + (cls ? ' class="' + cls + '"' : "") + (attrs || "") + ' x="' + flowNum(x) + '" y="' + flowNum(y) + '">' + html + "</text>";
}

function wingNode(flow, n, now, follow) {
  var x = n.x, y = n.y, small = n.h === WING.task, on = follow && follow.on[n.id], cut = false;
  function fitted(text, width, font) { var t = flowFit(text, width, font); if (t !== text) cut = true; return esc(t); }
  var label = wingNodeLabel(flow, n, now), body = "";
  if (small) {
    var cy = y + n.h / 2, right = "", taken = 0;
    var name = n.kind === "fold" ? n.fold.name : n.kind === "task" ? n.work.name || "unknown" :
      "Lead" + (n.work.role && n.work.role !== "lead" ? ", " + n.work.role : "") + (n.work.turn && n.state === "running" ? ", turn " + n.work.turn : "");
    if (n.kind !== "fold") {
      var sec = flowSeconds(n.work, now), busy = n.state === "running" || n.state === "waiting";
      var text = n.state === "queued" ? (n.kind === "lead" && n.work.word ? "waits for its tasks" : "") : sec === null ? "" : busy ? flowClock(sec) : flowSpan(sec);
      taken = text ? flowTextWidth(text, FLOW_FONT.small) + 7 : 0;
      // No room for both: a finished task's time gives way to its name (it is in the details).
      if (text && !busy && flowTextWidth(name, FLOW_FONT.task) > n.w - 33 - taken) text = "";
      if (!text) taken = 0;
      else {
        right = busy ? flowTicking("text", sec, 1, ' text-anchor="end" x="' + (x + n.w - 9) + '" y="' + flowNum(cy + 4.5) + '"')
          : wingText("", x + n.w - 9, cy + 4.5, esc(text), ' text-anchor="end"');
      }
    }
    body = flowMark(n.state, x + 13, cy) + wingText("w-task", x + 25, cy + 4.5, fitted(name, n.w - 33 - taken, FLOW_FONT.task)) + right;
  } else {
    var inner = n.w - 37, sub, third = "", clock = "";
    if (n.kind === "step") {
      var s = n.step, took = flowSeconds(s, now), live = n.state === "running" || n.state === "waiting";
      var lead = (s.kind === "parallel" && s.role ? [s.role] : []).concat(s.attempt > 1 ? ["try " + s.attempt] : []);
      if (n.state === "queued" && lead.length && !s.word) {
        if (flowTextWidth(lead + ", not started", FLOW_FONT.small) <= inner) lead.push("not started");
      }
      else if (n.state !== "running" && n.state !== "completed") lead.push(flowWord(s).toLowerCase());
      else if (took === null) lead.push(n.state === "running" ? "working, time unknown" : "done, time unknown");
      if (live && took !== null) clock = flowTicking("tspan", took, 1);
      else if (took !== null && n.state !== "queued") lead.push(flowSpan(took));
      var room = inner - (clock ? flowTextWidth(flowClock(took), FLOW_FONT.small) + 8 : 0);
      sub = (lead.length ? fitted(lead.join(", "), room, FLOW_FONT.small) + (clock ? ", " : "") : "") + clock;
      name = s.step || "unknown";
    } else if (n.kind === "role") {
      var time = flowTimeOf(n.works, now), words = flowRoleWords(n.works);
      name = n.name || "unknown";
      if (time.known && time.rate) clock = flowTicking("tspan", time.sec, time.rate);
      else if (time.known && flowTextWidth(words + ", " + flowSpan(time.sec), FLOW_FONT.small) <= inner) words += ", " + flowSpan(time.sec);
      sub = fitted(words, inner - (clock ? flowTextWidth(flowClock(time.sec) + ", ", FLOW_FONT.small) + 3 : 0), FLOW_FONT.small) + (clock ? ", " + clock : "");
    } else {
      name = n.spec.name || "unknown";
      sub = fitted(n.spec.model || "model unknown", inner, FLOW_FONT.small);
      flowUsageLines(n.spec.usage).forEach(function (line, i) {
        third += wingText("", x + 29, y + 52 + i * 16, fitted(line, inner, FLOW_FONT.small));
      });
      var spent = flowTimeOf(n.works, now);
      if (spent.known) {
        clock = spent.rate ? flowClock(spent.sec) : flowSpan(spent.sec);
        var left = inner - flowTextWidth(clock, FLOW_FONT.small) - 5;
        // The name comes first; a finished harness's time is in its details.
        if (!spent.rate && flowTextWidth(name, FLOW_FONT.name) > left) clock = "";
        else inner = left;
        if (clock) third += spent.rate ? flowTicking("text", spent.sec, spent.rate, ' text-anchor="end" x="' + (x + n.w - 11) + '" y="' + (y + 20) + '"')
          : wingText("", x + n.w - 11, y + 20, esc(clock), ' text-anchor="end"');
      }
    }
    body = flowMark(n.state, x + 16, y + 15.5) + wingText("w-name", x + 29, y + 20, fitted(name, inner, FLOW_FONT.name)) + wingText("", x + 29, y + 36, sub) + third;
  }
  var r = small ? 8 : 11;
  return '<g class="wing-node" role="button" tabindex="0" data-key="' + esc(n.id) + '" data-id="' + esc(n.id) + '" data-kind="' + (n.kind === "lead" || n.kind === "fold" ? "task" : n.kind) +
    '" data-state="' + n.state + '" aria-pressed="' + !!(follow && follow.node === n.id) + '"' + (on ? " data-on" : "") + ' aria-label="' + esc(label) + '">' +
    '<rect class="w-ring" x="' + flowNum(x - 4) + '" y="' + flowNum(y - 4) + '" width="' + (n.w + 8) + '" height="' + (n.h + 8) + '" rx="' + (r + 3) + '"/>' +
    '<rect class="w-box" x="' + flowNum(x) + '" y="' + flowNum(y) + '" width="' + n.w + '" height="' + n.h + '" rx="' + r + '"/>' + body +
    (cut ? "<title>" + esc(label) + "</title>" : "") + "</g>";
}

function wing(flow, width, opts) {
  opts = opts || {};
  width = Math.max(720, Math.floor(width) || 0);
  var L = wingLayout(flow, width), now = (flow.now || 0) + (opts.since || 0), follow = wingFollow(L, opts.picked), out = "", px = WING.spine;
  function key(name) { return ' data-key="' + esc(name) + '"'; }
  function on(yes) { return yes ? " data-on" : ""; }
  L.columns.forEach(function (c) { out += wingText("w-col", c[0], 12, c[1], key("col " + c[1])); });
  L.stations.forEach(function (s, i) {
    if (i) out += flowEdge(s.state, "M" + px + " " + (L.stations[i - 1].y + 6) + "V" + (s.y - 6), key("spine " + i) + on(follow));
    s.ids.forEach(function (id) {
      var n = L.byId[id];
      out += flowEdge(n.state, flowCurve(px + 6, s.y, n.x, n.y + n.h / 2), key("in " + id) + on(follow && follow.on[id]));
    });
  });
  L.boxes.forEach(function (b) {
    var step = L.byId[b.id], tasks = b.step.tasks || [], done = tasks.filter(function (t) { return t.state === "completed"; }).length;
    var round = tasks.reduce(function (r, t) { return Math.max(r, t.round || 0); }, 0);
    out += flowEdge(step.state, "M" + (step.x + step.w) + " " + flowNum(step.y + step.h / 2) + "H" + b.x, key("box-in " + b.id) + on(follow && follow.on[b.id])) +
      '<rect class="wing-group"' + key("box " + b.id) + ' x="' + b.x + '" y="' + flowNum(b.y) + '" width="' + b.w + '" height="' + b.h + '" rx="14"/>' +
      wingText("", b.x + 14, b.y + 18, tasks.length ? done + " of " + tasks.length + " done" + (round > 1 ? ", round " + round : "") : "no tasks yet", key("title " + b.id));
  });
  L.edges.forEach(function (e) { out += flowEdge(e.state, e.d, key(e.id) + on(follow && follow.edge(e))); });
  L.stations.forEach(function (s, i) { out += '<g' + key("station " + i) + ">" + flowMark(s.state, px, s.y) + "</g>"; });
  L.nodes.forEach(function (n) { out += wingNode(flow, n, now, follow); });
  return '<svg class="wing" role="group" aria-label="Flow picture, ' + esc(FLOW_STATES[flowState(flow.state)] + (flow.active ? ": " + flowlineLabel(flowSteps(flow)) : "")) + '" viewBox="0 0 ' + width + " " + L.height + '"' +
    (follow ? " data-following" : "") + ">" + out + "</svg>";
}

/* The drawn picture becomes `flow`'s: nodes and lines that are still there are kept, so focus,
 * a running line and the page's scroll position stay as they are. */
function wingUpdate(svg, flow, opts) {
  var html = wing(flow, (opts && opts.width) || svg.viewBox.baseVal.width, opts);
  if (svg.__html === html) return;
  var template = document.createElement("template");
  template.innerHTML = html;
  var next = template.content.firstChild;
  ["aria-label", "viewBox"].forEach(function (name) {
    if (svg.getAttribute(name) !== next.getAttribute(name)) svg.setAttribute(name, next.getAttribute(name));
  });
  svg.toggleAttribute("data-following", next.hasAttribute("data-following"));
  morphChildren(svg, next);
  svg.__html = html;
}
