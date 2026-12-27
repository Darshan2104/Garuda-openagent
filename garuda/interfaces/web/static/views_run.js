/* One page per run (#1273): #/sessions/<id> and #/runs/<id> open the same page.
 *
 * It leads with what came of the run: a headline, the result, or what to do about a failure,
 * with outcome and verification as two separate facts beside it. Under it are four tabs: the
 * Timeline (a summary, or every turn), the flow Picture, Files and Details.
 *
 * Two reads feed it: the session's row (/api/sessions/<id>, what `garuda sessions show`
 * prints) and, for a run with a log of its own, its turns (/api/runs/<id>). Every update is
 * patched in place, so focus, scroll and what is open stay. A cause is only ever what was
 * recorded; where nothing was, the page says so. What a model or a tool wrote is escaped and
 * labelled as theirs. */

"use strict";

var RUN_TABS = [["timeline", "Timeline"], ["picture", "Picture"], ["files", "Files"], ["details", "Details"]];
var RUN_ROWS_SHOWN = 120;    // more than this and the earlier rows wait behind a button
var RUN_GROUP_SHOWN = 60;    // the calls one opened group lists
var RUN_FOLD_CHARS = 700;    // a result longer than this is folded

/* --- mounting ------------------------------------------------------------------------------ */

function sessionDetailView(id) { return runPageView(id, "sessions"); }

/* The router hands over everything after `#/runs/`, the query included; an id never has "?". */
function runDetailView(id) { return runPageView(id.split("?")[0], "runs"); }

function runPageView(id, route) {
  stopSessionPages();
  STATE.openTurns = null;
  STATE.subagentRuns = {};
  STATE.run = null;
  STATE.raw = null;
  var page = STATE.sessionPage = {
    id: id, route: route, row: null, payload: null, logError: null, artifacts: null, sources: null,
    stop: { phase: "idle", message: "" }, syncError: null, refreshing: false, reading: false,
    rowPoller: null, tail: null, streamable: false, picture: null,
    tab: "timeline", view: "summary", failuresOnly: false, allRows: false, open: {}, unfolded: false,
    diff: null, diffRead: false
  };
  render('<div class="loading">Loading run…</div>');
  // `garuda sessions` prints the short id. A prefix is looked up in the list first, so
  // opening one never sends a read that is bound to fail (a 404 in the browser console).
  if (SHORT_SESSION_ID.test(id)) return resolveShortSessionId(page, id);
  return loadSessionDetail(page, id, false);
}

/* `prefixChecked`: the list was already asked about `id` as a prefix and named no other
 * session, so a 404 means no session starts with it. */
function loadSessionDetail(page, id, prefixChecked) {
  return api("/api/sessions/" + encodeURIComponent(id)).then(function (row) {
    if (STATE.sessionPage !== page) return;
    // Drawn: a reconnect polls this page in place instead of mounting it again.
    reconnectInPlace();
    page.row = row;
    page.streamable = sessionStreamable(row);
    openRunRoute(page);
    mountRunPage(page);
    if (isActive(row.state)) startSessionRowPoller(page);
    loadConversationPanel(row.session_id);
    if (sessionReadsEvidence(row)) loadStarterResult(row.session_id);
    if (routeParams().focus === "resume" && el("session-resume")) el("session-resume").scrollIntoView({ block: "center" });
    // Landed here from a dashboard start: the operation and its approvals. A running flow this
    // dashboard owns shows them without the link's ?operation= too: they are answered here.
    var operation = page.operation = routeParams().operation || ownedOperationToWatch(row);
    if (operation) startSessionOperation(page, operation);
    return row.kind === "flow" ? undefined : loadRunLog(page);
  }, function (err) {
    if (isSuperseded(err) || STATE.sessionPage !== page) return;
    if (err.status === 401) { render(tokenRequiredPanel()); return; }
    render(runLoadErrorHtml(err, id, prefixChecked));
  });
}

/* A missing or damaged record says what is wrong, in the server's sentence, with a way on. */
function runLoadErrorHtml(err, id, prefixChecked) {
  if (err.status === 404 && prefixChecked) return sessionPrefixHtml(id, [], err);
  var missing = err.status === 404;
  var title = missing ? "No such run" : err.code === "session_unreadable" ? "This session's record can't be read"
    : err.code === "session_being_written" ? "This session is being written; try again in a moment" : "Could not load the run";
  return '<div class="blank" data-kind="error" id="session-unreadable" data-code="' + esc(err.code || "") + '"><h2>' + esc(title) + "</h2>" +
    "<p>" + esc(err.message) + (err.status && !missing ? " (" + esc(err.code ? err.code + ", " : "") + esc(err.status) + ")" : "") + "</p>" +
    (missing ? "<p>It may have been deleted, or the link came from another session store.</p>" : "") +
    '<div class="blank-actions"><a class="btn" href="#/activity">Activity</a></div></div>';
}

/* Which tab and view the address asks for. A trace link (#/runs/<id>, ?turn=) opens every
 * turn; a flow at work opens on its picture; everything else on the summary. */
function openRunRoute(page) {
  var params = routeParams(), flow = page.row.kind === "flow";
  var tabs = runTabs(page).map(function (t) { return t[0]; });
  page.tab = params.turn ? "timeline" : tabs.indexOf(params.tab) >= 0 ? params.tab
    : flow && page.route === "sessions" && isLive(page.row) && !page.row.pause && !params.view ? "picture" : "timeline";
  page.view = params.turn || params.view === "all" || (page.route === "runs" && params.view !== "summary") ? "all" : "summary";
}

function runTabs(page) {
  return RUN_TABS.filter(function (t) { return t[0] !== "picture" || page.row.kind === "flow"; });
}

function mountRunPage(page) {
  var flow = page.row.kind === "flow";
  var panel = function (name, html) {
    return '<section class="run-tab" id="run-' + name + '" role="tabpanel" aria-labelledby="run-tab-' + name + '" hidden>' + html + "</section>";
  };
  render(
    '<div class="run-page" id="run-root">' +
    '<div class="run-top"><div class="run-lead"><div id="session-head"></div>' +
    '<div id="session-operation-host"></div>' + runAsksShell() +
    '<div id="session-result-host"></div><div class="run-actions" id="run-actions"></div></div>' +
    '<aside class="panel run-facts" aria-label="How it ended"><dl id="session-facts"></dl></aside></div>' +
    '<div class="run-bar"><div class="segments" role="tablist" aria-label="This run" id="run-tabs">' + runTabs(page).map(function (t) {
      return '<button type="button" role="tab" id="run-tab-' + t[0] + '" data-tab="' + t[0] + '" aria-controls="run-' + t[0] + '">' + t[1] + "</button>";
    }).join("") + '</div><span class="meta run-live"><span id="live-events" aria-live="polite"></span> ' +
    '<button type="button" class="btn btn-small" id="live-retry" hidden>Retry now</button></span></div>' +
    panel("timeline",
      '<div class="run-views"><div class="segments" role="group" aria-label="How much to show">' +
      '<button type="button" data-view="summary">Summary</button><button type="button" data-view="all">' + (flow ? "Every attempt" : "Every turn") + "</button></div>" +
      '<button type="button" class="btn btn-small" id="run-failures">Show failures only</button></div>' +
      '<div id="starter-result-host"></div><div id="session-live-step-host"></div><div id="session-orchestrate-host"></div>' +
      '<div id="run-summary"></div><div id="run-all" hidden>' +
      (flow ? '<div id="session-flow-host"></div>' : '<div id="run-trace"></div>') + "</div>") +
    (flow ? panel("picture", '<div id="flow-picture-host"></div>') : "") +
    panel("files", '<div id="run-files-body"></div>') +
    panel("details", '<div class="session-grid"><div id="session-overview-host"></div><div id="session-usage-host"></div>' +
      (flow ? '<div id="session-measure-host"></div>' : "") +
      '<div id="conversation-host"></div><div id="starter-evidence-host"></div><div id="session-evidence-body" class="session-evidence"></div>' +
      '<div id="run-raw"></div></div>') + "</div>");
  var root = el("run-root");
  root.addEventListener("click", function (event) { onRunClick(page, event); });
  root.addEventListener("keydown", onRunTabKey);
  // `toggle` does not bubble; an opened group is filled when it opens, not before.
  root.addEventListener("toggle", function (event) { onRunToggle(page, event); }, true);
  paintSessionPage(page);
  paintRunTabs(page);
}

/* --- tabs and views ------------------------------------------------------------------------- */

function paintRunTabs(page) {
  runTabs(page).forEach(function (t) {
    var on = t[0] === page.tab, tab = el("run-tab-" + t[0]);
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    el("run-" + t[0]).hidden = !on;
  });
  document.querySelectorAll("#run-timeline [data-view]").forEach(function (button) {
    button.setAttribute("aria-pressed", String(button.getAttribute("data-view") === page.view));
  });
  el("run-summary").hidden = page.view !== "summary";
  el("run-all").hidden = page.view !== "all";
  var failures = el("run-failures");
  failures.hidden = page.view !== "summary";
  failures.setAttribute("aria-pressed", String(page.failuresOnly));
  failures.textContent = page.failuresOnly ? "Show everything" : "Show failures only";
  // The trace of a long run is large: it is drawn when it is first looked at.
  if (page.view === "all" && page.tab === "timeline" && page.payload && !el("trace-root")) mountRunTrace(page);
  if (page.tab === "files") { paintRunFiles(page); readRunDiff(page); }
  paintRunPicture(page);
}

/* The picture measures its own width, so it is drawn only while its tab is open, and reads
 * nothing while it is not. */
function paintRunPicture(page) {
  if (page.row.kind !== "flow" || typeof watchFlowPicture !== "function") return;
  if (page.tab === "picture") {
    var fresh = !page.picture;
    watchFlowPicture(page);
    if (!fresh && page.pictureHidden) page.picture.start();
    page.pictureHidden = false;
  } else if (page.picture && !page.pictureHidden) {
    page.pictureHidden = true;
    page.picture.poller.stop();
  }
}

function showRunTab(page, tab, view) {
  if (view) page.view = view;
  page.tab = tab;
  var first = tab === "timeline", all = page.view === "all", byDefault = page.route === "runs";
  setRouteParams({ tab: first && !isLive(page.row) ? null : tab, view: all === byDefault ? null : page.view,
                   turn: first && all ? routeParams().turn : null });
  paintRunTabs(page);
}

function onRunTabKey(event) {
  var tab = event.target.closest && event.target.closest("#run-tabs [role=tab]");
  var step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
  if (!tab || !step || event.metaKey || event.ctrlKey || event.altKey) return;
  event.preventDefault();
  var tabs = Array.prototype.slice.call(document.querySelectorAll("#run-tabs [role=tab]"));
  var next = tabs[(tabs.indexOf(tab) + step + tabs.length) % tabs.length];
  next.click();
  next.focus();
}

function onRunClick(page, event) {
  if (STATE.sessionPage !== page) return;
  var target = event.target, button = target.closest("button, a");
  onSessionHeadClick(page, event);
  if (button && button.hasAttribute("data-act") && button.closest("#session-approvals")) {
    var ask = button.closest(".need");
    ask.focus({ preventScroll: true });  // the buttons are disabled next, which would drop the focus
    answerInboxApproval(ask, button.getAttribute("data-act") === "allow");
    return;
  }
  if (button) {
    var tab = button.getAttribute("data-tab"), view = button.getAttribute("data-view");
    if (tab) {
      event.preventDefault();
      showRunTab(page, tab);
      if (button.getAttribute("role") !== "tab") el("run-tabs").scrollIntoView({ block: "start" });
      return;
    }
    if (view) { showRunTab(page, "timeline", view); return; }
    if (button.id === "run-failures") { page.failuresOnly = !page.failuresOnly; paintRunTabs(page); paintRunSummary(page); return; }
    if (button.id === "run-earlier") { page.allRows = true; paintRunSummary(page); return; }
    if (button.id === "run-unfold") { page.unfolded = !page.unfolded; paintRunTop(page); return; }
    if (button.id === "live-retry") { if (page.tail) page.tail.retry(); return; }
  }
  onTraceClick(event);
}

function onRunToggle(page, event) {
  var key = event.target.getAttribute && event.target.getAttribute("data-group");
  if (!key || !!page.open[key] === event.target.open) return;
  page.open[key] = event.target.open;
  paintRunSummary(page);
}

/* --- painting ------------------------------------------------------------------------------- */

function paintSessionPage(page) {
  keepScrollPosition(function () {
    paintRunTop(page);
    paintRunBody(page);
  });
}

/* The top of the page. A button whose request is still open keeps its node until it answers. */
function paintRunTop(page) {
  var root = el("run-root"), row = page.row;
  if (!root || !row) return;
  if (root.querySelector('.run-top [aria-busy="true"]')) {
    setTimeout(function () { if (STATE.sessionPage === page) paintRunTop(page); }, 300);
    return;
  }
  setPageTitle(runName(row));
  morphInto(el("session-head"), sessionHeadHtml(page));
  paintRunAsks(page);
  morphInto(el("session-result-host"), sessionResultHtml(row, row.output_withheld ? null : page.artifacts, page));
  morphInto(el("run-actions"), runActionsHtml(page));
  morphInto(el("session-facts"), runFactsHtml(row, page.payload));
}

function paintRunBody(page) {
  var row = page.row, artifacts = row.output_withheld ? null : page.artifacts;
  paintHost("session-live-step-host", sessionLiveStepHtml(row), { keepSelection: true });
  paintRunSummary(page);
  if (row.kind === "flow") {
    paintOrchestrate(row);
    morphInto(el("session-flow-host"), flowHtml(row.flow, row.flow_progress, {
      pause: row.pause, id: row.session_id, result: "session-cause", resultLabel: "What to do", artifacts: artifacts,
      ended: flowStopTold(row), resumed: !!(row.dashboard_operation && row.dashboard_operation.resume_operation_id) }));
    // What each attempt's receipt measured, and the flow total.
    morphInto(el("session-measure-host"), row.flow ? flowMeasuredHtml(row.flow) : "");
    paintRunPicture(page);
  }
  paintRunFiles(page);
  morphInto(el("session-overview-host"), sessionOverviewHtml(row));
  morphInto(el("session-usage-host"), sessionUsageHtml(row, page.streamable));
  morphInto(el("session-evidence-body"), sessionEvidenceHtml(row));
  loadLiveIdentity(page);
}

/* Drawn while its tab is open: a long run's edits are many. */
function paintRunFiles(page) {
  if (page.tab === "files") morphInto(el("run-files-body"), runFilesHtml(page));
}

function paintRunSummary(page) {
  var host = el("run-summary");
  if (host) morphInto(host, page.row.kind === "flow" ? runFlowHtml(page) : runTimelineHtml(page));
}

/* --- the run's own log ---------------------------------------------------------------------- */

function loadRunLog(page) {
  if (page.reading) return Promise.resolve();
  page.reading = true;
  var base = "/api/runs/" + encodeURIComponent(page.row.session_id);
  page.sources = page.sources || { detail: base, events: base + "/events", tail: base + "/tail",
                                   buffers: base + "/buffers/", subagents: base + "/subagents/" };
  return api(base).then(function (payload) {
    page.reading = false;
    if (STATE.sessionPage !== page) return;
    page.logError = null;
    takeRunLog(page, payload);
  }, function (err) {
    page.reading = false;
    if (isSuperseded(err) || STATE.sessionPage !== page) return;
    page.logError = err;
    paintRunSummary(page);
  });
}

/* Set before anything is drawn from it: `outputHtml` asks whether buffers exist while it
 * builds a step's body. */
function takeRunLog(page, payload) {
  var first = !page.payload;
  page.payload = STATE.run = payload;
  if (first) {
    STATE.raw = { url: page.sources.events, buffers: page.sources.buffers, subagents: page.sources.subagents,
                  total: payload.event_count, start: 0, count: 0, events: [], loaded: false };
    // An external run with no native log has no raw events to check anything against.
    if (!externalOnly(payload) || payload.event_count) {
      el("run-raw").innerHTML = rawEventsHtml(payload);
      el("raw-filter").addEventListener("input", function () { renderRawEvents(); });
    }
  }
  STATE.raw.total = payload.event_count;
  setText("raw-total", String(payload.event_count));
  paintSessionPage(page);
  if (el("trace-root")) updateTrajectory(payload, page.sources);
  paintRunTabs(page);
  if (first) openAddressedTurn(payload.trajectory);
  followRun(page);
}

function mountRunTrace(page) {
  renderTrajectory(page.payload, page.sources, el("run-trace"));
}

/* One tail at a time. A log that is moving is followed by the trace's own machine (syncLive),
 * which also reads the structure again; one that has not started to move is watched by
 * sessionTail, which hands over with the first new event. */
function followRun(page) {
  if (isRunLive(page.payload)) {
    if (page.tail) { page.tail.stop(); page.tail = null; }
    el("live-retry").hidden = true;
    syncLive(page.payload, page.sources);
    return;
  }
  stopLive();
  if (page.tail && !page.tail.ended && !page.tail.stopped) return;
  if (!page.streamable || !isActive(page.row.state) || page.row.crashed) { setText("live-events", ""); return; }
  var from = page.payload.run.events_bytes || 0;
  page.tail = sessionTail(page.row.session_id, {
    keep: false, offset: from,
    onUpdate: function (handle, payload) { onSessionTail(page, handle, payload); }
  });
}

/* The trace machine read the structure again (views_trajectory.js refreshStructure). */
function runLogRefreshed(payload, finished) {
  var page = STATE.sessionPage;
  if (!page || !page.row || !page.sources || payload.run.session_id !== page.row.session_id) return;
  var now = payload.run.state || {}, shown = page.row.state || {};
  takeRunLog(page, payload);
  if (finished || now.work !== shown.work || now.outcome !== shown.outcome) refreshSessionRow(page);
}

/* --- the top: what came out of it --------------------------------------------------------------- */

/* The run's one status word, as Activity says it (activity.py `_status`). */
function runStatus(row) {
  var state = row.state || {};
  if (dashboardCrash(row) || row.crashed) return "crashed";
  if (row.pause) return "paused";
  if (state.work === "queued") return "queued";
  if (state.work === "waiting" || (state.work === "working" && (runAsked(row) > 0 || (row.steps_asking || []).length))) return "waiting";
  if (isActive(state)) return "working";
  return ACTIVITY_STATUS[state.outcome] ? state.outcome : "no_outcome";
}

function runSpent(row) {
  if (typeof row.duration_ms === "number") return row.duration_ms;
  var began = isLive(row) && row.created_at ? new Date(row.created_at).getTime() : NaN;
  return isNaN(began) ? null : Math.max(0, Date.now() - began);
}

/* The headline: what came out of the run, and in the quieter line the one fact beside it. */
function runHeadline(row, payload) {
  var status = runStatus(row), spent = runSpent(row), took = spent === null ? null : durationText(spent);
  var live = row.flow && flowInFlight(row.flow);
  if (status === "completed") {
    return ["Done" + (took ? " in " + took : "") + ".", (row.verification || {}).status === "failed" ? "But its checks failed." : ""];
  }
  if (status === "working") {
    var at = row.flow_progress || live, place = at && at.total ? " " + at.index + " of " + at.total + ":" : "";
    return ["Working" + (took ? " for " + took : "") + ".", !row.flow ? "" : at && at.step
      ? "Step" + place + " " + at.step + (at.attempt > 1 ? ", attempt " + at.attempt : "") + "." : "Between steps."];
  }
  if (status === "waiting") {
    var asking = row.steps_asking || [], asked = runAsked(row);
    return ["It is waiting for you.", asking.length === 1 && asking[0].step ? "Step " + asking[0].step + " needs an answer."
      : asked ? plural(asked, "question") + " to answer." : ""];
  }
  if (status === "queued") return ["Waiting its turn.", row.queue && row.queue.position ? "Number " + row.queue.position + " in the queue." : ""];
  if (status === "paused") {
    var step = row.flow && row.flow.stop && row.flow.stop.step;
    return [pauseLabel(row.pause) === "interrupted" ? "It was interrupted." : "It is paused.", row.pause.kind === "quota"
      ? (typeof row.pause.reset_at === "number" ? "Usage limit, " + pauseResetText(row.pause.reset_at) + "." : "It reached a usage limit.")
      : "Step " + (step || "unknown") + " " + pauseShortText(row.pause) + "."];
  }
  if (status === "failed") return ["It did not finish.", runWhy(row, payload).short || ""];
  if (status === "refused") return ["Garuda refused to run it.", ""];
  if (status === "cancelled") return ["It was stopped.", ""];
  if (status === "crashed") return [dashboardCrash(row) ? "Its dashboard stopped." : "It stopped without an outcome.", ""];
  return ["No outcome was recorded.", ""];
}

function sessionHeadHtml(page) {
  var row = page.row, status = runStatus(row), word = ACTIVITY_STATUS[status];
  var died = dashboardCrashPill(row);
  var label = died ? died.label : row.pause ? (pauseLabel(row.pause) === "interrupted" ? "Interrupted" : word[0]) : word[0];
  var headline = runHeadline(row, page.payload), name = runName(row), task = fmt.truncate(firstLine(row.typed_task || row.task), 120);
  return '<p class="run-back"><a href="' + esc(activityHash(STATE.filters && STATE.filters.sessions)) + '">← Activity</a>' + flowStepLinkHtml(row.flow_step) + "</p>" +
    '<h1><span class="run-name"><b id="session-name">' + esc(name) + "</b>" + (task && task !== name ? " " + esc(task) : "") + '</span><span class="lead-line" id="run-headline"><span>' + esc(headline[0]) + "</span>" +
    (headline[1] ? '<span class="quiet">' + esc(headline[1]) + "</span>" : "") + "</span></h1>" +
    // The headline says how a finished run ended; one at work also has its state's mark.
    '<p class="run-now' + (isLive(row) || page.syncError ? "" : " visually-hidden") + '"><span class="state" id="session-label" data-state="' + word[1] + '" data-label="' + esc(label) + '">' + esc(label) + "</span>" +
    (page.syncError ? '<span class="err-text" id="session-sync">could not refresh: ' + esc(page.syncError) + "</span>"
                    : isLive(row) ? '<span class="meta" id="session-sync">updates by itself</span>' : "") + "</p>";
}

/* Questions someone can still answer: this session's own and, for a flow, its steps'. */
function runAsked(row) {
  return (row.steps_asking || []).reduce(function (n, s) { return n + s.live; }, row.approvals_live || 0);
}

function runAsksShell() {
  return '<section id="session-approvals-panel" aria-label="Questions for you" hidden><ul id="session-approvals"></ul><p id="session-approvals-note" class="meta"></p></section>';
}

/* The requests themselves, with the digest each answer is bound to, come from /api/inbox and are
 * drawn and answered by the approvals sheet's own code. A card stays the same node until its
 * request is gone. */
function paintRunAsks(page) {
  var panel = el("session-approvals-panel"), row = page.row, count = isLive(row) ? runAsked(row) : 0;
  var expired = isLive(row) ? (row.approvals_pending || 0) - (row.approvals_live || 0) : 0;
  if (!count) page.asks = null;
  var asks = page.asks, shown = asks && asks.items;
  syncApprovalCards(el("session-approvals"), shown || [], sheetNeedHtml);
  var note = !count ? "" : asks && asks.error ? "The question could not be loaded: " + esc(apiErrorText(asks.error)) + ' <a href="#/inbox">Open Approvals</a>'
    : !shown ? "Loading the question…" : "";
  // A step can wait on something this dashboard cannot answer: its own page says what.
  if (isLive(row)) (row.steps_asking || []).forEach(function (s) {
    if (!s.live) note += (note ? " " : "") + 'Its question cannot be answered here. <a href="#/sessions/' + encodeURIComponent(s.session_id) + '">Open step ' + esc(s.step || "") + "</a>";
  });
  if (expired > 0) note += (note ? " " : "") + esc(plural(expired, "older request")) + " ran out of time and will be denied.";
  if (el("session-approvals-note").innerHTML !== note) el("session-approvals-note").innerHTML = note;
  // The operation panel above shows the asks of the run it watches itself.
  panel.hidden = !note && !(shown && shown.length);
  if (count && page.asksRow !== row) { page.asksRow = row; readRunAsks(page); }
}

/* Once for each read of the row: the list is this run's part of what waits. */
function readRunAsks(page) {
  api("/api/inbox").then(function (payload) {
    if (STATE.sessionPage !== page || !page.row) return;
    var ids = {};
    [{ session_id: page.row.session_id }].concat(page.row.steps_asking || []).forEach(function (s) { ids["$" + s.session_id] = true; });
    page.asks = { items: openApprovals(payload).filter(function (a) {
      if (a.source === "dashboard-operation" && a.operation_id === page.operation) return false;
      return ids["$" + a.session_id] || (a.covers || []).some(function (c) { return ids["$" + c.session_id]; });
    }) };
    // As on the approvals sheet: an ask listed here is kept alive by the app-level watcher.
    page.asks.items.forEach(function (a) { if (a.source === "dashboard-operation") watchOperation(a.owner); });
    keepScrollPosition(function () { paintRunAsks(page); });
  }, function (err) {
    if (isSuperseded(err) || STATE.sessionPage !== page) return;
    page.asks = { items: page.asks && page.asks.items, error: err };
    paintRunAsks(page);
  });
}

/* The result a person reads first: the agent's own last message, or what the flow's last step
 * wrote. A run that stopped leads with what to do about it. */
function sessionResultHtml(row, artifacts, page) {
  var status = runStatus(row), state = row.state || {}, why = runWhyHtml(row, page && page.payload), said = "", note = "";
  if (row.output_withheld) note = "The output was withheld; it is not shown here.";
  else if (row.final_message && !(why && saysSame(runWhy(row, page && page.payload), row.final_message))) {
    said = '<p class="run-from">' + (status === "completed" ? "What the agent" + (row.kind === "flow" ? "s said they did" : " said it did") : "The agent's last message") + "</p>" +
      agentTextHtml(row.final_message, { cls: "run-said" });
  } else if (isLive(row)) {
    note = status === "queued" ? "It has not started. The result appears here when it finishes." : "The result appears here when it finishes.";
  } else if (status === "completed") {
    // An orchestrate step's answer is in its own card (views_orchestrate.js), not in the session.
    var answer = orchAnswerText(row.flow);
    said = answer || row.kind !== "flow" ? "" : flowOutputHtml(row, artifacts);
    if (!said) note = answer || (row.kind === "flow" ? "This flow stored no final text; the steps below list what each one wrote."
                                                     : "No final message was stored for this run.");
  }
  var from = row.result_from;
  var source = from && from.session_id && (row.final_message || row.files_changed)
    // A role run's parent stores no result of its own: this is its step session's.
    ? '<p class="meta" id="session-result-from">From its step session: <a href="#/sessions/' + encodeURIComponent(from.session_id) + '">step ' +
      esc(from.step || "unknown") + ", attempt " + esc(from.attempt) + "</a>.</p>" : "";
  var read = said.replace(/<pre class="text-original">[^<]*<\/pre>/g, "");  // hidden behind its button
  var long = read && (read.length > RUN_FOLD_CHARS || read.split("\n").length > 9);
  var open = !long || (page && page.unfolded);
  return '<section class="run-result" id="session-result" data-outcome="' + esc(state.outcome || "none") + '">' + why +
    (said ? '<div id="session-final" class="run-final"' + (open ? "" : " data-folded") + ">" + said + "</div>" +
      (long ? '<button type="button" class="btn btn-small" id="run-unfold" aria-expanded="' + !!open + '">' + (open ? "Show less" : "Show all of it") + "</button>" : "")
      : note ? '<p class="lead-sub" id="session-final">' + esc(note) + "</p>" : "") + source + "</section>";
}

/* A failed run often stores its error as its last message: said once is enough. */
function saysSame(why, message) {
  var plain = function (text) { return String(text || "").replace(/\s+/g, " ").trim(); };
  var last = plain(message);
  return !!last && [why.recorded, why.cause].some(function (text) { return plain(text).indexOf(last) >= 0; });
}

/* What can be done from here, the most useful first. Stop asks once more before it sends. */
function runActionsHtml(page) {
  var row = page.row, out = [], files = runFileCount(page);
  // A failed run has it in its "What to do" already.
  var command = runStatus(row) === "failed" ? "" : runContinueCommand(row);
  if (files) out.push('<button type="button" class="btn btn-large' + (runStatus(row) === "completed" ? " btn-primary" : "") + '" data-key="files" data-tab="files">See the ' +
    (files === 1 ? "changed file" : files + " changed files") + "</button>");
  out.push(flowRunAgainHtml(page.starter || row));
  if (command) out.push('<button type="button" class="btn btn-large btn-quiet" data-key="continue" id="run-continue" data-copy-text="' + esc(command) + '" title="' + esc(command) + '">Copy the command to continue it</button>');
  return out.join("") + runStopHtml(page);
}

function runStopHtml(page) {
  var stop = page.stop, html = "";
  if (page.row.background && canAnswer() && (isActive(page.row.state) || stop.phase === "sending")) {
    html = stop.phase === "confirm"
      ? '<span class="stop-confirm" id="session-stop-box" data-key="stop-box">Stop this run? <button type="button" class="btn btn-danger" id="session-stop-confirm">Stop it</button> ' +
        '<button type="button" class="btn" id="session-stop-cancel">Keep it running</button></span>'
      : '<button type="button" class="btn btn-large" id="session-stop" data-key="stop"' + (stop.phase === "sending" ? " disabled" : "") + ">" + (stop.phase === "sending" ? "Stopping…" : "Stop") + "</button>";
  }
  return html + (stop.message ? '<span class="' + (stop.phase === "error" ? "err-text" : "meta") + '" id="session-stop-result" role="status" data-key="stop-result">' + esc(stop.message) + "</span>" : "");
}

/* A run of Garuda's own agent goes on in a terminal; a flow resumes, and a flow's step does
 * not go on by itself. */
function runContinueCommand(row) {
  if (row.kind === "flow" || row.flow_step || isActive(row.state) || row.crashed || (row.runtime && row.runtime !== "native")) return "";
  return (row.event_log || {}).native ? "garuda run --resume " + row.session_id + ' -t "Continue."' : "";
}

/* --- what happened, and what to do --------------------------------------------------------------- */

/* Recorded codes in plain words, with the fix for each. Only a code that was recorded picks an
 * entry; anything else is shown as it was recorded. */
var RUN_CAUSES = {
  "harness.logged_out": { short: "Its harness is logged out.", text: "The harness it runs on is logged out.", fix: "Log in to the harness, then start the run again.", link: ["#/connections", "Open Connections"] },
  "harness.login_expired": { short: "Its login has expired.", text: "The login of the harness it runs on has expired.", fix: "Log in to the harness again, then start the run again.", link: ["#/connections", "Open Connections"] },
  "harness.cli_missing": { short: "Its harness is not installed.", text: "The harness it runs on is not installed on this machine.", fix: "Install the harness, or give the role another one.", link: ["#/connections", "Open Connections"] },
  "harness.disabled": { short: "Its harness is turned off.", text: "The harness it runs on is turned off in the settings.", fix: "Turn it on in settings.yaml (disabled_runtimes), or give the role another harness." },
  "harness.limit_reached": { short: "It reached a usage limit.", text: "The harness reached its usage limit.", fix: "Wait for the limit to reset, or give the role another harness.", link: ["#/usage", "See the limits"] },
  "model.credential_missing": { short: "The model's key is missing.", text: "The model needs a key, and none was found.", fix: "Add the key for this model's provider, then start the run again.", link: ["#/providers", "See the providers"] },
  "spend.exhausted": { short: "It reached its spend limit.", text: "It reached the spend limit it was started with.", fix: "Raise the limit, or make the task smaller, then continue it." },
  "acp.timeout": { short: "The harness stopped answering.", text: "The harness did not answer in time.", fix: "Start the run again. If it happens again, check the harness on Connections.", link: ["#/connections", "Open Connections"] },
  "acp.process_exit": { short: "The harness exited.", text: "The harness's own process ended before the work did.", fix: "Read what it recorded below, then start the run again." },
  "acp.repeated_failure": { short: "The same call kept failing.", text: "The same tool call kept failing the same way, so Garuda ended the turn.", fix: "Fix what the failing call needs, then start the run again." },
  "acp.cancelled": { short: "Its turn was cancelled.", text: "The harness's turn was cancelled.", fix: "Start the run again when you want it to go on." },
  "workspace.missing": { short: "Its folder is missing.", text: "The folder it works in does not exist.", fix: "Create the folder or choose another one, then start the run again." },
  "workspace.not_directory": { short: "Its workspace is not a folder.", text: "The path it was given to work in is not a folder.", fix: "Choose a folder, then start the run again." },
  "workspace.busy": { short: "Its folder is in use.", text: "Another run is working in the same folder.", fix: "Wait for the other run to finish, or start this one with --isolation worktree." },
  "workspace.unavailable": { short: "Its folder went away.", text: "The folder it works in became unavailable.", fix: "Make the folder available again, then start the run again." },
  max_turns: { short: "It used every turn it was allowed.", text: "It used every turn it was allowed before the task was done.", fix: "Continue it with more turns (--max-turns), or make the task smaller." },
  deadline: { short: "It ran out of time.", text: "It ran out of time before the task was done.", fix: "Continue it with more time (--deadline-sec), or make the task smaller." },
  spend_limit: { short: "It reached its spend limit.", text: "It reached the spend limit it was started with.", fix: "Raise the limit, or make the task smaller, then continue it." },
  model_error: { short: "A call to the model failed.", text: "A call to the model failed and could not be retried.", fix: "Fix what the recorded error names, then continue it." },
  environment_unavailable: { short: "Its workspace went away.", text: "Its workspace became unavailable.", fix: "Make the workspace available again, then continue it." },
  critic_rejected: { short: "The critic did not approve the result.", text: "The critic did not approve the result.", fix: "Read what the critic asked for in the timeline, then continue it with that." },
  plan_failed: { short: "It made no plan.", text: "The planning phase did not produce a plan.", fix: "Say more about what you want, then start it again." }
};

/* Recorded, but only that it failed: no more a reason than nothing is. */
var RUN_SAYS_NOTHING = Object.assign(Object.create(null), { error: true, failed: true, unknown: true });

function runCause(code) {
  return Object.prototype.hasOwnProperty.call(RUN_CAUSES, code) ? RUN_CAUSES[code] : null;
}

/* Why a run ended as it did and what to do, from what was recorded: `fix`, `command`, `link`,
 * `cause` (one sentence), `recorded` (the recorder's own words), `code`, `short` (for the
 * headline). `none`: nothing recorded why. */
function runWhy(row, payload) {
  var evidence = (row.failure_evidence || {}).original_cause || {};
  var value = evidence.status === "present" ? evidence.value || {} : {};
  var stop = (row.flow && row.flow.stop) || null;
  var end = payload && payload.trajectory && payload.trajectory.end_reason;
  var code = value.code || (row.error && row.error.code) || (stop && ((stop.cause || {}).code || stop.code)) || (runCause(end) ? end : null);
  var said = failureSentence(row), known = runCause(code), why = { code: code, short: "", none: false };
  var detail = (value.detail && value.detail.value) || (row.error && row.error.detail) || (stop && ((stop.cause || {}).detail || stop.message)) || recordedFailureText(row);
  why.recorded = detail && detail !== code ? humanStamps(fmt.truncate(String(detail), 600)) : "";
  why.next = String(said.next || "").replace(/^Next( \([^)]*\))?: /, "").replace(/^./, function (c) { return c.toUpperCase(); });
  why.command = said.command || null;
  // The command stands under the sentence, with a button to copy it.
  var again = /^garuda flow resume (\S+) runs (it|the step) again/i.exec(why.next);
  if (again) {
    why.command = "garuda flow resume " + again[1];
    why.next = "Resume the flow; it runs the step again." + why.next.slice(again[0].length).replace(/^\./, "");
  }
  if (known) {
    why.cause = known.text + (stop && stop.step ? " It stopped at step " + stop.step + "." : "");
    why.short = known.short;
    why.fix = known.fix;
    why.link = known.link;
    if (row.kind === "flow" && stop && (FLOW_STOPS[stop.code] || {}).resume) {
      why.fix = known.fix.replace(/, then (start|continue) .*$/, ".") + (row.dashboard_operation ? "" : " Then resume the flow.");
      why.command = row.dashboard_operation ? null : "garuda flow resume " + row.session_id;
    }
    return why;
  }
  why.cause = said.cause;
  why.fix = why.next;
  if (stop && stop.step) why.short = "It stopped at step " + stop.step + ".";
  why.none = !row.crashed && !row.pause && (!code || RUN_SAYS_NOTHING[code]) && !why.recorded && !(row.flow && row.flow.state === "interrupted");
  if (row.crashed && !(row.ownership && row.ownership.reconciliation && row.ownership.reconciliation.path)) why.link = ["#/runtimes", "Open recovery"];
  return why;
}

function runCopyHtml(command) {
  return '<p class="run-command"><code>' + esc(command) + '</code> <button type="button" class="btn btn-small" data-copy-text="' + esc(command) + '">Copy</button></p>';
}

var RUN_TONES = { failed: "failed", refused: "failed", crashed: "crashed", paused: "paused" };

/* The tinted block of a run that failed, stopped or paused: the fix first, then what happened. */
function runWhyHtml(row, payload) {
  var crashed = dashboardCrash(row), status = runStatus(row), stop = row.flow && row.flow.stop;
  if (!RUN_TONES[status]) return "";
  var why = runWhy(row, payload), fix = "", happened = "";
  var ownResume = row.dashboard_operation && row.kind === "flow" && (row.resume_check || crashed) &&
    !(row.resume_check && row.resume_check.code === "flow.resume_completed");
  if (ownResume) {
    var after = (row.flow || {}).state === "quarantined" && row.dashboard_operation.resume_operation_id;
    fix = (after ? '<p class="err-text" id="session-quarantine">A resume of this flow could not prove its owned workers ' +
      "closed before its first step, so the flow is quarantined rather than refused: it is never resumed again. " +
      "Inspect the workspace (git status) and start a new run.</p>" : "") +
      (runCause(why.code) ? '<p id="session-next">' + esc(why.fix) + "</p>" : "") + resumeBlockHtml(row);
  } else if (row.pause) {
    fix = pauseBlockHtml(row.pause, row.session_id, "session-pause-block");
  } else {
    fix = '<p id="session-next">' + esc(why.none ? "Nothing recorded why, so there is no fix to suggest. Look at the last thing it did in the timeline, and at the evidence in Details." : why.fix) + "</p>";
    var path = row.crashed && !crashed && ((row.ownership || {}).reconciliation || {}).path;
    var command = why.command || (path ? path.command : why.none ? "" : runContinueCommand(row));
    if (command) fix += runCopyHtml(command);
  }
  var links = (why.link ? '<a class="btn" href="' + why.link[0] + '">' + esc(why.link[1]) + "</a>" : "") + (why.none ? '<button type="button" class="btn" data-tab="details">Open Details</button>' : "");
  if (row.pause) happened = "Paused: " + pauseText(row.pause, stop) + ".";
  else if (!crashed) happened = why.none ? "It ended as " + status + ", and no reason was recorded." : why.cause;
  var recorded = why.recorded && happened.indexOf(why.recorded) < 0 ? why.recorded : "";
  return '<div class="run-fix" id="session-cause" data-state="' + RUN_TONES[status] + '"><h2>What to do</h2>' + fix + (links ? '<div class="need-actions">' + links + "</div>" : "") +
    (happened ? "<h2>What happened</h2><p id=\"run-happened\">" + esc(happened) + "</p>" : "") +
    (recorded ? '<p class="meta" id="run-recorded">Recorded: ' + esc(recorded) + "</p>" : "") +
    (payload && !row.pause ? runWhereHtml(payload) : "") +
    (why.code && !why.none ? '<p class="meta">Code <code>' + esc(why.code) + "</code></p>" : "") + "</div>";
}

/* The turns to open first: where a run that recorded no end stopped, and where things failed. */
function runWhereHtml(payload) {
  if (externalOnly(payload)) return "";
  var ctx = traceContext(payload), at = payload.run.stale ? stoppedAtHtml(payload.trajectory, ctx) : "";
  return at + problemLinksHtml(payload.trajectory, ctx, at ? ctx.lastIndex : undefined);
}

/* --- the facts beside it: outcome and verification are two of them, never one -------------------- */

var RUN_CHECKED = { passed: ["Passed", "completed"], failed: ["Failed", "failed"] };

function runFact(key, name, state, value, note) {
  return '<div data-key="' + key + '" data-fact="' + key + '"><dt>' + esc(name) + "</dt><dd>" +
    (state ? '<span class="state" data-state="' + state + '">' + esc(value) + "</span>" : '<b>' + esc(value) + "</b>") + "</dd>" +
    (note ? '<dd class="meta">' + esc(note) + "</dd>" : "") + "</div>";
}

function runFactsHtml(row, payload) {
  var status = runStatus(row), word = ACTIVITY_STATUS[status], state = row.state || {}, flow = row.flow, note = "";
  if (flow) {
    var steps = flow.steps || [], done = steps.filter(function (s) { return ((s.attempts || []).slice(-1)[0] || {}).status === "done"; }).length;
    note = done + " of " + plural(steps.length, "step") + " finished";
  } else if (status === "crashed") note = "its process is gone";
  else if (status === "completed") note = "the run's own record";
  var outcome = state.outcome ? (state.outcome === "cancelled" ? "Stopped" : state.outcome[0].toUpperCase() + state.outcome.slice(1)) : isLive(row) ? (status === "waiting" ? "Waiting for you" : "Still working") : "Not recorded";
  var verdict = row.verification || {}, checked = RUN_CHECKED[verdict.status];
  var review = flow && flow.review, self = row.self_check, cost = runCost(row, payload), spent = runSpent(row);
  var html = runFact("outcome", "Outcome", row.pause ? "paused" : state.outcome ? word[1] : isLive(row) ? word[1] : "unknown", row.pause ? "Paused" : outcome, note) +
    // Nothing to say about checks while it works; from its end on, always its own fact.
    (isLive(row) && !checked ? "" : runFact("verification", "Verification", checked ? checked[1] : "unknown", checked ? checked[0] : "Not verified",
      checked ? (verdict.authority ? "checked by " + verdict.authority : "") : "no check result was recorded"));
  if (self) html += runFact("self-check", "Self-check", null, String(self.status).replace(/_/g, " "), "the agent's own check, not verification");
  if (review) html += runFact("review", "Review", null, reviewLabel(review), "advice from another agent, not verification");
  html += runFact("cost", "Cost", null, cost[0], cost[1]) +
    runFact("time", "Time", null, spent === null ? "unknown" : durationText(spent), row.ended_at ? "ended " + fmt.when(row.ended_at) : isLive(row) ? "so far" : "its end was not recorded");
  return html + (flow ? "" : runFact("ran-on", "Ran on", null, harnessName(row.runtime || "native"), [String(row.model || "").replace(/^acp:[^\/]*\/?/, ""), row.role && row.role.name ? "role " + row.role.name : ""].filter(Boolean).join(", ")));
}

/* [figure, whose figure it is]. Metered and harness-reported cost are never mixed; what nobody
 * recorded is unknown, never $0. */
function runCost(row, payload) {
  if (row.metered) return [meteredText(row).cost, "metered by Garuda"];
  var total = row.kind === "flow" ? row.step_reported_usage : row.reported_usage;
  if (total && typeof total.cost_usd === "number") {
    var short = row.kind === "flow" && !total.cost_complete;
    return [(short ? "at least " : "") + moneyText(total.cost_usd), "reported by " + (row.kind === "flow" ? "the harnesses" : harnessName(row.runtime)) + ", not metered"];
  }
  var measured = row.kind === "flow" && row.flow && row.flow.measure;
  if (measured && typeof measured.reported_cost_usd === "number") {
    return [(measured.cost_complete ? "" : "at least ") + moneyText(measured.reported_cost_usd), "reported by the harnesses, not metered"];
  }
  var own = payload && payload.run && payload.run.cost_usd;
  if (typeof own === "number") return [moneyText(own), "from the run's own record"];
  return ["unknown", isLive(row) ? "nothing recorded yet" : "nothing recorded a cost"];
}

/* --- the timeline ------------------------------------------------------------------------------- */

/* One row: when, what, and the figure at the end. `open`: more to show under it. */
function runEventHtml(o) {
  var body = o.fold ? '<details data-group="' + esc(o.key) + '" data-key="more"><summary>' + (o.foldName || o.what) + "</summary>" + (o.fold === true ? "" : o.fold) + "</details>" : "";
  return '<li class="run-ev" data-key="' + esc(o.key) + '"' + (o.state ? ' data-state="' + o.state + '"' : "") + '><span class="run-at">' + (o.at || "") + "</span>" +
    '<div class="run-what">' + (o.foldName || !o.fold ? "<p>" + o.what + "</p>" : "") + (o.note ? '<p class="run-note">' + o.note + "</p>" : "") + body + "</div>" +
    '<span class="run-end">' + (o.end || "") + "</span></li>";
}

function runSectionHtml(key, name, lines, rows, empty) {
  return '<section class="run-part" data-key="' + esc(key) + '"><header><h2>' + esc(name) + "</h2>" + lines.filter(Boolean).map(function (l) { return "<p>" + l + "</p>"; }).join("") + "</header>" +
    (rows.length ? '<ol class="run-evs">' + rows.join("") + "</ol>" : '<p class="run-none">' + esc(empty) + "</p>") + "</section>";
}

/* "0:04", "12:30", "1:02:05" after the run began. */
function runClock(iso, began) {
  var at = new Date(iso).getTime() - new Date(began).getTime();
  if (!iso || !began || isNaN(at) || at < 0) return "";
  var s = Math.floor(at / 1000), m = Math.floor(s / 60), h = Math.floor(m / 60);
  return (h ? h + ":" + String(m % 60).padStart(2, "0") : m) + ":" + String(s % 60).padStart(2, "0");
}

function codeHtml(text, limit) { return "<code>" + esc(fmt.truncate(firstLine(text) || "unknown", limit || 90)) + "</code>"; }

/* What one call did, in a few words; its arguments are the model's, so they are code. */
function stepTitle(step) {
  var a = step.arguments || {}, path = a.path || a.file_path;
  switch (step.name) {
    case "read_file": case "read_pdf": case "read_spreadsheet": case "image_read": return "Read " + codeHtml(path);
    case "ls": return "Listed " + codeHtml(path || ".");
    case "glob": case "grep": return "Searched for " + codeHtml(a.pattern || a.query);
    case "write_file": return "Wrote " + codeHtml(path);
    case "edit": case "multi_edit": return "Edited " + codeHtml(path);
    case "bash": case "bash_background": case "tmux_exec": return "Ran " + codeHtml(a.command || a.keys);
    case "web_fetch": return "Opened " + codeHtml(a.url);
    case "web_search": return "Searched the web for " + codeHtml(a.query);
    case "invoke_subagent": return "Asked subagent " + codeHtml(a.subagent || a.name || a.agent);
    case "task_complete": return "Said the work was done";
    default: return "Used " + codeHtml(step.name);
  }
}

function runEdited(step) {
  var a = step.arguments || {}, lines = function (t) { return typeof t === "string" && t ? t.replace(/\n$/, "").split("\n").length : 0; };
  if (step.name === "write_file") return { plus: lines(a.content), minus: 0 };
  if (step.name === "edit") return { plus: lines(a.new_string), minus: lines(a.old_string) };
  if (step.name === "multi_edit" && Array.isArray(a.edits)) {
    return a.edits.reduce(function (n, e) { return { plus: n.plus + lines((e || {}).new_string), minus: n.minus + lines((e || {}).old_string) }; }, { plus: 0, minus: 0 });
  }
  return null;
}

function editedText(sum) { return sum && (sum.plus || sum.minus) ? "+" + sum.plus + " −" + sum.minus : ""; }

function groupTitle(items) {
  if (items.length === 1) return stepTitle(items[0].step);
  var files = {}, searches = 0, count = { write: 0, exec: 0, net: 0 }, others = 0;
  items.forEach(function (i) {
    var family = toolFamily(i.step.name), a = i.step.arguments || {};
    if (family === "write") { files[a.path] = 1; count.write += 1; }
    else if (/^(read_|image_read)/.test(i.step.name)) files[a.path] = 1;
    else if (family === "read") searches += 1;
    else if (family in count) count[family] += 1;
    else others += 1;
  });
  var n = Object.keys(files).length;
  if (count.write) return "Edited " + plural(n, "file") + (n < items.length ? " in " + items.length + " edits" : "");
  if (count.exec) return "Ran " + plural(count.exec, "command");
  if (count.net) return "Looked up " + plural(count.net, "page");
  if (others) return "Used " + codeHtml(items[0].step.name) + (items.every(function (i) { return i.step.name === items[0].step.name; }) ? "" : " and others") + " " + others + " times";
  return [n ? "Read " + plural(n, "file") : "", searches ? (n ? "searched " : "Searched ") + (searches === 1 ? "once" : searches + " times") : ""].filter(Boolean).join(", ");
}

/* The turns as rows: calls of one kind in a row become one, a failure always has its own. */
function runLogRows(traj, ctx) {
  var rows = [], last = null;
  function push(row) { rows.push(row); last = row; }
  (traj.turns || []).forEach(function (turn) {
    var steps = 0, gates = (turn.gates || []).slice(), before = rows.length;
    (turn.phase_index !== null && last && last.phase !== turn.phase_index) && (last = null);
    (turn.model_calls || []).forEach(function (call) {
      if (call.truncated) push({ key: "cut" + call.event_index, bad: true, turn: turn, phase: turn.phase_index, stamp: call.timestamp, what: "<b>Cut off</b>: the model's answer ended too early" });
      (call.tool_steps || []).forEach(function (step) {
        steps += 1;
        var family = toolFamily(step.name), item = { step: step, turn: turn };
        var key = (step.call_event_index === null || step.call_event_index === undefined ? step.result_event_index : step.call_event_index);
        var row = { key: "c" + key + "-" + step.index, turn: turn, phase: turn.phase_index, stamp: call.timestamp, items: [item], family: family };
        var gate = family === "gate" ? gates.shift() : null;
        var working = step.status === "pending" && turnInProgress(turn, ctx);
        if (working) row.now = true;
        else if (step.status === "gate_rejected" || (gate && gate.approved === false)) { row.bad = true; row.gate = gate; }
        else if (step.is_error || ["error", "denied", "pending", "unexecuted"].indexOf(step.status) >= 0) row.bad = true;
        else if (last && last.items && !last.bad && !last.now && last.family === family && family !== "gate" && family !== "subagent") {
          last.items.push(item);
          return;
        }
        push(row);
      });
    });
    gates.forEach(function (gate, i) {
      if (gate.approved === false) push({ key: "g" + turn.index + "-" + i, bad: true, turn: turn, phase: turn.phase_index, gate: gate, items: [] });
    });
    if (turn.environment_unavailable) push({ key: "env" + turn.index, bad: true, turn: turn, phase: turn.phase_index, what: "<b>Its workspace went away</b>" });
    // The harness counted a failure that never became a call (turn_metrics).
    var counted = turnErrors(turn) - turnSteps(turn).filter(function (s) { return s.is_error || s.status === "error"; }).length;
    if (counted > 0) push({ key: "err" + turn.index, bad: true, turn: turn, phase: turn.phase_index, what: "<b>" + plural(counted, "tool error") + "</b> with no call in the log" });
    if (!steps && rows.length === before) {
      var said = (turn.model_calls || []).map(function (c) { return c.content || ""; }).filter(Boolean).join("\n");
      if (said) push({ key: "s" + turn.index, turn: turn, phase: turn.phase_index, stamp: turn.model_calls[0].timestamp, what: "Wrote: " + esc(fmt.truncate(firstLine(said), 160)) });
    }
  });
  return rows;
}

function runLogRowHtml(row, page, traj) {
  var clock = runClock(row.stamp, traj.started_at || page.row.created_at), turn = turnNumber(row.turn);
  var link = turnLinkHtml(traj, row.turn, ' title="Open turn ' + esc(turn) + '"', esc(clock || "turn " + turn));
  var o = { key: row.key, at: link, state: row.bad ? "failed" : row.now ? "running" : "", what: row.what };
  if (row.what) return runEventHtml(o);
  var item = row.items[0], step = item && item.step, open = !!page.open[row.key];
  var spent = row.items.reduce(function (n, i) { return n + (i.step.duration_ms || 0); }, 0);
  o.end = spent >= 1000 ? esc(durationText(spent)) : "";
  if (row.now) { o.what = stepTitle(step); o.end = "now"; return runEventHtml(o); }
  if (row.bad && row.gate) {
    o.what = "<b>Completion rejected</b>";
    o.note = esc(fmt.truncate(firstLine(row.gate.feedback || row.gate.summary), 200));
    o.fold = open ? gateHtml(row.gate) : true;
    o.foldName = "Show why";
    return runEventHtml(o);
  }
  if (row.bad) {
    var words = { denied: "Not allowed", pending: "Never returned", unexecuted: "Never ran", gate_rejected: "Completion rejected" };
    o.what = "<b>" + (words[step.status] || "Failed") + "</b>: " + stepTitle(step);
    var why = step.denial_reason || lastLine(step.content) || STEP_WHY[step.status];
    o.note = why ? esc(fmt.truncate(why, 200)) : "";
    if (step.content) { o.fold = open ? outputHtml(step) : true; o.foldName = "Show output"; }
    return runEventHtml(o);
  }
  var sums = row.items.map(function (i) { return runEdited(i.step); });
  if (row.family === "write") {
    o.end = esc(editedText(sums.reduce(function (n, s) { return s ? { plus: n.plus + s.plus, minus: n.minus + s.minus } : n; }, { plus: 0, minus: 0 })));
  }
  o.what = groupTitle(row.items);
  if (row.family === "gate") {
    o.note = (row.turn.gates || []).some(function (g) { return g.approved; }) ? "Its completion checks agreed." : "";
    return runEventHtml(o);
  }
  if (row.items.length > 1) {
    var shown = row.items.slice(0, RUN_GROUP_SHOWN);
    o.fold = !open ? true : '<ul class="run-calls">' + shown.map(function (i) { return "<li>" + stepTitle(i.step) + runCallBody(i.step) + "</li>"; }).join("") + "</ul>" +
      (row.items.length > shown.length ? '<p class="meta">and ' + (row.items.length - shown.length) + " more in Every turn</p>" : "");
  } else if (row.family !== "read" && (step.content || row.family === "write")) {
    o.fold = open ? runCallBody(step) : true;
  }
  return runEventHtml(o);
}

function runCallBody(step) {
  if (toolFamily(step.name) === "read") return "";
  return toolFamily(step.name) === "write" ? diffHtml(step.name, step.arguments || {}) : outputHtml(step);
}

/* A failing command says what went wrong at its end: "2 failed, 31 passed". */
function lastLine(text) {
  return String(text || "").split("\n").map(function (l) { return l.trim(); }).filter(Boolean).slice(-1)[0] || "";
}

function runTimelineHtml(page) {
  if (page.logError) return '<p class="run-none" id="run-log-error">The log could not be read: ' + esc(apiErrorText(page.logError)) + "</p>";
  if (!page.payload) return '<p class="run-none" role="status">Reading the log…</p>';
  if (externalOnly(page.payload)) return runExternalHtml(page);
  var traj = page.payload.trajectory, ctx = traceContext(page.payload), rows = runLogRows(traj, ctx);
  if (!rows.length) {
    return '<p class="run-none">' + (ctx.live ? "It has not finished its first turn yet; what it does appears here."
      : (page.row.event_log || {}).native || (page.row.event_log || {}).external ? "Its log holds no turns. Either it failed before its first model call, or an older build wrote the log."
        : "This run recorded no log, so there is nothing to list.") + "</p>";
  }
  var shown = page.failuresOnly ? rows.filter(function (r) { return r.bad; }) : rows;
  if (!shown.length) return '<p class="run-none">Nothing in its log failed.</p>';
  var hidden = page.allRows || page.failuresOnly ? 0 : Math.max(0, shown.length - RUN_ROWS_SHOWN);
  shown = shown.slice(hidden);
  var phases = (traj.phases || []).length > 1 ? traj.phases : null, parts = [];
  shown.forEach(function (row) {
    var part = parts[parts.length - 1];
    if (!part || (phases && part.phase !== row.phase)) parts.push(part = { phase: row.phase, rows: [] });
    part.rows.push(runLogRowHtml(row, page, traj));
  });
  var who = [esc(harnessName(page.row.runtime || "native")), page.row.model ? esc(page.row.model) : "", plural((traj.turns || []).length, "turn")];
  return (hidden ? '<p class="run-earlier"><button type="button" class="btn" id="run-earlier">Show the ' + hidden + " earlier rows</button></p>" : "") + parts.map(function (part, i) {
    var phase = phases && phases[part.phase];
    var name = phase ? phase.kind + (phase.attempt ? ", round " + phase.attempt : "") : (page.row.role && page.row.role.name) || page.row.agent || "agent";
    return runSectionHtml("part" + (phase ? part.phase : 0) + "-" + (phase ? "" : i), name, phase
      ? [plural(phase.turn_end - phase.turn_start, "turn"), phase.critic ? (phase.critic.approved ? "the critic approved" : "the critic did not approve") : ""] : who, part.rows, "");
  }).join("");
}

/* An external harness: Garuda keeps counts per turn, not what each call did. */
function runExternalHtml(page) {
  var ext = page.payload.external, rows = (ext.turns || []).filter(function (t) { return !page.failuresOnly || t.error; }).map(function (t) {
    return runEventHtml({ key: "t" + t.turn, at: "turn " + esc(t.turn), state: t.error ? "failed" : "", what: t.error ? "<b>" + plural(t.error, "error") + "</b>" + (t.tool_call ? " in " + plural(t.tool_call, "tool call") : "")
      : t.tool_call ? "Made " + plural(t.tool_call, "tool call") : "Answered without a tool", note: t.approval_request ? "Asked for approval " + (t.approval_request === 1 ? "once" : t.approval_request + " times") + "." : "" });
  });
  return runSectionHtml("external", (page.row.role && page.row.role.name) || harnessName(ext.runtime), [esc(harnessName(ext.runtime)), page.row.model ? esc(page.row.model) : ""], rows,
    page.failuresOnly ? "No error was reported." : "No turns recorded.") + '<p class="meta" id="run-external-note">' + esc(ext.note) + "</p>";
}

/* A flow's steps in order, every attempt a row. The records behind them are in Every attempt. */
function runFlowHtml(page) {
  var row = page.row, flow = row.flow || {}, live = flowInFlight(flow), over = !isLive(row);
  var artifacts = row.output_withheld ? null : page.artifacts, last = (flow.steps || []).length;
  var html = (flow.steps || []).map(function (step, index) {
    var attempts = step.attempts || [], newest = attempts[attempts.length - 1] || {};
    var spent = attempts.reduce(function (n, a) { return n === null || typeof a.duration_ms !== "number" ? null : n + a.duration_ms; }, 0);
    var rows = attempts.map(function (a, i) { return runAttemptHtml(page, step, a, i === attempts.length - 1, artifacts); });
    if (live && live.step === step.id && !attempts.some(function (a) { return a.attempt === live.attempt; })) {
      rows.push(runEventHtml({ key: "now", state: "running", at: esc(runClock(live.started_at, row.created_at)), what: "Working" + (live.attempt > 1 ? " on attempt " + esc(live.attempt) : ""),
        note: live.session_id ? '<a href="#/sessions/' + encodeURIComponent(live.session_id) + '">Open its session</a>' : "", end: "now" }));
    }
    if (page.failuresOnly && !attempts.some(function (a) { return a.status !== "done"; })) return "";
    var who = newest.runtime ? esc((newest.role ? newest.role + " on " : "") + harnessName(newest.runtime)) : "";
    return runSectionHtml("step-" + step.id, step.id, [who, newest.model ? esc(newest.model) : "", attempts.length ? esc((spent === null ? "time unknown" : durationText(spent)) + ", " + plural(attempts.length, "attempt")) : ""], rows,
      over ? "Not reached." : "Waits for " + (index ? "step " + flow.steps[index - 1].id : "its turn") + ".");
  }).join("");
  if (html) return html;
  return '<p class="run-none">' + (last ? "No attempt failed." : "This flow recorded no steps.") + "</p>";
}

function runAttemptHtml(page, step, a, newest, artifacts) {
  var row = page.row, ok = a.status === "done", told = (row.flow || {}).stop || {}, stop = a.stop || (newest && told.step === step.id ? told : {}), interrupted = stop.code === "flow.interrupted", paused = !ok && (interrupted || (newest && !!row.pause));
  var known = FLOW_STOPS[stop.code], outputs = (a.outputs || []).map(function (ref) { return { ref: ref, text: artifactContent(artifacts, step.id, a.attempt, ref.type) }; });
  var many = (a.members || []).length, name = "Attempt " + a.attempt, key = "step-" + step.id + "-" + a.attempt;
  var what = ok ? (outputs.length ? "Wrote " + outputs.map(function (o) { return "<b>" + esc(o.ref.type) + "</b>"; }).join(", ") : "Finished") +
      (a.delta === true ? " and changed files" : a.delta === false ? ", no file changed" : "")
    : "<b>" + name + (interrupted ? " was interrupted" : paused ? " paused" : " failed") + "</b>" + (stop.code || stop.message ? ": " + esc(known ? known.text : stop.message || stop.code) : ": no reason was recorded");
  var note = [ok && a.attempt > 1 ? name : !ok && !newest ? "Tried again" : "", !ok && known && stop.message ? "Recorded: " + esc(fmt.truncate(humanStamps(stop.message), 240)) : "", many ? plural(many, "agent") + " took part" : "",
    a.session_id ? '<a href="#/sessions/' + encodeURIComponent(a.session_id) + '">Open its session</a>' : ""].filter(Boolean).join(" · ");
  var texts = outputs.filter(function (o) { return o.text !== null; });
  return runEventHtml({ key: key, at: esc(runClock(a.started_at, row.created_at)), state: ok ? "" : paused ? "paused" : "failed", what: what, note: note,
    end: typeof a.duration_ms === "number" ? esc(durationText(a.duration_ms)) : "", foldName: "Show what it wrote",
    fold: texts.length ? (page.open[key] ? texts.map(function (o) { return '<p class="run-from">' + esc(o.ref.type) + ', the agent\'s own text</p>' + agentTextHtml(o.text, { cls: "boxed", label: o.ref.type }); }).join("") : true) : "" });
}

/* --- files -------------------------------------------------------------------------------------- */

/* path -> the edits the log holds for it, in order. */
function runEdits(payload) {
  var out = {};
  if (!payload || payload._edits) return payload ? payload._edits : out;
  ((payload.trajectory || {}).turns || []).forEach(function (turn) {
    turnSteps(turn).forEach(function (step) {
      var path = (step.arguments || {}).path;
      if (toolFamily(step.name) !== "write" || typeof path !== "string" || step.is_error || step.status !== "ok") return;
      (out["$" + path] = out["$" + path] || { path: path, steps: [] }).steps.push({ step: step, turn: turn });
    });
  });
  return payload._edits = out;
}

/* Every file known to have changed: the log's edits, the working state's list, the workspace. */
/* What an orchestrate step's agents changed and Garuda applied to the workspace: the flow's own
 * record lists no files for it. */
function runTaskFiles(row) {
  var out = { names: [], total: 0 };
  orchList(row.flow && row.flow.orchestrate).forEach(function (entry) {
    var done = orchList(entry.attempts).filter(function (a) { return a.applied && a.applied.status === "applied"; })[0];
    if (!done) return;
    out.total += typeof done.applied.paths === "number" ? done.applied.paths : 0;
    orchList(done.rounds).forEach(function (round) { orchList(round.tasks).forEach(function (task) {
      if (task.status === "done") out.names = out.names.concat(orchList(task.changed));
    }); });
  });
  return out;
}

function runChanged(page) {
  var files = Object.assign({}, runEdits(page.payload));
  function add(path, kind) {
    var key = "$" + path;
    files[key] = Object.assign({ path: path, steps: [] }, files[key], kind ? { kind: kind } : {});
  }
  ((page.row.files_changed || {}).files || []).forEach(function (path) { add(path); });
  runTaskFiles(page.row).names.forEach(function (path) { add(path); });
  ((page.diff || {}).files || []).forEach(function (f) { if (!f.preexisting) add(f.path, f.kind); });
  return Object.keys(files).sort().map(function (key) { return files[key]; });
}

function runFileCount(page) {
  // What was applied in the end: a file one task wrote and a later one removed is only listed.
  var told = runTaskFiles(page.row).total, own = (page.row.files_changed || {}).total || 0;
  return told ? Math.max(told, own) : Math.max(runChanged(page).length, own);
}

/* The workspace's own difference from where the run began; read once, when Files is opened. */
function readRunDiff(page) {
  if (page.diffRead) return;
  page.diffRead = true;
  api("/api/runs/" + encodeURIComponent(page.row.session_id) + "/diff").then(function (diff) {
    if (STATE.sessionPage !== page) return;
    page.diff = diff;
    paintSessionPage(page);
  }, function (err) {
    if (isSuperseded(err) || STATE.sessionPage !== page) return;
    page.diff = { error: err };
    paintSessionPage(page);
  });
}

function runFilesHtml(page) {
  var files = runChanged(page), row = page.row, diff = page.diff, told = runTaskFiles(row), total = Math.max((row.files_changed || {}).total || 0, told.total);
  var list = files.map(function (f) {
    var sum = f.steps.reduce(function (n, i) { var e = runEdited(i.step) || { plus: 0, minus: 0 }; return { plus: n.plus + e.plus, minus: n.minus + e.minus }; }, { plus: 0, minus: 0 });
    var name = "<code>" + esc(f.path) + "</code>" + (f.kind ? ' <span class="meta">' + esc(f.kind) + "</span>" : "") + '<span class="run-end">' + esc(editedText(sum)) + "</span>";
    return '<li data-key="' + esc(f.path) + '">' + (f.steps.length ? "<details><summary>" + name + "</summary>" + f.steps.map(function (i) {
      return '<p class="run-from">In ' + turnLinkHtml(page.payload.trajectory, i.turn, "", "turn " + esc(turnNumber(i.turn))) + "</p>" + diffHtml(i.step.name, i.step.arguments || {});
    }).join("") + "</details>" : '<div class="run-file">' + name + "</div>") + "</li>";
  }).join("");
  var notes = [];
  if (total > files.length) notes.push("The run recorded " + total + " files; " + files.length + " are listed.");
  if (files.some(function (f) { return f.steps.length; })) notes.push("The changes shown are the edits the agent asked for, as its log holds them. A command it ran may have changed more.");
  if (told.names.length) notes.push("These are the files the flow's agents changed, as their tasks recorded them." +
    (told.total && files.length > told.total ? " " + told.total + " of them differ in the end; a later task removed or restored the rest." : ""));
  if (diff && diff.error) notes.push("The workspace could not be compared: " + apiErrorText(diff.error));
  else if (diff && !diff.baseline_recorded) notes.push("The workspace was not recorded when this run began, so it cannot be compared with now.");
  else if (diff && (diff.files || []).some(function (f) { return f.kind && !f.preexisting; })) notes.push("Files marked with a kind differ in the workspace now from when the run began; something else may have changed them since.");
  var steps = row.kind === "flow" ? ((row.flow || {}).steps || []).reduce(function (all, s) {
    return all.concat((s.attempts || []).filter(function (a) { return a.delta && a.session_id; }).map(function (a) {
      return '<li><a href="#/sessions/' + encodeURIComponent(a.session_id) + '?tab=files">Step ' + esc(s.id) + ", attempt " + esc(a.attempt) + "</a></li>";
    }));
  }, []) : [];
  return '<div id="session-files">' + (list ? '<ul class="run-files">' + list + "</ul>" : '<p class="run-none">' + (diff || !page.payload ? "No changed file was recorded" + (steps.length ? " for the flow as a whole." : ".") : "Looking for changed files…") + "</p>") +
    (steps.length ? '<h2 class="run-sub">Steps that changed files</h2><ul>' + steps.join("") + "</ul>" : "") +
    notes.map(function (n) { return '<p class="meta">' + esc(n) + "</p>"; }).join("") + "</div>";
}

/* --- details ------------------------------------------------------------------------------------ */

/* The task as it was given, who ran it, where and when. */
function sessionOverviewHtml(row) {
  // A starter compiles a brief around what the user typed: their words lead, and the exact
  // text the agents get stays one click away.
  var sent = row.task ? String(row.task) : "", task = row.typed_task ? String(row.typed_task) : sent;
  var times = "Started " + relativeTimeHtml(row.created_at) + " (" + esc(absoluteTime(row.created_at)) + ")";
  if (row.ended_at) times += ", ended " + relativeTimeHtml(row.ended_at) + " (" + esc(absoluteTime(row.ended_at)) + "), took " + esc(fmt.duration(row.duration_ms));
  else if (!isLive(row)) times += ", end not recorded, duration unknown";
  return '<section class="card session-overview" id="session-overview"><h2>The task</h2>' +
    (task ? '<div id="session-task"><pre class="task-full">' + esc(task) + "</pre>" +
      (sent && sent !== task ? "<details><summary>Show the exact text the agents get</summary><pre class=\"task-full\">" + esc(sent) + "</pre></details>" : "") + "</div>"
      : '<p class="meta" id="session-task">Task not recorded.</p>') +
    '<p id="session-identity">' + (row.kind === "flow" ? "Flow " + esc((row.flow || {}).name || "name not recorded") : esc(identityText(row)) + (row.agent ? ", agent " + esc(row.agent) : "")) + "</p>" +
    '<p class="meta" id="session-where">' + esc(row.workspace || "workspace not recorded") + (row.branch ? " @ " + esc(row.branch) : "") +
    (row.isolation && row.isolation !== "shared" ? " (" + esc(row.isolation) + ")" : "") + (row.queue ? ", queue: " + esc(queueText(row.queue)) : "") + "</p>" +
    '<p class="meta" id="session-times">' + times + "</p>" +
    '<p class="meta">Session <code>' + esc(row.session_id) + '</code> <button type="button" class="btn btn-small" data-copy-text="' + esc(row.session_id) + '">Copy id</button></p></section>';
}

function sessionUsageHtml(row, streamable) {
  var usage = meteredText(row);
  return '<section class="card" id="session-usage"><h2>Usage</h2><div class="chips">' +
    chip("usage", usage.usage) + chip("cost", usage.cost) + "</div>" + reportedUsageHtml(row) +
    (row.spend ? '<div id="session-spend"><h3>Spend gate</h3><p class="stat-sub">' + esc(spendSummaryText(row.spend)) + '</p><div class="chips">' + spendHtml(row.spend) + "</div></div>" : "") +
    quietSessionHtml(row, streamable) + "</section>";
}

function sessionEvidenceHtml(row) {
  var state = row.state || {}, over = !isLive(row);
  return '<div class="card evidence-block"><h2>State</h2><div class="chips" id="session-state-facts">' +
    chip("process", state.process) + chip("work", state.work) + (over || state.outcome ? chip("outcome", state.outcome || "not recorded", outcomeClass(state.outcome)) : "") +
    (over || RUN_CHECKED[(row.verification || {}).status] ? verificationChip(row.verification) : "") + selfCheckChip(row.self_check) + chip("queue", row.queue ? queueText(row.queue) : "none") + "</div></div>" +
    [failureEvidenceHtml(row.failure_evidence), ownershipHtml(row.ownership), artifactProjectionHtml(row.artifacts)].filter(Boolean).map(function (html) {
      return '<div class="card">' + html + "</div>";
    }).join("");
}
