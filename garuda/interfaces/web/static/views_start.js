/* Start: say what should get done, pick who does it, see what is missing, start it.
 *
 * One page over what already exists: the flows of /api/flows, one agent (the `run-with-role`
 * starter), a question (`ask-role`) and Chat. It writes no settings and starts nothing until
 * the Start button is pressed; then it asks the server for a fresh preview and starts exactly
 * that one, through the same two requests as the flow's own page. Where this dashboard cannot
 * start work (macOS, read-only) the same button copies the command instead.
 *
 * Every "not ready" line has its next step beside it: a login opens the shared dialog, a
 * missing tool leads to Connections, missing roles give the command that writes them. */

"use strict";

var START = null;  // the page's state; null until it is opened
var START_TASK_KEY = "garuda_start_task";
var START_CHAT_KEY = "garuda_chat_first";  // read once by the next chat (views_chat.js)
var START_WAITING_HTML = '<p class="start-waiting" id="start-waiting" role="status" hidden></p>';
var START_READONLY_GUIDE = "https://darshan2104.github.io/Garuda-openagent/workflows/roles/#read-only-roles-run-in-docker";
// What the two starters send, and the role each prefers.
var START_STARTERS = {
  one: { id: "run-with-role", field: "goal", role: "coder", title: "One agent", text: "One agent does the task. Nobody reviews it." },
  ask: { id: "ask-role", field: "question", role: "reviewer", title: "Ask a question", text: "One agent reads and answers. Changes nothing." }
};

function startView() {
  render('<header class="lead"><h1 class="lead-line">What should get done?</h1></header><div role="status"><span class="visually-hidden loading">Loading</span></div>' +
    '<svg class="bone" height="280" aria-hidden="true"><rect width="69%" height="96" rx="16"/><rect y="150" width="22%" height="130" rx="18"/>' +
    '<rect x="23.5%" y="150" width="22%" height="130" rx="18"/><rect x="47%" y="150" width="22%" height="130" rx="18"/><rect x="72%" width="28%" height="240" rx="18"/></svg>');
  var params = routeParams();
  START = { workspace: flowWorkspaceIndex(), pick: params.flow ? "flow:" + params.flow : params.with || null, roles: {}, checks: {}, sent: null };
  return startLoad();
}

function startLoad() {
  var state = START, here = viewGuard();  // a preview is a POST: it answers after the page is left
  return Promise.all([
    api("/api/flows?workspace=" + encodeURIComponent(state.workspace)),
    // Without it the flows still show; every login then reads "not checked".
    api("/api/connections").catch(function (err) { if (isSuperseded(err) || err.status === 401) throw err; return null; })
  ]).then(function (both) {
    if (START !== state || !here()) return;
    state.flows = both[0];
    state.connections = both[1] || { connections: [], keys: [], roles: null, can_write: false };
    var names = startRoleNames(state);
    return Promise.all(names.length ? Object.keys(START_STARTERS).map(function (kind) {
      if (names.indexOf(state.roles[kind]) === -1) {
        state.roles[kind] = names.indexOf(START_STARTERS[kind].role) !== -1 ? START_STARTERS[kind].role : names[0];
      }
      return startCheck(state, kind);
    }) : []);
  }).then(function () {
    if (START === state && here()) startRender();
  }, function (err) {
    if (isSuperseded(err) || START !== state || !here()) return;
    if (err.status === 401) { render(tokenRequiredPanel()); return; }
    render('<section class="blank" data-kind="error"><h1 class="visually-hidden">Start</h1><h2>Your flows could not be read</h2><p>' + esc(apiErrorText(err)) +
      '</p><div class="blank-actions"><button type="button" class="btn btn-primary btn-large" id="start-retry">Try again</button></div></section>');
    el("start-retry").addEventListener("click", function () { guardAction(this, startLoad); });
  });
}

function startRoleNames(state) { return (state.connections.roles || []).map(function (r) { return r.role; }); }

/* Can this starter run with the chosen role? The server's preview says so and starts nothing. */
function startCheck(state, kind) {
  var starter = START_STARTERS[kind], role = state.roles[kind], inputs = { role: role };
  inputs[starter.field] = "Is this role ready?";
  return api("/api/scenarios/preview", { method: "POST", body: { starter_id: starter.id, inputs: inputs, workspace: state.workspace } }).then(function (data) {
    state.checks[kind] = { role: role, errors: startErrors((data.readiness || {}).diagnostics), start: data.authority || {} };
  }, function (err) {
    if (isSuperseded(err) || err.status === 401) throw err;
    state.checks[kind] = { role: role, errors: [{ code: err.code || "", message: apiErrorText(err), fix: "Check your garuda.yaml, then choose Check again." }], start: {} };
  });
}

function startErrors(diagnostics) {
  return (diagnostics || []).filter(function (d) { return d.level === "error"; });
}

/* --- the choices ------------------------------------------------------------- */

/* The steps of a flow as flowline() groups. A step with workers shows as many as it may run. */
function startShape(pipeline) {
  return ((pipeline && pipeline.steps) || []).map(function (step) {
    if (step.kind === "parallel") return (step.members || []).map(function (m) { return { name: m.role }; });
    var most = (step.delegate || {}).max_workers || (step.orchestrate || {}).max_parallel;
    return [most > 1 ? { name: step.id, tasks: new Array(Math.min(most, 12)).fill("completed") } : { name: step.id }];
  });
}

/* A packaged flow's name in words; a name the user chose stays as it is. */
function startTitle(row) {
  if (row.source !== "packaged") return String(row.name);
  var words = String(row.name).replace(/-/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function startChoices(state) {
  var flows = (state.flows.flows || []).map(function (row) {
    var ready = !flowNeedsSetup(row) && !row.error && !!(row.readiness && row.readiness.can_run);
    return { key: "flow:" + row.name, kind: "flow", row: row, title: startTitle(row), ready: ready, own: row.source !== "packaged",
             text: row.description || row.steps + (row.steps === 1 ? " step" : " steps"), shape: startShape(row.pipeline) };
  });
  var starters = startRoleNames(state).length ? Object.keys(START_STARTERS).map(function (kind) {
    return { key: kind, kind: kind, title: START_STARTERS[kind].title, text: START_STARTERS[kind].text, ready: !state.checks[kind].errors.length, shape: [[{ name: "agent" }]] };
  }) : [];
  var chat = STATE.health && STATE.health.capabilities && STATE.health.capabilities.chat
    ? [{ key: "chat", kind: "chat", title: "Just chat", text: "One agent, back and forth.", ready: true, shape: [[{ name: "agent" }]] }] : [];
  var own = flows.filter(function (c) { return c.own; }), packaged = flows.filter(function (c) { return !c.own; });
  var all = own.concat(starters.slice(0, 1), packaged, starters.slice(1), chat);
  return { ready: all.filter(function (c) { return c.ready; }), later: all.filter(function (c) { return !c.ready; }) };
}

function startPicked(state) {
  var all = state.choices.ready.concat(state.choices.later);
  return all.filter(function (c) { return c.key === state.pick; })[0] || all[0] || null;
}

function startCardHtml(choice, picked) {
  return '<label class="pick" data-pick="' + esc(choice.key) + '"><input type="radio" name="start-pick" value="' + esc(choice.key) + '"' + (choice === picked ? " checked" : "") + ">" +
    (typeof flowline === "function" ? flowline(choice.shape, 260, { bare: true, h: 54, label: "" }).replace(' role="img" aria-label=""', ' aria-hidden="true"') : "") +
    "<b>" + esc(choice.title) + "</b>" + (choice.kind === "flow" && choice.own ? ' <span class="meta">yours</span>' : "") + "<span>" + esc(choice.text) + "</span></label>";
}

/* --- the page ----------------------------------------------------------------- */

function startRender() {
  var state = START, names = startRoleNames(state);
  state.choices = startChoices(state);
  // Never "run garuda init" over a file that only needs a correction: it would replace it.
  if (!names.length && (state.flows.config_error || state.connections.config_error)) {
    render('<header class="lead"><h1 class="lead-line">What should get done?</h1></header>' + startConfigErrorHtml(state) + '<button type="button" class="btn btn-primary btn-large" id="start-recheck">Check again</button>');
    el("start-recheck").addEventListener("click", function () { guardAction(this, startLoad, { busy: "Checking" }); });
    return;
  }
  if (state.connections.roles && !names.length) { startSetupRender(state); return; }
  var picked = startPicked(state);
  state.pick = picked && picked.key;
  var later = state.choices.later, grid = function (rows) {
    return '<div class="picks">' + rows.map(function (c) { return startCardHtml(c, picked); }).join("") + "</div>";
  };
  render('<header class="lead"><h1 class="lead-line">What should get done?</h1></header>' + startConfigErrorHtml(state) + START_WAITING_HTML +
    '<div class="start-grid"><form id="start-form" novalidate><label class="visually-hidden" for="start-task">Describe the task</label>' +
    '<textarea id="start-task" class="ask" data-field="task" rows="3" placeholder="Add a dark theme to the settings page, with tests"></textarea>' +
    '<div role="radiogroup" aria-labelledby="start-who"><h2 id="start-who">Who does it</h2>' + (state.choices.ready.length ? grid(state.choices.ready) : '<p class="meta">No flow is ready yet. Pick one below to see what it needs.</p>') +
    (later.length ? '<details class="start-later"' + (later.indexOf(picked) !== -1 || !state.choices.ready.length ? " open" : "") + "><summary>" + later.length + " more, after some setup</summary>" + grid(later) + "</details>" : "") +
    "</div>" + startMoreHtml(state) + "</form>" +
    '<aside class="panel start-panel" id="start-panel" aria-label="What is chosen"></aside></div>');
  startWaitingPaint(startWaitingCount());
  var task = el("start-task");
  task.value = chatStore(START_TASK_KEY) || "";
  task.addEventListener("input", function () {
    chatStore(START_TASK_KEY, task.value || null);
    clearFieldErrors(el("start-form"));
    startCommandPaint(state);
  });
  el("start-form").addEventListener("submit", function (event) { event.preventDefault(); });
  el("start-form").addEventListener("change", function (event) {
    if (event.target.name !== "start-pick") return;
    state.pick = event.target.value;
    setRouteParams(startParams(state));
    startPanelPaint(state);
  });
  startPanelPaint(state);
}

function startMoreHtml(state) {
  return '<p class="conn-more meta"><a href="#/flows?workspace=' + esc(state.workspace) + '">All flows in detail</a> <a href="#/starters">Starters with more fields</a>' +
    (STATE.health && STATE.health.capabilities.chat ? ' <a href="#/chat">Just chat with one agent</a>' : "") + "</p>";
}

/* Approvals of chats this tab keeps alive while another page is on screen. */
function startWaitingPaint(count) {
  var node = el("start-waiting");
  if (!node) return;
  node.hidden = !count;
  node.innerHTML = count ? '<span class="state" data-state="waiting">' + (count === 1 ? "1 approval waits" : count + " approvals wait") + ' in Chat</span> <a class="btn btn-small" href="#/chat">Open Chat</a>' : "";
}

function startWaitingCount() {
  return waitingChats().reduce(function (sum, chat) { return sum + chat.approvals.length; }, 0);
}

function startParams(state) {
  var pick = state.pick || "";
  return { workspace: state.workspace || null, flow: pick.indexOf("flow:") === 0 ? pick.slice(5) : null, with: pick.indexOf("flow:") === 0 ? null : pick };
}

function startConfigErrorHtml(state) {
  var message = state.flows.config_error || state.connections.config_error;
  if (!message) return "";
  if (typeof message === "object") message = message.message;
  return '<div class="notice err" id="start-config-error"><div class="notice-title">Your settings file has a mistake</div><div class="notice-body">' + codeText(message) +
    " Correct <code>garuda.yaml</code>, then check again. <code>garuda config check</code> shows every problem.</div></div>";
}

/* Nothing is set up: the two things to do, in order, and Chat if it already works. */
function startSetupRender(state) {
  var cards = state.connections.connections, ready = cards.filter(function (c) { return c.state === "ready"; });
  var here = cards.filter(function (c) { return c.state !== "not_installed" && c.state !== "off"; });
  render('<header class="lead"><h1 class="lead-line"><span>Set up once,</span> then start.</h1><p class="lead-sub">Garuda hands your task to coding tools you already pay for. It needs one of them, and to know which one does what.</p></header>' +
    START_WAITING_HTML + '<ol class="login-steps start-setup" id="start-setup"><li><p><b>Connect a tool</b></p>' +
    (ready.length ? '<p><span class="state" data-state="completed">' + esc(connNames(ready)) + (ready.length === 1 ? " is" : " are") + " logged in</span></p>"
      : here.length ? "<p>" + esc(connNames(here)) + (here.length === 1 ? " is" : " are") + " installed. Log in, or check whether you already are.</p>"
      : "<p>None is installed yet. Connections has the command for each one.</p>") +
    '<p><a class="btn' + (ready.length ? "" : " btn-primary") + '" href="#/connections">Open Connections</a></p></li>' +
    "<li><p><b>Let Garuda propose who does what</b></p><p>Open a terminal and run this. It finds your tools, shows what it would write, and asks before it writes.</p>" +
    commandLine("garuda init --flows pair") + '</li><li><p><b>Come back here</b></p><p><button type="button" class="btn" id="start-again">I ran it, check again</button></p></li></ol>' +
    startMoreHtml(state));
  startWaitingPaint(startWaitingCount());
  el("start-again").addEventListener("click", function () {
    guardAction(this, function () {
      return startLoad().then(function () { if (el("start-setup")) toast("Garuda found no roles yet. Run the command in step 2 first."); });
    }, { busy: "Checking" });
  });
}

/* --- the panel: what is chosen, what is missing, and the one button ------------- */

/* One row per role: its tool and model, and whether that tool is ready. */
function startRoleRow(state, name, fallback) {
  var role = (state.connections.roles || []).filter(function (r) { return r.role === name; })[0] || null;
  var harness = (role && role.harness) || (fallback && fallback.runtime_id) || null, model = (role && role.model_id) || (fallback && fallback.model_id) || null;
  var card = state.connections.connections.filter(function (c) { return c.id === harness; })[0] || null;
  var key = !card ? (state.connections.keys || []).filter(function (k) { return k.state === "missing_key" && (!model || k.models.indexOf(model) !== -1); })[0] : null;
  var out = { name: name, tool: card ? card.name : harness === "native" ? "Garuda itself" : harness, model: model, id: harness, end: "", block: "" };
  var mark = function (kind, word) { return '<span class="state" data-state="' + kind + '">' + word + "</span>"; };
  var link = function (word, about) { return '<a class="btn btn-small" href="#/connections">' + word + '<span class="visually-hidden"> ' + esc(about) + "</span></a>"; };
  if (!harness) { out.end = mark("unknown", "Not set up"); return out; }
  if (key) { out.end = link("Set the key", "for " + (model || "its model")); out.block = "Set " + key.names.join(" or ") + " first."; return out; }
  if (!card) { out.end = mark("unknown", "Not checked"); return out; }
  if (card.state === "ready") out.end = mark("completed", "Ready");
  else if (card.state === "off") { out.end = mark("cancelled", "Turned off"); out.block = card.name + " is turned off in your settings (disabled_runtimes)."; }
  else if (card.state === "not_installed") { out.end = link("Install", card.name); out.block = "Install " + card.name + " first."; }
  else if (card.state === "signed_out") {
    out.end = card.commands.login && state.connections.can_write
      ? '<button type="button" class="btn btn-small" data-start-login="' + esc(card.id) + '">Log in<span class="visually-hidden"> to ' + esc(card.name) + "</span></button>" : link("Log in", "to " + card.name);
    // OpenCode also works without an account: say it, and do not stand in the way.
    if ((card.login || {}).blocks_runs !== false) out.block = "Log in to " + card.name + " first.";
  } else {
    out.end = mark("unknown", card.why === "no_check" ? "Login unknown" : "Not checked");
    out.unchecked = card.why !== "no_check";
  }
  return out;
}

function startRows(state, choice) {
  if (choice.kind === "chat") return [];
  if (choice.kind !== "flow") return [startRoleRow(state, state.roles[choice.kind], null)];
  var members = {};
  ((choice.row.pipeline && choice.row.pipeline.steps) || []).forEach(function (step) { (step.members || []).forEach(function (m) { members[m.role] = members[m.role] || m; }); });
  return (choice.row.roles || []).map(function (name) { return startRoleRow(state, name, members[name]); });
}

/* What stops it that is not a login or an install, each with its next step. */
function startNeedsHtml(choice, errors) {
  var out = [], row = choice.row || {}, missing = row.missing_roles || [], off = row.settings_off || [];
  var init = row.source === "packaged" ? "garuda init --flows " + row.name : null;
  var confined = errors.filter(function (d) { return d.code === "workspace.readonly_unenforced"; });
  var written = !!(init && (missing.length || confined.length));
  if (missing.length) out.push("<p>" + (missing.length === 1 ? "The role " : "The roles ") + "<b>" + missing.map(esc).join("</b>, <b>") + "</b> " + (missing.length === 1 ? "does" : "do") + " not exist yet." +
    (init ? " This proposes " + (missing.length === 1 ? "it" : "them") + ":" : " Add " + (missing.length === 1 ? "it" : "them") + " under <code>roles:</code> in <code>garuda.yaml</code>.") + "</p>");
  if (confined.length) out.push("<p>" + (choice.kind === "ask" ? "The agent" : "A reading step") + " must not change files, and Garuda has no way to enforce that here yet." +
    (init ? (missing.length ? "" : " This writes a version that asks before every change instead:") : " " + codeText(confined[0].fix)) + "</p>");
  // Seen only once the roles exist: the reviewer is the same tool and model as who it reviews.
  var same = errors.filter(function (d) { return d.code === "flow.review_not_independent"; });
  if (same.length) out.push("<p>The reviewer would run as the same tool and model as the agent it reviews, so its review would not be independent. " +
    '<a href="#/connections">Connect a second tool</a>, then ' + (init ? "run this:</p>" + commandLine(init)
      : "give the reviewer role another <code>harness</code> or <code>model_id</code> in <code>garuda.yaml</code>.</p>"));
  if (written) out.push(commandLine(init) + '<details class="conn-how"><summary>What this command does</summary>' + flowInitNoteHtml() + "</details>");
  if (confined.length) out.push('<p class="meta"><a href="' + START_READONLY_GUIDE + '" target="_blank" rel="noopener noreferrer">Other ways to keep a role from editing</a></p>');
  off.forEach(function (s) {
    if (written && s.file === "garuda.yaml") return;  // the command above turns it on
    out.push("<p>This kind of step is off until you allow it. Add this to your own <code>" + esc(s.file) + "</code>:</p>" + commandLine(s.line));
  });
  if (row.error && !missing.length) out.push("<p>" + codeText(withoutCode(row.error.message, row.error.code)) + " " + codeText(row.error.fix || "") + "</p>");
  errors.filter(function (d) { return confined.indexOf(d) === -1 && same.indexOf(d) === -1; }).forEach(function (d) {
    out.push("<p>" + codeText(withoutCode(d.message, d.code)) + " " + codeText(d.fix || "") + "</p>");
  });
  return out.length ? '<div class="start-needs" id="start-needs"><h3>Before it can start</h3>' + out.join("") + '<button type="button" class="btn btn-small" id="start-recheck">Check again</button></div>' : "";
}

/* Why the dashboard copies instead of starting, or "" when it can start this one. */
function startCopyOnly(state, choice) {
  var host = state.flows.host || {};
  if (host.mode === "read-only") return "This dashboard is read-only. To start work from here, stop it and run <code>garuda web</code> again without <code>--read-only</code>.";
  if (!host.start_available) return "On this computer work starts from a terminal; starting from this page needs Linux.";
  var reasons = choice.kind === "flow" ? (choice.row.start || {}).supported ? [] : (choice.row.start || {}).reasons || [{ message: "The server did not say why.", fix: "" }]
    : state.checks[choice.kind].start.can_start ? [] : state.checks[choice.kind].start.diagnostics || [];
  return reasons.length ? "It starts only from a terminal. " + codeText(withoutCode(reasons[0].message, reasons[0].code)) : "";
}

function startCommand(state, choice, task) {
  var path = (state.flows.host || {}).workspace || state.flows.workspace;
  if (choice.kind === "flow") return flowCliCommand(choice.row.name, path, task);
  return "garuda run --role " + shellWord(state.roles[choice.kind]) + (choice.kind === "ask" ? " --no-edits" : "") + " --task " + (task === undefined ? '"<your task>"' : shellWord(task)) +
    (path ? " --workspace " + shellWord(path) : "");
}

function startTask() { var node = el("start-task"); return node && /\S/.test(node.value) ? node.value.trim() : undefined; }

function startCommandPaint(state) {
  var node = el("start-command"), choice = startPicked(state);
  if (node && choice) node.textContent = startCommand(state, choice, startTask());
}

function startWorkspaceHtml(state) {
  var rows = (STATE.config && STATE.config.workspaces) || [], current = rows.filter(function (r) { return r.index === state.workspace; })[0];
  if (rows.length < 2) return '<p class="meta">Runs in <code title="' + esc(state.flows.workspace) + '">' + esc(fmt.tail(current ? current.path : state.flows.workspace, 34)) + "</code></p>";
  return '<label class="start-select">Runs in <select id="start-workspace">' + rows.map(function (r) {
    return '<option value="' + esc(r.index) + '"' + (r === current ? " selected" : "") + ' title="' + esc(r.path) + '">' + esc(fmt.tail(r.path, 34)) + "</option>";
  }).join("") + "</select></label>";
}

function startPanelPaint(state, focus) {
  var choice = startPicked(state), panel = el("start-panel");
  if (!panel) return;
  if (!choice) { panel.innerHTML = '<p>There is nothing to start here. <a href="#/connections">Connect a tool</a> first.</p>'; return; }
  if (choice.kind === "chat") {
    panel.innerHTML = "<h2>Just chat</h2>" + startWorkspaceHtml(state) + '<p>You pick the agent on the next page. What you typed here goes with you.</p><a class="btn btn-primary btn-large start-go" id="start-chat" href="#/chat">Open Chat</a>';
    el("start-chat").addEventListener("click", function () { chatStore(START_CHAT_KEY, el("start-task").value || null); });
    startPanelWire(state);
    return;
  }
  var rows = startRows(state, choice), errors = choice.kind === "flow" ? startErrors((choice.row.readiness || {}).diagnostics) : state.checks[choice.kind].errors;
  var needs = startNeedsHtml(choice, errors), blocks = rows.map(function (r) { return r.block; }).filter(function (b, i, all) { return b && all.indexOf(b) === i; });
  if (choice.kind === "flow" && !needs && !choice.ready) needs = '<div class="start-needs" id="start-needs"><h3>Before it can start</h3><p>The server says this flow is not ready. Open its details to see why.</p></div>';
  var blocked = !!(needs || blocks.length), copyOnly = startCopyOnly(state, choice), names = startRoleNames(state);
  var unchecked = rows.some(function (r) { return r.unchecked; }) && state.connections.can_write;
  var command = '<pre class="start-command"><code id="start-command">' + esc(startCommand(state, choice, startTask())) + "</code></pre>";
  panel.innerHTML = "<h2>" + esc(choice.title) + "</h2>" + (choice.kind === "flow" && choice.row.source === "project" ? '<p class="meta">From this project\'s garuda.yaml, not your own settings. Read its steps before you start it.</p>' : "") + startWorkspaceHtml(state) +
    (choice.kind !== "flow" && names.length > 1 ? '<label class="start-select">Agent <select id="start-role">' + names.map(function (n) { return "<option" + (n === state.roles[choice.kind] ? " selected" : "") + ">" + esc(n) + "</option>"; }).join("") + "</select></label>" : "") +
    '<ul class="start-roles">' + rows.map(function (r) {
      return '<li data-role="' + esc(r.name) + '"><span>' + esc(r.name) + '<span class="meta">' + esc(r.tool ? r.tool + (r.model ? ", " + r.model : ", its default model") : "no tool chosen") + "</span></span>" + r.end + "</li>";
    }).join("") + "</ul>" + (unchecked ? '<p class="meta">A login that is not checked is tried when it starts. <button type="button" class="btn btn-small" id="start-logins">Check now</button></p>' : "") + needs +
    '<button type="button" class="btn btn-primary btn-large start-go" id="start-go"' + (blocked ? " disabled" : "") + ">" + (copyOnly ? "Copy command" : "Start") + "</button>" +
    '<p class="meta" id="start-why">' + (blocks.length ? esc(blocks.join(" ")) : needs ? "Do the step above first." : copyOnly || "It starts now and you can watch it work.") + "</p>" +
    '<div id="start-result" role="status"></div>' +
    (blocked ? "" : copyOnly ? '<p>Open a terminal, paste it and press Enter. It then shows on <a href="#/">Home</a>.</p>' + command
      : '<details class="conn-how"><summary>Start it from a terminal</summary>' + command + '<button type="button" class="btn btn-small" id="start-copy">Copy</button></details>') +
    '<p class="meta"><a href="' + esc(startDetailsHref(state, choice)) + '" id="start-details">Steps, checks and more options</a></p>';
  startPanelWire(state, choice, copyOnly);
  if (focus && el(focus) && !el(focus).disabled) el(focus).focus();
}

function startDetailsHref(state, choice) {
  return choice.kind === "flow" ? flowHref(choice.row.name, state.workspace) : "#/starters/" + START_STARTERS[choice.kind].id + "?workspace=" + state.workspace;
}

function startPanelWire(state, choice, copyOnly) {
  var on = function (id, event, fn) { if (el(id)) el(id).addEventListener(event, fn); };
  on("start-workspace", "change", function () { location.hash = "#/start?workspace=" + encodeURIComponent(this.value); });
  on("start-role", "change", function () {
    state.roles[choice.kind] = this.value;
    startCheck(state, choice.kind).then(function () { if (START === state && el("start-panel")) startPanelPaint(state, "start-role"); }, function (err) { if (!isSuperseded(err)) toast(apiErrorText(err)); });
  });
  on("start-recheck", "click", function () { guardAction(this, startLoad, { busy: "Checking" }); });
  on("start-logins", "click", function () {
    guardAction(this, function () { return api("/api/providers/refresh", { method: "POST", body: {} }).then(function () { return startConnections(state); }); }, { busy: "Checking", errorTarget: "start-result" });
  });
  on("start-copy", "click", function () { startCopy(state, choice); });
  on("start-go", "click", function () {
    if (copyOnly) startCopy(state, choice);
    else if (startTaskGiven()) guardAction(this, function () { return startGo(state, choice); }, { busy: "Starting" });
  });
  // The details page has its own form: what was typed here is its draft.
  on("start-details", "click", function () {
    var task = startTask(), fields = {};
    if (!task) return;
    fields[choice.kind === "flow" ? "goal" : START_STARTERS[choice.kind].field] = task;
    if (choice.kind !== "flow") fields.role = state.roles[choice.kind];
    chatStore(choice.kind === "flow" ? flowDraftKey({ workspace: state.workspace, name: choice.row.name }) : starterDraftKey({ workspace: state.workspace, id: START_STARTERS[choice.kind].id }), JSON.stringify(fields));
  });
  el("start-panel").querySelectorAll("[data-start-login]").forEach(function (button) {
    button.addEventListener("click", function () {
      openLogin(button.getAttribute("data-start-login"), { onDone: function () { startConnections(state); } });
    });
  });
}

/* A login changed behind the dialog: read the states again, keep everything else. */
function startConnections(state) {
  return api("/api/connections").then(function (payload) {
    if (START !== state || !el("start-panel")) return;
    state.connections = payload;
    startPanelPaint(state);
  });
}

function startTaskGiven() {
  var form = el("start-form");
  clearFieldErrors(form);
  return startTask() !== undefined || !showFieldError(form, "task", "Say what should get done first.");
}

function startCopy(state, choice) {
  if (!startTaskGiven()) return;
  navigator.clipboard.writeText(startCommand(state, choice, startTask())).then(function () { toast("Command copied. Paste it in a terminal."); }, function () {
    window.getSelection().selectAllChildren(el("start-command"));
    toast("The browser did not allow copying. The command is selected: copy it from there.");
  });
}

/* --- starting ------------------------------------------------------------------ */

function startFail(html) {
  var node = el("start-result");
  if (node) node.innerHTML = html;
}

/* A fresh preview, then exactly that one. The same preview tried twice keeps its operation id,
 * so a lost answer or a second click can never start a second run. */
function startGo(state, choice) {
  var starter = START_STARTERS[choice.kind], here = viewGuard(), inputs = {};
  if (starter) { inputs[starter.field] = startTask(); inputs.role = state.roles[choice.kind]; }
  else { inputs.flow = choice.row.name; inputs.goal = startTask(); }
  var body = { starter_id: starter ? starter.id : "run-flow", inputs: inputs, workspace: state.workspace };
  startFail("");
  return api("/api/scenarios/preview", { method: "POST", body: body }).then(function (data) {
    if (!here()) return;
    var authority = data.authority || {};
    var stops = startErrors((data.readiness || {}).diagnostics).concat(authority.can_start ? [] : authority.diagnostics || []);
    if (stops.length || !authority.can_start) {
      startFail('<div class="notice err"><div class="notice-title">It cannot start yet</div><div class="notice-body">' + (stops.length
        ? codeText(withoutCode(stops[0].message, stops[0].code)) + " " + codeText(stops[0].fix || "") : "Open the details below to see why.") + "</div></div>");
      return;
    }
    var key = JSON.stringify([body, data.plan.digest, authority.digest]);
    if (!state.sent || state.sent.key !== key) state.sent = { key: key, id: crypto.randomUUID() };
    return api("/api/scenarios/start", { method: "POST", body: Object.assign({ operation_id: state.sent.id, preview_digest: data.plan.digest, authority_digest: authority.digest }, body) }).then(function (row) {
      watchOperation(row.operation_id);  // its approvals stay alive from any page of this tab
      chatStore(START_TASK_KEY, null);
      if (here()) return startFollow(row, here);
    });
  }).catch(function (err) {
    if (isSuperseded(err) || !here()) return;
    if (err.status === 401) { render(tokenRequiredPanel()); return; }
    var changed = err.code === "starter.preview_changed" || err.code === "starter.authority_changed";
    startFail(changed ? '<div class="notice err"><div class="notice-title">Something changed just now</div><div class="notice-body">A file or setting changed while it was starting. Press Start again.</div></div>' : starterErrorHtml(err));
  });
}

/* Admitted: open its page as soon as the operation names its session. */
function startFollow(row, here) {
  if (row.session_id) {
    location.hash = "#/sessions/" + encodeURIComponent(row.session_id) + "?operation=" + encodeURIComponent(row.operation_id);
    return;
  }
  if (OPERATION_SETTLED.indexOf(row.status) !== -1) { startFail(starterOperationHtml(row, [], "flow")); return; }
  return new Promise(function (resolve) { setTimeout(resolve, 700); }).then(function () {
    if (!here()) return;
    return api("/api/scenario-operations/" + encodeURIComponent(row.operation_id)).then(function (next) { if (here()) return startFollow(next, here); });
  });
}
