/* The flow page's picture (#1270): figures, the drawing, the details beside it, the phone list.
 *
 * It lives at the top of a flow's session page, in #flow-picture-host, and reads
 * GET /api/sessions/<id>/picture by itself: every few seconds while the flow works, once when it
 * is over. Every update is patched in place (wingUpdate, morphInto), so the focus, the picked
 * node, an opened list and the scroll position stay. Names, reasons and assignments come from
 * people and agents: always escaped text. */

"use strict";

var FLOW_POLL_MS = 3000;
var FLOW_LIST_BELOW = 860;   // under this window width the picture is a list
var FLOW_ASIDE_ABOVE = 1240; // over it the details are beside the picture

/* Called with every read of the session's row: starts the picture once, and again when a
 * flow that was over works again (a resume). */
function watchFlowPicture(page) {
  var host = el("flow-picture-host");
  if (!host) return;
  if (!page.picture) page.picture = new FlowPicture(page.id, host);
  if (isActive(page.row.state)) page.picture.start();
}

function FlowPicture(id, host) {
  var self = this;
  this.id = id;
  this.host = host;
  this.flow = null;
  this.at = 0;         // performance.now() of the answer drawn
  this.picked = null;
  this.error = null;
  this.poller = null;
  host.innerHTML = '<section class="flow-page" id="flow-page"><div class="flow-figures" id="flow-figures"></div>' +
    '<p class="visually-hidden" id="flow-said" role="status"></p>' +
    '<div class="flow-stage"><div id="flow-stage"></div><aside class="flow-aside panel" id="flow-aside" aria-label="Details"></aside></div></section>';
  el("flow-stage").innerHTML = '<div role="status"><span class="visually-hidden">Loading the flow picture</span>' +
    '<svg class="bone" height="230" aria-hidden="true"><rect x="0" y="28" width="16%" height="44" rx="11"/><rect x="0" y="92" width="16%" height="44" rx="11"/>' +
    '<rect x="0" y="156" width="16%" height="44" rx="11"/><rect x="50%" y="60" width="14%" height="44" rx="11"/><rect x="80%" y="50" width="19%" height="64" rx="11"/></svg></div>';
  el("flow-aside").hidden = true;
  host.addEventListener("click", function (event) { self.click(event); });
  host.addEventListener("keydown", function (event) { self.key(event); });
  this.onResize = function () { if (window.innerWidth !== self.width) self.paint(); };
  window.addEventListener("resize", this.onResize);
  this.clock = setInterval(function () { self.tick(); }, 1000);
  this.start();
}

FlowPicture.prototype.start = function () {
  var self = this;
  if (this.poller && !this.poller.stopped) return;
  this.poller = new Poller(function () { return self.read(); }, FLOW_POLL_MS).start();
};

FlowPicture.prototype.stop = function () {
  if (this.poller) this.poller.stop();
  clearInterval(this.clock);
  window.removeEventListener("resize", this.onResize);
};

FlowPicture.prototype.read = function () {
  var self = this;
  return api("/api/sessions/" + encodeURIComponent(this.id) + "/picture").then(function (flow) {
    if (!self.host.isConnected) return;
    self.flow = flow;
    self.at = performance.now();
    self.error = null;
    if (!flow.active) self.poller.stop();
    self.paint();
  }).catch(function (err) {
    if (isSuperseded(err) || !self.host.isConnected || isConnectionError(err)) return;  // the page's banner says the last
    self.error = err;
    self.paint();
  });
};

FlowPicture.prototype.since = function () { return (performance.now() - this.at) / 1000; };
FlowPicture.prototype.now = function () { return this.flow.now + this.since(); };

/* The clocks: only their own text changes, and only while the flow works. */
FlowPicture.prototype.tick = function () {
  if (!this.flow || !this.flow.active || document.hidden || CONNECTION.down) return;
  var since = this.since();
  this.host.querySelectorAll("[data-tick]").forEach(function (node) {
    node.textContent = flowClock(Number(node.getAttribute("data-tick")) + since * Number(node.getAttribute("data-rate")));
  });
};

FlowPicture.prototype.paint = function () {
  var flow = this.flow, stage = el("flow-stage"), aside = el("flow-aside");
  this.width = window.innerWidth;
  if (this.error && !flow) {
    aside.hidden = true;
    stage.innerHTML = '<div class="panel" id="flow-picture-error"><p><b>The picture could not be loaded.</b> The flow itself is not affected; its steps are listed below.</p>' +
      '<p class="meta">' + esc(apiErrorText(this.error)) + '</p><button type="button" class="btn btn-small" data-flow-retry>Try again</button></div>';
    return;
  }
  if (!flow) return;
  morphInto(el("flow-figures"), flowFiguresHtml(flow, this.now()));
  var said = flowSaid(flow);
  if (el("flow-said").textContent !== said) el("flow-said").textContent = said;
  // A picked task that is gone (a new attempt began) leaves the picture whole again.
  if (this.picked && !flowFind(flow, this.picked)) this.picked = null;
  var steps = (flow.groups || []).length;
  if (!steps) {
    aside.hidden = true;
    stage.innerHTML = '<p class="meta">' + (flow.steps_known ? "This flow recorded no steps." : "This flow's steps could not be read from its record.") + "</p>";
    return;
  }
  if (this.width < FLOW_LIST_BELOW) {
    aside.hidden = true;
    if (stage.firstElementChild && !stage.querySelector(".flow-list")) stage.innerHTML = "";
    morphInto(stage, flowListHtml(flow, this.now()));
    return;
  }
  aside.hidden = false;
  var svg = stage.querySelector("svg.wing"), width = Math.floor(stage.clientWidth);
  var opts = { picked: this.picked, since: this.since(), width: width };
  if (svg) wingUpdate(svg, flow, opts);
  else { stage.innerHTML = wing(flow, width, opts); stage.__html = null; }
  morphInto(aside, flowAsideHtml(flow, this.picked, this.now()));
};

/* --- picking ---------------------------------------------------------------------- */

FlowPicture.prototype.pick = function (id, focus) {
  this.picked = id;
  this.paint();
  if (focus === "node") {
    var node = id && el("flow-stage").querySelector('.wing-node[data-id="' + CSS.escape(id) + '"]');
    var target = node || el("flow-aside").querySelector("h2");
    if (target) target.focus();
  }
};

FlowPicture.prototype.click = function (event) {
  if (event.target.closest("[data-flow-retry]")) { this.poller.start(); return; }
  var from = event.target.closest("[data-pick]"), node = event.target.closest(".wing-node");
  if (from) { this.pick(from.getAttribute("data-pick") || null, "node"); return; }
  if (node) this.pick(this.picked === node.getAttribute("data-id") ? null : node.getAttribute("data-id"));
};

/* Enter and Space pick, Escape lets go, and the arrows walk: up and down in a column, left and
 * right to the nearest node of the next one. Tab reaches every node too. */
FlowPicture.prototype.key = function (event) {
  if (event.key === "Escape" && this.picked && !document.querySelector("dialog[open]")) {
    event.preventDefault();
    var was = this.picked, inside = event.target.closest(".wing-node");
    this.pick(null);
    if (!inside) this.focusNode(was);
    return;
  }
  var node = event.target.closest && event.target.closest(".wing-node");
  if (!node || event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    this.pick(this.picked === node.getAttribute("data-id") ? null : node.getAttribute("data-id"));
    return;
  }
  var step = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] }[event.key];
  if (!step) return;
  event.preventDefault();
  var next = flowNeighbour(node, step[0], step[1]);
  if (next) next.focus();
};

FlowPicture.prototype.focusNode = function (id) {
  var node = el("flow-stage").querySelector('.wing-node[data-id="' + CSS.escape(id) + '"]');
  if (node) node.focus(); else { var h = el("flow-aside").querySelector("h2"); if (h) h.focus(); }
};

function flowNeighbour(node, dx, dy) {
  function middle(n) { var b = n.querySelector(".w-box").getBBox(); return { x: b.x, right: b.x + b.width, y: b.y + b.height / 2 }; }
  var here = middle(node), best = null, least = Infinity;
  node.parentNode.querySelectorAll(".wing-node").forEach(function (other) {
    if (other === node) return;
    var at = middle(other), ahead = dx ? (dx > 0 ? at.x - here.right : here.x - at.right) : (at.y - here.y) * dy;
    if (ahead < 0 || (dy && (at.x > here.right || at.right < here.x || ahead === 0))) return;
    var far = dx ? ahead * 3 + Math.abs(at.y - here.y) : ahead + Math.abs(at.x - here.x) / 100;
    if (far < least) { least = far; best = other; }
  });
  return best;
}

/* --- what the page says --------------------------------------------------------------- */

function flowAllTasks(flow) {
  return (flow.groups || []).reduce(function (all, g) { return g.reduce(function (a, s) { return a.concat(s.tasks || []); }, all); }, []);
}

function flowDone(list) { return list.filter(function (w) { return flowState(w.state) === "completed"; }).length; }

function flowFiguresHtml(flow, now) {
  function fact(key, value, label, note, unknown) {
    return '<div data-key="' + key + '"><dt>' + label + "</dt><dd" + (unknown ? " data-unknown" : "") + ">" + value + "</dd>" + (note ? '<dd class="fact-note">' + esc(note) + "</dd>" : "") + "</div>";
  }
  var tasks = flowAllTasks(flow), steps = (flow.groups || []), usage = flow.usage || {}, end = typeof flow.finished_at === "number" ? flow.finished_at : null;
  var sec = typeof flow.started_at !== "number" ? null : flow.active ? now - flow.started_at : end === null ? null : end - flow.started_at;
  var doneSteps = steps.filter(function (g) { return flowDone(g) === g.length; }).length;
  var both = usage.metered_usd !== null && usage.reported_usd !== null;
  var cost = (usage.metered_usd || 0) + (usage.reported_usd || 0), priced = usage.metered_usd !== null || usage.reported_usd !== null;
  var costNote = both ? flowUsd(usage.metered_usd) + " metered, " + flowUsd(usage.reported_usd) + " reported" : usage.reported_usd !== null ? "reported by the harness" : "";
  if (priced && usage.cost_state === "partial") costNote = "at least; some work has no cost" + (costNote ? "; " + costNote : "");
  var none = usage.tokens_state === "none";
  return '<dl class="facts">' +
    fact("time", sec === null ? "unknown" : flow.active ? flowTicking("span", sec, 1) : flowSpan(sec), flow.active ? "elapsed" : "from start to end", "", sec === null) +
    fact("steps", doneSteps + " of " + steps.length, steps.length === 1 ? "step done" : "steps done") +
    (tasks.length ? fact("tasks", flowDone(tasks) + " of " + tasks.length, "tasks done") : "") +
    fact("tokens", usage.tokens === null || none ? (none ? "none yet" : "unknown") : flowTokens(usage.tokens), "tokens", usage.tokens === null ? (none ? "" : "not reported") : usage.tokens_state === "partial" ? "at least; not all reported" : "", usage.tokens === null) +
    fact("cost", priced ? flowUsd(cost) : none ? "none yet" : "unknown", "cost", priced ? costNote : none ? "" : "not reported", !priced) + "</dl>";
}

/* Read out when it changes: which steps work or need something, and how the flow ended. */
function flowSaid(flow) {
  var parts = [];
  (flow.groups || []).forEach(function (g) {
    g.forEach(function (s) {
      if (s.state === "running" || s.state === "waiting") parts.push("Step " + s.step + (s.state === "waiting" ? " needs you." : " is working."));
    });
  });
  if (!flow.active) return "The flow is over: " + (flow.word || FLOW_STATES[flowState(flow.state)]) + ".";
  return parts.join(" ");
}

function flowFind(flow, id) {
  return wingLayout(flow, 1000).byId[id] || null;
}

function flowStateHtml(work) { return '<span class="state" data-state="' + flowState(work.state) + '">' + esc(flowWord(work)) + "</span>"; }

function flowTimeHtml(work, now) {
  var state = flowState(work.state), sec = flowSeconds(work, now);
  if (state === "queued") return "not started";
  if (sec === null) return "unknown";
  return state === "running" || state === "waiting" ? flowTicking("span", sec, 1) : flowSpan(sec);
}

function flowKv(rows) {
  return '<dl class="flow-kv" data-key="kv">' + rows.filter(Boolean).map(function (r) {
    return '<div data-key="' + esc(r[0]) + '"><dt>' + esc(r[0]) + "</dt><dd>" + r[1] + "</dd></div>";
  }).join("") + "</dl>";
}

function flowWorkName(w) {
  if (w.kind === "lead") return "Lead" + (w.work.turn ? ", turn " + w.work.turn : "");
  if (w.kind === "task") return w.work.name || "unknown";
  return w.step.step + (w.step.kind === "parallel" && w.work.role ? ", " + w.work.role : "");
}

/* A list of works as buttons: pick one to follow it. */
function flowWorkList(flow, works, now, key) {
  return '<ul class="flow-now" data-key="' + key + '">' + works.map(function (w) {
    var state = flowState(w.work.state), sec = flowSeconds(w.work, now);
    var time = state === "queued" ? "" : sec === null ? "" : state === "running" || state === "waiting" ? flowTicking("span", sec, 1) : "<span>" + flowSpan(sec) + "</span>";
    return '<li data-key="' + esc(w.id) + '"><button type="button" data-pick="' + esc(w.id) + '"><b>' + esc(flowWorkName(w)) + "</b>" + (time || "<span></span>") +
      '<span class="who">' + (state === "running" ? "" : esc(flowWord(w.work)) + ", ") + esc(flowWho(flow, w.work)) + "</span></button></li>";
  }).join("") + "</ul>";
}

function flowUsageRows(usage) {
  if (!usage || !usage.sessions) return [];
  return [["Tokens", esc(flowTokensText(usage))], ["Cost", esc(flowCostText(usage))]];
}

function flowAsideHtml(flow, picked, now) {
  var layout = wingLayout(flow, 1000), works = layout.works, node = picked && layout.byId[picked];
  var head = function (text) { return '<h2 tabindex="-1" data-key="head">' + esc(text) + "</h2>"; };
  var all = '<button type="button" class="btn btn-small" data-key="all" data-pick="">Show everything</button>';
  if (!node) return head(flowAsideTitle(flow, works)) + flowAsideBody(flow, works, now);

  function session(work) {
    return work.session_id ? '<a class="btn btn-small" data-key="session" href="#/sessions/' + encodeURIComponent(work.session_id) + '">Open its session</a>' : "";
  }
  function runsOn(key) {
    var h = (flow.harnesses || {})[key];
    return h ? esc(h.name) + ", " + esc(h.model || "model unknown") : "unknown";
  }
  function reason(work) { return work.reason ? '<p class="flow-reason" data-key="reason">' + esc(work.reason) + "</p>" : ""; }
  var planned = function (work) { return work.planned && flowState(work.state) === "queued" ? ' <span class="meta">(planned)</span>' : ""; };

  if (node.kind === "role") {
    var spent = flowTimeOf(node.works, now), on = {};
    node.works.forEach(function (w) { if (w.work.harness || flowState(w.work.state) !== "queued") on[runsOn(w.work.harness)] = true; });
    return head(node.name || "Role unknown") + flowKv([["Now", esc(flowRoleWords(node.works))],
      ["Working time", spent.known ? (spent.rate ? flowTicking("span", spent.sec, spent.rate) : flowSpan(spent.sec)) : "unknown"],
      ["Runs on", Object.keys(on).join("<br>") || "unknown"]].concat(flowUsageRows((flow.roles || {})[node.name]))) +
      flowWorkList(flow, node.works.filter(function (w) { return w.kind !== "plan"; }), now, "works") + all;
  }
  if (node.kind === "harness") {
    var busy = flowTimeOf(node.works, now), names = [];
    node.works.forEach(function (w) { var r = w.work.role || "unknown"; if (names.indexOf(r) < 0) names.push(r); });
    return head(node.spec.name || "Harness unknown") + flowKv([["Model", esc(node.spec.model || "unknown")], ["Now", esc(flowRoleWords(node.works))],
      ["Roles", esc(names.join(", "))], ["Working time", busy.known ? (busy.rate ? flowTicking("span", busy.sec, busy.rate) : flowSpan(busy.sec)) : "unknown"],
      node.spec.usage && node.spec.usage.sessions ? ["Sessions", String(node.spec.usage.sessions)] : null].concat(flowUsageRows(node.spec.usage))) +
      (node.spec.usage && node.spec.usage.reported_usd !== null ? '<p class="meta" data-key="note">Reported means the harness\'s own estimate; Garuda did not meter it.</p>' : "") + all;
  }
  if (picked.indexOf("fold|") === 0) {
    return head(node.fold.name) + flowWorkList(flow, works.filter(function (w) { return node.fold.tasks.indexOf(w.work) >= 0; }), now, "works") + all;
  }
  if (picked.indexOf("step|") === 0) {
    var s = node.step, mine = works.filter(function (w) { return w.step === s && w.kind !== "step" && w.kind !== "plan"; }), tasks = s.tasks || [];
    var solo = !mine.length && !(s.planned_members || []).length;
    var tries = (s.attempts || []).length > 1 ? '<section data-key="tries"><h3>Tries</h3><ol class="flow-tries">' + s.attempts.map(function (a) {
      return '<li data-key="try' + esc(a.attempt) + '">' + flowStateHtml(a) + "<span>" + (a.sec === null || a.sec === undefined ? "" : flowSpan(a.sec)) + "</span>" +
        (a.reason ? '<p class="meta">' + esc(a.reason) + "</p>" : "") + "</li>";
    }).join("") + "</ol></section>" : "";
    return head(s.step) + flowKv([["State", flowStateHtml(s)], ["Time", flowTimeHtml(s, now)],
      s.attempt > 1 ? ["Try", String(s.attempt)] : null,
      s.kind === "check" ? ["Runs", "a command, not an agent"] : s.kind === "signoff" ? ["Asks", "you"] : solo ? ["Role", esc(s.role || (flowState(s.state) === "queued" ? "not recorded yet" : "unknown")) + planned(s)] : null,
      solo && s.kind !== "check" && s.kind !== "signoff" ? ["Runs on", (s.harness ? runsOn(s.harness) : flowState(s.state) === "queued" ? "not recorded yet" : "unknown")] : null,
      tasks.length ? ["Tasks", flowDone(tasks) + " of " + tasks.length + " done"] : null].concat(flowUsageRows(s.usage))) + reason(s) + tries +
      (mine.length ? flowWorkList(flow, mine, now, "works") : "") + session(s) + all;
  }
  var w = works.filter(function (x) { return x.id === picked; })[0], t = w.work;
  return head(flowWorkName(w)) + (t.text ? '<p class="flow-doing" data-key="text">' + esc(t.text) + "</p>" : "") +
    flowKv([["State", flowStateHtml(t)], w.kind === "lead" && flowState(t.state) !== "running" ? null : ["Time", flowTimeHtml(t, now)],
      ["Role", esc(t.role || "unknown")], t.agent && t.agent !== t.role ? ["Agent", esc(t.agent)] : null, ["Runs on", runsOn(t.harness)],
      ["Step", esc(w.step.step) + (t.round ? ", round " + esc(t.round) : "")]].concat(flowUsageRows(t.usage))) + reason(t) + session(t) + all;
}

function flowAsideTitle(flow, works) {
  var busy = works.filter(function (w) { return w.work.state === "running"; }).length;
  var asks = works.filter(function (w) { return w.work.state === "waiting"; }).length;
  if (asks) return asks === 1 ? "1 agent needs you" : asks + " agents need you";
  if (busy) return busy === 1 ? "1 agent working" : busy + " agents working";
  if (flow.active) return "Between steps";
  return flow.word || FLOW_STATES[flowState(flow.state)];
}

function flowAsideBody(flow, works, now) {
  var live = works.filter(function (w) { return w.work.state === "waiting"; }).concat(works.filter(function (w) { return w.work.state === "running"; }));
  var hint = '<p class="meta" data-key="hint">Pick anything in the picture to follow it.</p>';
  if (live.length) return hint + flowWorkList(flow, live, now, "live");
  if (flow.active) return '<p class="meta" data-key="hint">The next step starts by itself.</p>';
  // Over: what stopped it, or where the time went.
  var stopped = works.filter(function (w) { return ["failed", "crashed", "paused", "cancelled"].indexOf(flowState(w.work.state)) >= 0 && ["completed", "running"].indexOf(flowState(w.step.state)) < 0; });
  var spent = works.filter(function (w) { return flowSeconds(w.work, now) !== null; })
    .sort(function (a, b) { return flowSeconds(b.work, now) - flowSeconds(a.work, now); }).slice(0, 4);
  return (flow.reason ? '<p class="flow-reason" data-key="reason">' + esc(flow.reason) + "</p>" : "") + hint +
    (stopped.length ? flowWorkList(flow, stopped.slice(0, 6), now, "stopped") : spent.length > 1 ? '<h3 data-key="spent-head">Took the longest</h3>' + flowWorkList(flow, spent, now, "spent") : "");
}

/* --- the phone list --------------------------------------------------------------------- */

function flowListHtml(flow, now) {
  function usage(u) {
    return u && u.sessions ? '<span class="more">' + esc("tokens " + flowTokensText(u) + ", cost " + flowCostText(u)) + "</span>" : "";
  }
  function link(work, text) {
    return work.session_id ? '<a href="#/sessions/' + encodeURIComponent(work.session_id) + '">' + esc(text) + "</a>" : esc(text);
  }
  function rows(works, key) {
    return '<ul class="flow-tasks" data-key="' + key + '">' + works.map(function (w) {
      return '<li data-key="' + esc(w.id) + '">' + flowStateHtml(w.work) + "<b>" + link(w.work, flowWorkName(w)) + "</b><span>" +
        (flowState(w.work.state) === "queued" ? "" : flowTimeHtml(w.work, now)) + '</span><span class="who">' + esc(flowWho(flow, w.work)) + "</span>" +
        (w.work.reason ? '<span class="who">' + esc(w.work.reason) + "</span>" : "") + "</li>";
    }).join("") + "</ul>";
  }
  var works = flowWorks(flow);
  var harnesses = Object.keys(flow.harnesses || {}).map(function (key) {
    var h = flow.harnesses[key], mine = works.filter(function (w) { return w.work.harness === key; });
    if (!mine.length) return "";
    return '<li data-key="' + esc(key) + '"><span class="state" data-state="' + flowMix(mine) + '">' + esc(FLOW_STATES[flowMix(mine)]) + "</span><b>" + esc(h.name) + ", " + esc(h.model || "model unknown") +
      '</b><span></span><span class="who">' + esc(flowUsageLine(h.usage)) + "</span></li>";
  }).join("");
  return '<ol class="flow-list" aria-label="Steps">' + (flow.groups || []).map(function (group, i) {
    var state = flowStateOf(group.map(function (s) { return s.state; }));
    return '<li data-key="group' + i + '" data-state="' + state + '">' + (group.length > 1 ? '<p class="together">' + group.length + " agents at the same time</p>" : "") +
      group.map(function (s) {
        var mine = works.filter(function (w) { return w.step === s && (w.kind === "lead" || w.kind === "task"); }), tasks = s.tasks || [];
        var open = mine.filter(function (w) { return flowState(w.work.state) !== "completed"; }), over = mine.filter(function (w) { return flowState(w.work.state) === "completed"; });
        var who = mine.length ? flowDone(tasks) + " of " + tasks.length + " tasks done" : s.kind === "check" ? "a command" : s.kind === "signoff" ? "asks you" :
          (s.planned_members || []).length ? s.planned_members.map(function (m) { return m.role; }).filter(function (r, k, a) { return a.indexOf(r) === k; }).join(", ") :
            s.role || s.harness ? flowWho(flow, s) : flowState(s.state) === "queued" ? "role not recorded yet" : "role unknown";
        return '<div class="flow-card" data-key="' + esc(s.id) + '" data-state="' + flowState(s.state) + '"><b>' + link(s, s.step || "unknown") + "</b><span>" +
          (flowState(s.state) === "queued" ? "" : flowTimeHtml(s, now)) + '</span><span class="word">' + esc(flowWord(s)) + (s.attempt > 1 ? ", try " + s.attempt : "") + '</span><span class="who">' + esc(who) + "</span>" +
          usage(s.usage) + (s.reason ? '<span class="more">' + esc(s.reason) + "</span>" : "") + "</div>" +
          (open.length ? rows(open, "open " + s.id) : "") +
          (over.length ? '<details class="flow-folded" data-key="over ' + esc(s.id) + '"><summary>' + over.length + " finished</summary>" + rows(over, "over") + "</details>" : "");
      }).join("") + "</li>";
  }).join("") + "</ol>" + '<section class="flow-harnesses" data-key="harnesses"><h2>Harness and model</h2>' + (harnesses ? '<ul class="flow-tasks">' + harnesses + "</ul>" : '<p class="meta">Not recorded.</p>') + "</section>";
}


// Back from an outage: read again now (the page itself stays mounted).
onReconnect(function () {
  var page = STATE.sessionPage;
  if (page && page.picture && page.picture.poller && !page.picture.poller.stopped) page.picture.poller.now();
});
