/* Activity (#1273): every run in one list, newest first (#/activity?q=…&status=…&flow=…&model=…).
 *
 * The rows come from /api/activity: the Sessions row with the Runs figures beside it. Work that
 * is going on now is on top. Runs that stopped long ago without an outcome, and the steps that
 * belong to a flow, are left out and counted in one line, so they never bury recent work; a
 * search looks through all of them. Numbers (#/runs, views_runs.js) is the other half of this
 * page: the charts, the totals and the full table over the same runs.
 *
 * The filters live in the route's query, so a filtered list survives a reload and Back steps
 * through it. The list refreshes itself; a row is replaced only when it changed, so a refresh
 * does not move the reader or take the focus. */

"use strict";

var ACTIVITY_PAGE = 50;
var ACTIVITY_POLL_MS = 15000;
var ACTIVITY_FILTERS = ["q", "status", "flow", "model", "agent", "old", "steps"];

/* One status word per row (activity.py STATUSES): what the reader sees, and its marker. */
var ACTIVITY_STATUS = {
  working: ["Working", "running"], waiting: ["Needs you", "waiting"], queued: ["Queued", "queued"],
  paused: ["Paused", "paused"], completed: ["Done", "completed"], failed: ["Failed", "failed"],
  refused: ["Refused", "failed"], cancelled: ["Stopped", "cancelled"], crashed: ["Crashed", "crashed"],
  no_outcome: ["No outcome", "unknown"]
};

var HARNESS_NAMES = { claude: "Claude Code", codex: "Codex", opencode: "OpenCode", cursor: "Cursor",
                      pi: "Pi", goose: "Goose", omp: "oh-my-pi", native: "Garuda's own agent" };

function harnessName(id) {
  return Object.prototype.hasOwnProperty.call(HARNESS_NAMES, id) ? HARNESS_NAMES[id] : (id || "unknown");
}

/* What a person calls this run: its name, else the first line of what was asked. */
function runName(row) {
  return row.name || fmt.truncate(firstLine(row.typed_task || row.task), 120) || String(row.session_id || "").slice(0, 8);
}

function activityFilters() {
  var params = routeParams();
  var filters = {};
  ACTIVITY_FILTERS.forEach(function (key) { filters[key] = params[key] || ""; });
  // Links to the old Sessions list said `state`, with the read model's words.
  if (!filters.status && params.state) filters.status = params.state;
  if (filters.status === "running") filters.status = "working";
  if (filters.status === "abandoned" || filters.status === "unknown") filters.status = "no_outcome";
  return filters;
}

function activityHash(filters) {
  var params = new URLSearchParams();
  ACTIVITY_FILTERS.forEach(function (key) { if (filters && filters[key]) params.set(key, filters[key]); });
  return "#/activity" + (params.toString() ? "?" + params.toString() : "");
}

/* List | Numbers: the two halves of Activity. A search and the filters both know go along. */
function activitySwitchHtml(current, filters) {
  var shared = { q: filters.q, status: filters.status, agent: filters.agent };
  var numbers = new URLSearchParams();
  Object.keys(shared).forEach(function (key) {
    var value = key === "status" && shared.status === "working" ? "running" : shared[key];
    if (value) numbers.set(key, value);
  });
  var links = [["list", activityHash(shared), "List"],
               ["numbers", "#/runs" + (numbers.toString() ? "?" + numbers.toString() : ""), "Numbers"]];
  return links.map(function (link) {
    return '<a href="' + esc(link[1]) + '" data-half="' + link[0] + '"' +
      (link[0] === current ? ' aria-current="page"' : "") + ">" + link[2] + "</a>";
  }).join("");
}

function activityHeadHtml(current, filters) {
  return '<div class="act-head"><h1>Activity</h1>' +
    '<nav class="segments" id="activity-switch" aria-label="Show as">' + activitySwitchHtml(current, filters) + "</nav></div>";
}

/* The old list links (#/sessions?q=…&state=…) are this list, under its own address. */
function sessionsLink() {
  history.replaceState(history.state, "", location.pathname + location.search + activityHash(activityFilters()));
  return activityView();
}

function activityView() {
  stopSessionPages();
  reconnectInPlace();
  var filters = activityFilters();
  STATE.filters.sessions = filters;
  var list = STATE.activity = { filters: filters, rows: [], page: null, next: null, seq: 0, busy: false,
                                painted: false, error: null };
  var place = (history.state && history.state.activity) || null;
  render(
    activityHeadHtml("list", filters) +
    '<div class="act-filters" id="activity-filters">' +
    '<input type="search" id="activity-search" data-route-param aria-label="Search every run" ' +
    'placeholder="Search name, task, id or workspace" value="' + esc(filters.q) + '">' +
    activitySelect("status", "Status") + activitySelect("flow", "Flow") + activitySelect("model", "Model") +
    activitySelect("agent", "Agent") + "</div>" +
    '<div class="act-status"><p id="activity-count" role="status">Loading</p><p id="activity-folded"></p></div>' +
    '<div class="notice err" id="activity-error" hidden></div><div id="activity-unreadable"></div>' +
    '<ol class="row-list act-list" id="activity-list" aria-label="Runs"></ol>' +
    '<div id="activity-none"></div>' +
    '<p class="act-more"><button type="button" class="btn" id="activity-more" hidden>Show more</button></p>'
  );
  paintActivityFilters(list);
  wireActivity(list);
  if (place) list.wanted = place;
  list.poller = new Poller(function () { return refreshActivity(list); }, ACTIVITY_POLL_MS).start();
  return Promise.resolve();
}

function activitySelect(key, label) {
  return '<select id="activity-' + key + '" data-filter="' + key + '" data-route-param aria-label="' + label + '"></select>';
}

function wireActivity(list) {
  var typing = null;
  el("activity-search").addEventListener("input", function (event) {
    clearTimeout(typing);
    var value = event.target.value;
    typing = setTimeout(function () { setActivityFilter(list, { q: value.trim() }, false); }, 250);
  });
  el("activity-filters").addEventListener("change", function (event) {
    var key = event.target.getAttribute("data-filter");
    if (!key) return;
    var change = { q: el("activity-search").value.trim() };
    change[key] = event.target.value;
    setActivityFilter(list, change, true);
  });
  document.querySelector(".act-status").addEventListener("click", function (event) {
    var button = event.target.closest("button[data-show]");
    if (!button) return;
    var change = {};
    change[button.getAttribute("data-show")] = button.getAttribute("data-value");
    setActivityFilter(list, change, true);
  });
  el("activity-none").addEventListener("click", function (event) {
    if (!event.target.closest("#activity-clear")) return;
    el("activity-search").value = "";
    setActivityFilter(list, { q: "", status: "", flow: "", model: "", agent: "" }, true);
    el("activity-search").focus();
  });
  el("activity-more").addEventListener("click", function () { moreActivity(list); });
  // Back from a run returns to the same rows at the same place; a link to Activity starts fresh.
  el("activity-list").addEventListener("click", function () {
    history.replaceState({ activity: { count: list.rows.length, y: Math.round(window.scrollY) } }, "");
  }, true);
}

/* Choosing adds a history entry, so Back undoes it; typing replaces the current one. */
function setActivityFilter(list, change, push) {
  if (STATE.activity !== list) return;
  var changed = Object.keys(change).some(function (key) { return list.filters[key] !== change[key]; });
  if (!changed) return;
  Object.keys(change).forEach(function (key) { list.filters[key] = change[key]; });
  setRouteParams(list.filters, { push: push });
  paintHost("activity-switch", activitySwitchHtml("list", list.filters));
  list.wanted = null;
  list.fresh = true;  // the next answer replaces the rows, whatever was loaded before
  paintActivityFilters(list);
  loadActivity(list, 0, ACTIVITY_PAGE);
}

/* One request counts: a newer one drops the answer of the one before. */
function loadActivity(list, offset, limit) {
  var seq = ++list.seq;
  var params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  ["q", "status", "flow", "model", "agent"].forEach(function (key) {
    if (list.filters[key]) params.set(key, list.filters[key]);
  });
  if (list.filters.old) params.set("fold", "0");
  if (list.filters.steps) params.set("steps", "1");
  list.busy = true;
  return api("/api/activity?" + params.toString()).then(function (page) {
    if (STATE.activity !== list || seq !== list.seq) return;
    list.busy = false;
    acceptActivity(list, page, offset);
  }, function (err) {
    if (STATE.activity !== list || seq !== list.seq) return;
    list.busy = false;
    if (isSuperseded(err)) return;
    if (err.status === 401) { stopSessionPages(); render(tokenRequiredPanel()); return; }
    list.error = err;
    paintActivityError(list);
    paintActivityMore(list);
  });
}

/* The loaded rows again from the top: new runs appear and changed rows are replaced. */
function refreshActivity(list) {
  // While unreachable the app's one probe asks (core.js); onReconnect polls again.
  if (STATE.activity !== list || list.busy || CONNECTION.down) return null;
  var count = Math.max(ACTIVITY_PAGE, list.rows.length, list.wanted ? list.wanted.count : 0);
  return loadActivity(list, 0, Math.min(500, count));
}

function moreActivity(list) {
  if (STATE.activity !== list || list.next === null) return;
  list.focusFrom = list.rows.length;
  loadActivity(list, list.next, ACTIVITY_PAGE);
  paintActivityMore(list);
}

function acceptActivity(list, page, offset) {
  var seen = {};
  // A refresh of the first rows keeps the older ones already loaded; an older page is added.
  var before = offset ? list.rows : [];
  var after = offset || list.fresh ? [] : list.rows.slice(page.rows.length);
  var kept = after.length > 0;
  list.rows = before.concat(page.rows, after).filter(function (row) {
    if (seen[row.session_id]) return false;
    seen[row.session_id] = true;
    return true;
  });
  if (!kept) list.next = page.next_offset;
  list.fresh = false;
  list.page = page;
  list.error = null;
  list.painted = true;
  paintActivity(list);
  if (list.wanted) { window.scrollTo(0, list.wanted.y); list.wanted = null; }
  if (offset && list.focusFrom && list.rows[list.focusFrom]) {
    var row = el("activity-list").querySelector('[data-key="run:' + cssEscape(list.rows[list.focusFrom].session_id) + '"] a');
    if (row) row.focus();
  }
  list.focusFrom = null;
}

/* --- painting --------------------------------------------------------------------------- */

function paintActivity(list) {
  var page = list.page;
  paintActivityError(list);
  paintHost("activity-unreadable", unreadableNote(page));
  paintActivityFilters(list);
  paintActivityCount(list);
  paintActivityRows(list);
  var narrowed = ["q", "status", "flow", "model", "agent"].some(function (key) { return list.filters[key]; });
  var none = "";
  if (!list.rows.length && !page.total) {
    none = '<div class="blank"><h2>Nothing has run yet.</h2><p>Every run lands here: what it was asked, how it ended and what it cost.</p>' +
      '<div class="blank-actions"><a class="btn btn-primary btn-large" href="#/start">Start something</a></div>' +
      '<p>Or in a terminal: <code>garuda run --bg -t &quot;your task&quot;</code></p></div>';
  } else if (!list.rows.length && narrowed) {
    none = '<div class="blank"><h2>No run matches.</h2><div class="blank-actions"><button type="button" class="btn" id="activity-clear">Clear search and filters</button></div></div>';
  } else if (!list.rows.length) {
    none = '<div class="blank"><h2>Nothing recent.</h2><p>Only older runs without an outcome are recorded here.</p></div>';
  }
  paintHost("activity-none", none);
  paintActivityMore(list);
}

function paintActivityError(list) {
  var box = el("activity-error");
  if (!box) return;
  box.hidden = !list.error;
  if (!list.error) return;
  box.innerHTML = '<div class="notice-title">' + (list.painted ? "Could not refresh this list" : "Could not load the runs") +
    '</div><div class="notice-body">' + esc(apiErrorText(list.error)) +
    (list.painted ? " What was loaded stays below, and it tries again on its own." : "") + "</div>";
  if (!list.painted) paintHost("activity-count", "");
}

function plural(n, one, many) {
  return n.toLocaleString("en-US") + " " + (n === 1 ? one : many || one + "s");
}

function paintActivityCount(list) {
  var page = list.page, shown = list.rows.length;
  paintHost("activity-count", esc(shown < page.matched
    ? shown.toLocaleString("en-US") + " of " + plural(page.matched, "run")
    : plural(page.matched, "run")));
  var lines = [];
  function line(text, key, value, word) {
    lines.push("<span>" + esc(text) + ' <button type="button" class="act-link" data-show="' + key + '" data-value="' + value + '">' +
      word + "</button></span>");
  }
  if (page.folded.stopped) {
    line(plural(page.folded.stopped, "older run") + " stopped without an outcome.", "old", "1", "Show them");
  } else if (list.filters.old) {
    line("Older runs without an outcome are included.", "old", "", "Hide them");
  }
  if (page.folded.steps) {
    line(plural(page.folded.steps, "step") + (page.folded.steps === 1 ? " is" : " are") + " inside their flows.", "steps", "1", "List them");
  } else if (list.filters.steps) {
    line("Steps of flows are listed too.", "steps", "", "Hide them");
  }
  paintHost("activity-folded", lines.join(" "));
}

/* The selects keep their node (and focus); only their options change, and only when needed. */
function paintActivityFilters(list) {
  var page = list.page || { counts: {}, flows: [], models: [], agents: [] };
  var statuses = Object.keys(ACTIVITY_STATUS).map(function (key) {
    var count = page.counts[key] || 0;
    if (key === "no_outcome") count += page.counts.crashed || 0;  // a crash recorded none either
    return { value: key, count: count, text: ACTIVITY_STATUS[key][0] + (count ? " (" + count.toLocaleString("en-US") + ")" : "") };
  }).filter(function (option) { return option.count || list.filters.status === option.value; });
  function named(items) { return items.map(function (item) { return { value: item.name, text: item.name }; }); }
  activityOptions(list, "status", "Any status", statuses);
  activityOptions(list, "flow", "Any flow", named(page.flows));
  activityOptions(list, "model", "Any model", named(page.models));
  activityOptions(list, "agent", "Any agent", named(page.agents));
}

function activityOptions(list, key, any, options) {
  var select = el("activity-" + key);
  if (!select) return;
  var chosen = list.filters[key];
  if (chosen && !options.some(function (o) { return o.value === chosen; })) options = options.concat({ value: chosen, text: chosen });
  var html = '<option value="">' + any + "</option>" + options.map(function (o) {
    return '<option value="' + esc(o.value) + '">' + esc(fmt.truncate(o.text, 60)) + "</option>";
  }).join("");
  if (select.__html !== html) { select.innerHTML = html; select.__html = html; }
  select.value = chosen;
  select.hidden = !options.length;  // nothing to choose from: no flow has run yet
}

/* Work going on now, then by day, so a long list has places to stop. */
function activityGroup(row) {
  if (["working", "waiting", "queued"].indexOf(row.activity.status) !== -1) return "Now";
  var at = new Date(row.updated_at);
  if (isNaN(at.getTime())) return "Time not recorded";
  var today = new Date();
  today.setHours(0, 0, 0, 0);
  var days = Math.ceil((today.getTime() - at.getTime()) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "Earlier this week";
  return at.toLocaleDateString([], { month: "long", year: "numeric" });
}

/* Rows by key: a row is replaced only when its HTML changed and moved only when the order
 * did. A replaced row that had the focus gives it to the same link of the new one. */
function paintActivityRows(list) {
  var host = el("activity-list");
  if (!host) return;
  var wanted = [];
  var group = null;
  list.rows.forEach(function (row) {
    var next = activityGroup(row);
    if (next !== group) {
      wanted.push({ key: "group:" + next, html: '<li class="act-day" data-key="' + esc("group:" + next) + '"><h2>' + esc(next) + "</h2></li>" });
      group = next;
    }
    wanted.push({ key: "run:" + row.session_id, html: activityRowHtml(row) });
  });
  var existing = {};
  Array.prototype.forEach.call(host.children, function (node) { existing[node.getAttribute("data-key")] = node; });
  var previous = null;
  wanted.forEach(function (item) {
    var node = existing[item.key];
    if (!node || node.__html !== item.html) {
      var holder = document.createElement("ol");
      holder.innerHTML = item.html;
      var fresh = holder.firstElementChild;
      fresh.__html = item.html;
      if (node) {
        var links = Array.prototype.slice.call(node.querySelectorAll("a"));
        var at = links.indexOf(document.activeElement);
        host.replaceChild(fresh, node);
        if (at >= 0) (fresh.querySelectorAll("a")[at] || fresh.querySelector("a")).focus({ preventScroll: true });
      }
      node = fresh;
    }
    delete existing[item.key];
    var slot = previous ? previous.nextElementSibling : host.firstElementChild;
    if (slot !== node) host.insertBefore(node, slot);
    previous = node;
  });
  Object.keys(existing).forEach(function (key) { existing[key].remove(); });
}

function activityRowHtml(row) {
  var id = String(row.session_id || "");
  var facts = row.activity;
  var status = ACTIVITY_STATUS[facts.status];
  var word = facts.status === "paused" && pauseLabel(row.pause) === "interrupted" ? "Interrupted" : status[0];
  var task = fmt.truncate(firstLine(row.typed_task || row.task), 90);
  var note = [];
  if (row.name && task && task !== row.name) note.push(task);
  if (row.kind === "flow") note.push(facts.flow || "flow");
  else if (row.runtime && row.runtime !== "native") note.push(harnessName(row.runtime));
  if (facts.models.length) note.push(facts.models.slice(0, 2).join(", ") + (facts.models.length > 2 ? " and " + (facts.models.length - 2) + " more" : ""));
  var more = "";
  function why(text) { return '<span class="act-why">' + esc(text) + "</span>"; }
  if (row.origin === "consult") more += "<span>consult</span>";
  if (row.flow_step) more += flowStepLinkHtml(row.flow_step);
  var died = dashboardCrashPill(row);
  if (died) more += '<span class="act-why" data-state="' + esc(died.label) + '">' + esc(died.label) + "</span>";
  if (row.pause) more += pauseLineHtml(row.pause, id);
  else if (facts.stop && facts.stop.step && facts.status === "failed") more += why("stopped at step " + facts.stop.step);
  if (row.queue && facts.status === "queued") more += why(queueText(row.queue));
  var asks = row.approvals_live || 0, expired = (row.approvals_pending || 0) - asks;
  if (asks) more += why(plural(asks, "approval") + " waiting");
  if (expired > 0) more += "<span>" + esc(expired) + " expired</span>";
  more += resumeLinkHtml(row);
  // How it ended is not whether anything checked it: two facts, two columns.
  var verdict = (row.verification || {}).status;
  var checked = verdict === "passed" ? "Verified" : verdict === "failed" ? "Check failed"
    : facts.status === "completed" ? "Not verified" : "";
  var figures = [];
  // The recorded time stops at the record's last write: work going on is timed to now.
  var going = facts.status === "working" || facts.status === "waiting";
  var took = going ? Date.now() - Date.parse(row.created_at) : row.run.duration_ms;
  if (typeof took === "number" && took >= 0) figures.push(durationText(took));
  if (typeof row.run.cost_usd === "number") figures.push(moneyText(row.run.cost_usd));
  return '<li class="act-row" data-key="' + esc("run:" + id) + '" data-session="' + esc(id) + '" data-status="' + esc(facts.status) + '"' +
    (row.pause ? ' data-pause="' + esc(row.pause.kind) + '"' : "") + ">" +
    '<span class="state" data-state="' + status[1] + '">' + esc(word) + "</span>" +
    '<div class="act-main"><a class="row-name act-open" href="#/sessions/' + encodeURIComponent(id) + '">' + esc(runName(row)) + "</a>" +
    '<span class="row-note">' + esc(note.join(", ")) + "</span>" + (more ? '<span class="act-extra">' + more + "</span>" : "") + "</div>" +
    '<span class="act-check" data-check="' + esc(verdict || "unknown") + '">' + esc(checked) + "</span>" +
    '<span class="row-end">' + relativeTimeHtml(row.updated_at) + (figures.length ? '<span class="act-figures">' + esc(figures.join(", ")) + "</span>" : "") + "</span></li>";
}

/* "24 min", "1 h 5 min": a time a person reads, beside fmt.duration's exact one. */
function durationText(ms) {
  if (typeof ms !== "number") return "unknown";
  if (ms < 1000) return "under a second";
  if (ms < 60000) return Math.round(ms / 1000) + " s";
  var minutes = Math.round(ms / 60000);
  if (minutes < 60) return minutes + " min";
  return Math.floor(minutes / 60) + " h" + (minutes % 60 ? " " + (minutes % 60) + " min" : "");
}

function moneyText(usd) {
  if (typeof usd !== "number") return "unknown";
  return usd > 0 && usd < 0.01 ? "under $0.01" : "$" + usd.toFixed(2);
}

function paintActivityMore(list) {
  var more = el("activity-more");
  if (!more) return;
  more.hidden = list.next === null || list.next === undefined;
  more.disabled = list.busy;
  if (!more.hidden) more.textContent = list.busy ? "Loading" : "Show " + Math.min(ACTIVITY_PAGE, list.page.matched - list.rows.length) + " more";
}

onReconnect(function () { if (STATE.activity) STATE.activity.poller.now(); });
