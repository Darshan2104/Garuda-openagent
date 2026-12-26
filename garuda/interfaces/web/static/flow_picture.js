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
 * The same input gives the same string, so a live page replaces a strip only when the string
 * changed. States: running, waiting, queued, completed, failed, crashed, paused, cancelled; a
 * missing state is queued, any other word is drawn as unknown. Everything is SVG attributes and
 * classes: the CSP forbids inline styles. Uses only esc() from core.js. */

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
