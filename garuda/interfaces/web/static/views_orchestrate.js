/* An orchestrate step's task table on the session page (#1243).
 *
 * Draws `row.flow.orchestrate` (garuda/interfaces/web/orchestrate.py) as it is: per attempt,
 * what runs now, the lead's plan and summary, and every task by round. The page has no other
 * source and works for a flow started in a terminal. Task texts, notes, plan, summary and file
 * names are written by agents: always escaped text, never markup or links. The page is patched
 * in place (`morphInto`), so an opened note, its scroll position, the focus and a selection
 * survive every live update. */

"use strict";

/* A task's status: its pill (class and state, as the design system draws them) and words. */
var ORCH_STATUS = {
  done: { cls: "success", word: "done" },
  failed: { cls: "failed", word: "failed" },
  running: { cls: "running", word: "running" },
  waiting: { cls: "", state: "queued", word: "waiting" },
  quota: { cls: "paused", word: "usage limit" },
  unfinished: { cls: "unknown", word: "unfinished" }
};
var ORCH_FILES_SHOWN = 3;
var ORCH_ASSIGNMENT_PREVIEW = 160;

function orchPill(status) {
  var known = Object.prototype.hasOwnProperty.call(ORCH_STATUS, status) ? ORCH_STATUS[status] : null;
  return '<span class="pill ' + (known ? known.cls : "unknown") + '"' +
    (known && known.state ? ' data-state="' + known.state + '"' : "") + ">" + esc(known ? known.word : status || "unknown") + "</span>";
}

function orchCount(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }

function orchList(value) { return Array.isArray(value) ? value : []; }

/* One bounded text an agent wrote, as a scrollable block the keyboard reaches. */
function orchTextHtml(text, label, key) {
  if (!text) return "";
  if (text.unavailable) return '<p class="stat-sub">' + esc(label) + ": the recorded text is missing or does not match its digest.</p>";
  if (text.omitted) return '<p class="stat-sub">' + esc(label) + ": not shown, this page already holds as much text as it may. It is stored in the flow's session.</p>";
  return '<pre class="orch-text" data-key="' + esc(key) + '" tabindex="0" role="region" aria-label="' + esc(label) + '">' + esc(text.text) + "</pre>" +
    (text.cut ? '<p class="stat-sub">Cut here: ' + esc(text.chars) + " characters in all.</p>" : "");
}

function orchNamesHtml(names, total) {
  names = orchList(names);
  var more = (typeof total === "number" ? total : names.length) - names.length;
  return names.map(function (name) { return "<code>" + esc(name) + "</code>"; }).join(", ") + (more > 0 ? " and " + esc(more) + " more" : "");
}

function orchFilesHtml(task) {
  var names = orchList(task.changed), total = task.changed_total || 0;
  if (!total) return task.status === "done" ? '<span class="stat-sub">none</span>' : '<span class="stat-sub">—</span>';
  return '<span class="orch-files">' + esc(total) + ": " + orchNamesHtml(names.slice(0, ORCH_FILES_SHOWN), total) + "</span>";
}

function orchTaskHtml(task, where) {
  var assignment = task.task && task.task.text ? task.task.text : "";
  var line = assignment.replace(/\s+/g, " ").trim();
  var changed = orchList(task.changed);
  var key = where + "/" + task.id;
  var details = '<details class="orch-notes" data-key="notes"><summary>' + (task.notes ? "Notes" : "Assignment") +
    '<span class="visually-hidden"> of ' + esc(task.id) + "</span></summary>" +
    (task.notes ? orchTextHtml(task.notes, "Notes of " + task.id, "notes-text") + '<h4 data-key="asked">Assignment</h4>' : "") +
    (orchTextHtml(task.task, "Assignment of " + task.id, "task-text") || '<p class="stat-sub">The assignment is not recorded.</p>') +
    '<dl class="orch-facts" data-key="facts"><dt>May change</dt><dd>' +
    (orchList(task.paths).length ? orchNamesHtml(task.paths, task.paths_total) : "nothing (read only)") + "</dd>" +
    (orchList(task.inputs).length ? "<dt>Given notes of</dt><dd>" + orchNamesHtml(task.inputs) + "</dd>" : "") +
    (changed.length > ORCH_FILES_SHOWN ? "<dt>Changed</dt><dd>" + orchNamesHtml(changed, task.changed_total) + "</dd>" : "") + "</dl></details>";
  return '<tr class="orch-task" data-key="' + esc(key) + '" data-task="' + esc(task.id) + '" data-status="' + esc(task.status) + '">' +
    '<th scope="row"><code>' + esc(task.id) + "</code></th>" +
    '<td data-th="Agent">' + esc(task.agent || "unknown") + (task.role && task.role !== task.agent ? ' <span class="stat-sub">role ' + esc(task.role) + "</span>" : "") + "</td>" +
    '<td data-th="Runs on">' + esc(task.runtime ? runtimeModelText(task.runtime, task.model) : "not recorded") + "</td>" +
    '<td data-th="Status">' + orchPill(task.status) + delegateReusedHtml(task.reused_from) + "</td>" +
    '<td data-th="Files changed">' + orchFilesHtml(task) + "</td></tr>" +
    '<tr class="orch-more" data-key="' + esc(key) + '+"><td colspan="5">' +
    (line ? '<p class="orch-line" data-key="line">' + esc(fmt.truncate(line, ORCH_ASSIGNMENT_PREVIEW)) + "</p>" : "") +
    (task.reason ? '<p class="orch-reason" data-key="reason" data-status="' + esc(task.status) + '">' + esc(task.reason) +
      (task.error ? ': <span class="orch-error">' + esc(task.error) + "</span>" : "") + "</p>" : "") +
    details + (task.session_id ? '<span class="orch-session" data-key="session"><a href="#/sessions/' + encodeURIComponent(task.session_id) + '">Agent\'s session</a></span>' : "") + "</td></tr>";
}

/* "2 done, 1 failed": the statuses of some tasks, in the table's order of interest. */
function orchTally(tasks) {
  return ["done", "failed", "quota", "running", "waiting", "unfinished"].map(function (status) {
    var n = tasks.filter(function (task) { return task.status === status; }).length;
    return n ? n + " " + ORCH_STATUS[status].word : null;
  }).filter(Boolean).join(", ");
}

/* Links to a lead turn's sessions, where its decision can be read; "" when none is recorded. */
function orchLeadLinksHtml(attempt, turn, words) {
  var lead = orchList(attempt.leads).filter(function (entry) { return entry.turn === turn; })[0];
  return orchList(lead && lead.sessions).map(function (id, i, all) {
    return ' <a class="orch-lead" data-turn="' + esc(turn) + '" href="#/sessions/' + encodeURIComponent(id) + '">' + esc(words) +
      (all.length > 1 ? esc(i === 0 ? " (first try)" : " (second try)") : "") + "</a>";
  }).join(" ·");
}

function orchRoundHtml(round, where, attempt) {
  var tasks = orchList(round.tasks), combined = round.combined;
  var key = where + "/" + round.round;
  return '<tbody class="orch-round" data-key="' + esc(key) + '" data-round="' + esc(round.round) + '">' +
    '<tr class="orch-round-head" data-key="head"><th scope="rowgroup" colspan="5">Round ' + esc(round.round) +
    ' <span class="stat-sub">' + esc(orchCount(tasks.length, "task")) + (tasks.length ? ": " + esc(orchTally(tasks)) : "") +
    (combined && combined.status === "applied" && typeof combined.paths === "number" ? " · " + esc(orchCount(combined.paths, "file")) + " combined" : "") +
    (combined && combined.status === "refused" ? " · not combined (" + esc(combined.code || "refused") + ")" : "") +
    (round.retried ? " · the lead needed a second try" : "") +
    (typeof round.reused_from === "number" ? " · the lead's decision reused from attempt " + esc(round.reused_from) : "") + "</span>" +
    orchLeadLinksHtml(attempt, round.round, "Lead's session") + "</th></tr>" +
    tasks.map(function (task) { return orchTaskHtml(task, key); }).join("") + "</tbody>";
}

/* What a running attempt does now, in one sentence; also read out when it changes. */
function orchNowText(attempt) {
  var now = attempt.now;
  if (!now) return "";
  var last = orchList(attempt.rounds).slice(-1)[0];
  if (now.phase === "lead") {
    return "Lead turn " + now.turn + (now.retry ? " (second try)" : "") + ": " + (attempt.lead || "the lead") +
      (now.turn === 1 ? " is splitting the task." : " is reading round " + (now.turn - 1) + "'s results.");
  }
  if (now.phase === "round" && last) {
    var tasks = orchList(last.tasks);
    var open = tasks.filter(function (t) { return t.status === "running" || t.status === "waiting"; }).length;
    return "Round " + last.round + ": " + (open ? (tasks.length - open) + " of " + orchCount(tasks.length, "task") + " settled."
      : "every task settled; Garuda is combining their work.");
  }
  return "Garuda is finishing the step.";
}

function orchEmptyText(attempt) {
  if (attempt.state === "running") return "No tasks yet.";
  return attempt.summary && attempt.summary_by === "lead" ? "The lead finished without giving out any task." : "No task was given out.";
}

function orchAppliedText(attempt) {
  var applied = attempt.applied;
  if (!applied) return "";
  if (applied.status === "applied") {
    return typeof applied.paths === "number" ? orchCount(applied.paths, "file") + " applied to the workspace" : "applied to the workspace";
  }
  if (applied.status === "applying") {
    return attempt.state === "running" ? "applying the work to the workspace" : "interrupted while applying; inspect the workspace (git status)";
  }
  return "nothing applied to the workspace";
}

/* A stop's message without its code, which the title already gives. */
function orchStopText(stop) {
  var message = String(stop.message || ""), prefix = stop.code + ": ";
  return message.indexOf(prefix) === 0 ? message.slice(prefix.length) : message;
}

/* The lead's summary, or Garuda's with the warning that says why the lead wrote none. */
function orchSummaryHtml(attempt) {
  // The turn that ended the step: it gave out no round, so no round heading links to it.
  var last = orchList(attempt.leads).slice(-1)[0];
  var ended = last && !orchList(attempt.rounds).some(function (round) { return round.round === last.turn; }) ? last : null;
  var garuda = attempt.summary_by === "garuda", warning = attempt.warning;
  return (warning ? '<div class="notice warn" data-key="warning" data-code="' + esc(warning.code) + '"><div class="notice-title">' +
      (garuda ? "Garuda wrote this summary, not the lead" : "Warning") + '</div><div class="notice-body">' + esc(warning.message || warning.code) + "</div></div>" : "") +
    (attempt.summary ? '<section class="orch-block" data-key="summary" data-by="' + esc(attempt.summary_by) + '"><h3>' + (garuda ? "Garuda's summary" : "Lead's summary") +
      (ended ? '<span class="stat-sub">' + orchLeadLinksHtml(attempt, ended.turn, "Lead's last session") + "</span>" : "") + "</h3>" +
      (garuda ? "" : '<p class="stat-sub">the lead\'s own words, not a Garuda fact</p>') +
      orchTextHtml(attempt.summary, garuda ? "Garuda's summary" : "The lead's summary", "summary-text") + "</section>" : "");
}

function orchPlanHtml(attempt) {
  if (!attempt.plan) return "";
  // Open while it is the best answer there is; a user's own choice is never changed later.
  return '<details class="orch-block orch-plan" data-key="plan"' + (attempt.summary ? "" : " open") + "><summary>Lead's plan" +
    (typeof attempt.plan_turn === "number" ? ' <span class="stat-sub">from lead turn ' + esc(attempt.plan_turn) + "</span>" : "") + "</summary>" +
    orchTextHtml(attempt.plan, "The lead's plan", "plan-text") + "</details>" +
    orchList(attempt.earlier_plans).map(function (entry) {
      return '<details class="orch-block orch-plan-earlier" data-key="plan-' + esc(entry.turn) + '"><summary>Earlier plan <span class="stat-sub">from lead turn ' +
        esc(entry.turn) + "</span></summary>" + orchTextHtml(entry.plan, "The lead's plan from turn " + entry.turn, "plan-text-" + entry.turn) + "</details>";
    }).join("");
}

/* What the finished attempt's silence limit was: it names a reason a task can fail for. */
function orchSilenceText(attempt) {
  var words = attempt.silence ? sessionQuietWords({ session_silence: attempt.silence }) : "";
  return words ? " · " + words : "";
}

/* `told`: the page's Result already explains this stop and how to resume, so the card names
 * it and points there instead of saying it again. */
function orchAttemptHtml(attempt, step, newest, told) {
  var where = step + "/" + attempt.attempt;
  var rounds = orchList(attempt.rounds);
  var tasks = rounds.reduce(function (all, round) { return all.concat(orchList(round.tasks)); }, []);
  var state = attempt.paused ? { cls: newest ? "paused" : "unknown", word: "paused" } : attempt.state === "running" ? { cls: "running", word: "running" }
    : attempt.state === "done" ? { cls: "success", word: "done" }
    : { cls: newest && attempt.state !== "interrupted" ? "failed" : "unknown", word: attempt.state || "unknown" };
  var facts = [tasks.length ? orchCount(tasks.length, "task") + ": " + orchTally(tasks) : null,
    typeof attempt.sessions === "number" ? orchCount(attempt.sessions, "session") : null, orchAppliedText(attempt)].filter(Boolean).join(" · ");
  var agents = orchList(attempt.agents);
  var reused = attempt.reused, stop = attempt.stop;
  var head = '<details class="orch-attempt" data-key="' + esc(where) + '" data-attempt="' + esc(attempt.attempt) + '" data-state="' + esc(attempt.state) + '"' +
    (newest ? " open" : "") + "><summary>Attempt " + esc(attempt.attempt) + ' <span class="pill ' + state.cls + '">' + esc(state.word) + "</span>" +
    (facts ? ' <span class="stat-sub">' + esc(facts) + "</span>" : "") + "</summary>";
  if (attempt.unreadable) return head + '<p class="stat-sub">Its records could not be read.</p></details>';
  return head +
    (attempt.now ? '<p class="orch-now" data-key="now" role="status">' + esc(orchNowText(attempt)) + "</p>" : "") +
    (reused && reused.from !== null ? '<p class="stat-sub" data-key="reused">Resumed: ' + esc(orchCount(reused.turns || 0, "lead turn")) + " and " +
      esc(orchCount(reused.tasks || 0, "task")) + " reused from attempt " + esc(reused.from) + "</p>" : "") +
    (stop ? '<div class="notice' + (!newest ? "" : attempt.paused ? " paused" : " err") + '" data-key="stop" data-code="' + esc(stop.code) +
      '"><div class="notice-title">' + (attempt.paused ? "Paused" : "Stopped") + ": <code>" + esc(stop.code) + '</code></div><div class="notice-body">' +
      (told ? 'Why, and how to go on: see <a href="#session-cause" data-scroll-to="session-cause">What to do</a>.'
        : codeText(humanStamps(orchStopText(stop)))) + "</div></div>" : "") +
    orchSummaryHtml(attempt) + orchPlanHtml(attempt) +
    (rounds.length
      ? '<div class="table-wrap" data-key="table"><table class="table table-stack orch-table"><caption class="visually-hidden">Tasks of ' + esc(step) + ", attempt " +
        esc(attempt.attempt) + ', by round</caption><thead><tr><th scope="col">Task</th><th scope="col">Agent</th><th scope="col">Runs on</th>' +
        '<th scope="col">Status</th><th scope="col">Files changed</th></tr></thead>' +
        rounds.map(function (round) { return orchRoundHtml(round, where, attempt); }).join("") + "</table></div>"
      : '<p class="stat-sub orch-empty" data-key="empty">' + esc(orchEmptyText(attempt)) + "</p>") +
    '<p class="stat-sub" data-key="who">Lead <strong>' + esc(attempt.lead || "unknown") + "</strong>" +
      (attempt.lead_runtime ? " (" + esc(runtimeModelText(attempt.lead_runtime, attempt.lead_model)) + ")" : "") + (agents.length ? " · agents " + agents.map(function (agent) {
      return "<strong>" + esc(agent.name) + "</strong> (" + esc(agent.runtime ? runtimeModelText(agent.runtime, agent.model) : agent.role || "unknown") + (agent.web ? ", web" : "") + ")";
    }).join(", ") : "") + (typeof attempt.max_rounds === "number" ? " · at most " + esc(orchCount(attempt.max_rounds, "round")) : "") +
    (typeof attempt.max_parallel === "number" ? " of " + esc(orchCount(attempt.max_parallel, "task")) : "") +
    esc(orchSilenceText(attempt)) + "</p></details>";
}

/* Every orchestrate step of a flow, or "" for a flow without one. */
function orchestrateHtml(flow, told) {
  return orchList(flow && flow.orchestrate).map(function (entry) {
    var attempts = orchList(entry.attempts);
    var hidden = (entry.attempts_total || 0) - attempts.length;
    return '<section class="card orch" data-key="' + esc(entry.step) + '" data-step="' + esc(entry.step) + '"><h2>Orchestrated tasks <span class="stat-sub">step ' +
      esc(entry.step) + "</span></h2>" +
      attempts.map(function (attempt, i) { return orchAttemptHtml(attempt, entry.step, i === 0,
        i === 0 && !!told && !!attempt.stop && !!flow.stop && flow.stop.code === attempt.stop.code); }).join("") +
      (hidden > 0 ? '<p class="stat-sub" data-key="older">' + esc(orchCount(hidden, "older attempt")) + " not listed.</p>" : "") + "</section>";
  }).join("");
}

/* Where a completed flow's answer is, for the Result card: the last orchestrate step's summary.
 * "" when there is none to read below. A later step that wrote something of its own (more than
 * a review or a check) means the summary is that step's answer, not the flow's. */
function orchAnswerText(flow) {
  var entry = flow && flow.state === "completed" ? orchList(flow.orchestrate).slice(-1)[0] : null;
  var newest = entry && orchList(entry.attempts)[0];
  if (!newest || !newest.summary || !newest.summary.text) return "";
  var whose = newest.summary_by === "garuda" ? "Garuda's summary" : "the lead's summary";
  var ids = orchList(flow.steps).map(function (step) { return step.id; });
  var later = orchList(flow.steps).slice(ids.indexOf(entry.step) + 1).some(function (step) {
    return orchList(step.attempts).some(function (attempt) {
      return attempt.kind !== "check" && orchList(attempt.outputs).some(function (ref) { return ref.type !== "review"; });
    });
  });
  return (later ? "The answer of step " + entry.step : "The final answer") + " is " + whose + " below.";
}

/* The running attempt of the step in flight, when it is an orchestrate step. */
function orchRunning(flow, live) {
  var entry = orchList(flow && flow.orchestrate).filter(function (e) { return e.step === live.step; })[0];
  return entry ? orchList(entry.attempts).filter(function (a) { return a.attempt === live.attempt && a.state === "running"; })[0] || null : null;
}

/* The "Step in flight" block of an orchestrate step (flowLiveHtml): its sessions are the
 * lead's and the agents', so the one-session facts (turns, context, idle time) do not apply;
 * the silence limit each of them has does (#1254). */
function orchestrateLiveHtml(row, live) {
  var attempt = orchRunning(row.flow, live);
  if (!attempt) return "";
  var here = typeof STATE !== "undefined" && STATE.sessionPage && STATE.sessionPage.id === row.session_id;
  var started = live.started_at && !isNaN(new Date(live.started_at).getTime())
    ? liveMinutes(Math.max(0, (Date.now() - new Date(live.started_at).getTime()) / 1000)) : null;
  return '<div class="live-step" id="flow-live" data-state="running" data-step="' + esc(live.step) + '">' +
    '<p class="live-step-head"><span class="pill running" data-state="running">running</span> <strong>' + esc(live.step) + "</strong> · attempt " +
    esc(live.attempt) + " · " + (started ? "running for " + esc(started) : "start not recorded") +
    (here ? "" : ' · <a href="#/sessions/' + encodeURIComponent(row.session_id) + '">task table</a>') + "</p>" +
    '<dl class="live-facts">' + liveFact("now", "Now", esc(orchNowText(attempt))) + liveFact("started", "Started", liveWhenHtml(live.started_at)) +
    liveFact("activity", "Last record", liveWhenHtml(attempt.updated_at)) +
    (sessionQuietWords(live) ? liveQuietFact(live) : "") + "</dl></div>";
}

/* A finished attempt in the flow's pipeline, in one line (its table is in its own card). */
function orchestrateAttemptHtml(attempt) {
  var own = attempt.orchestrate || {};
  var tasks = orchList(own.rounds).reduce(function (all, round) { return all.concat(orchList(round && round.tasks)); }, []);
  return '<div class="stat-sub orch-attempt-line">orchestrate step · lead <strong>' + esc(own.lead || attempt.role || "unknown") + "</strong> · " +
    esc(orchCount(orchList(own.rounds).length, "round")) + ", " + esc(orchCount(tasks.length, "task")) + (tasks.length ? " (" + esc(orchTally(tasks)) + ")" : "") +
    (own.warning ? " · Garuda wrote the summary" : "") + "</div>";
}

/* --- in-place updates --------------------------------------------------------------------- */

function morphKey(node) { return node.nodeType === 1 ? node.getAttribute("data-key") : null; }

function morphSame(a, b) { return a.nodeType === b.nodeType && a.nodeName === b.nodeName && morphKey(a) === morphKey(b); }

/* Make `target`'s children read as `source`'s, keeping every node that is still there: what
 * is open, scrolled, focused or selected stays so. Siblings are matched by `data-key`, those
 * without one by position. Whether a <details> is open is the user's: set once, when added. */
function morphChildren(target, source) {
  var next = Array.prototype.slice.call(source.childNodes);
  var wanted = {};
  next.forEach(function (node) { var key = morphKey(node); if (key !== null) wanted["k" + key] = true; });
  var old = target.firstChild;
  function drop() { var gone = old; old = old.nextSibling; target.removeChild(gone); }
  next.forEach(function (node) {
    var key = morphKey(node);
    while (old && !morphSame(old, node) && (morphKey(old) === null ? key !== null : !wanted["k" + morphKey(old)])) drop();
    var match = old && morphSame(old, node) ? old : null;
    if (!match && key !== null) {
      for (var later = old; later && !match; later = later.nextSibling) if (morphSame(later, node)) match = later;
      if (match) target.insertBefore(match, old);
    } else if (match) old = old.nextSibling;
    if (!match) { target.insertBefore(node, old); return; }
    if (node.nodeType !== 1) { if (match.data !== node.data) match.data = node.data; return; }
    Array.prototype.slice.call(match.attributes).forEach(function (attr) {
      if (!node.hasAttribute(attr.name) && attr.name !== "open") match.removeAttribute(attr.name);
    });
    Array.prototype.slice.call(node.attributes).forEach(function (attr) {
      if (attr.name !== "open" && match.getAttribute(attr.name) !== attr.value) match.setAttribute(attr.name, attr.value);
    });
    morphChildren(match, node);
  });
  while (old) drop();
}

function morphInto(host, html) {
  if (!host || host.__html === html) return;
  var template = document.createElement("template");
  template.innerHTML = html;
  morphChildren(host, template.content);
  host.__html = html;
}

/* The card's host joins the session page only for a flow with an orchestrate step. */
function paintOrchestrate(row) {
  var html = orchestrateHtml(row && row.flow, !!row && (!!row.pause || flowStopTold(row)));
  var host = el("session-orchestrate-host");
  if (!host) {
    var before = el("session-flow-host");
    if (!html || !before) return;
    host = document.createElement("div");
    host.id = "session-orchestrate-host";
    before.parentNode.insertBefore(host, before);
  }
  morphInto(host, html);
}
