/* Talking to an agent, with sources.
 *
 * The poll here is load-bearing in a way no other poll in this app is: it doubles as the
 * heartbeat that keeps a parked approval alive. An owner the server has not heard from within
 * its grace window has its pending asks denied — which is what makes closing this tab
 * mid-approval safe instead of leaving a run and its container wedged for the full five-minute
 * timeout. Three consequences shape this file:
 *
 * - The poll keeps running while it matters (a turn running, a send in flight, an approval
 *   pending) even when the tab is hidden or the user has gone to another dashboard page: the
 *   chat lives on the server either way, and stopping the heartbeat there used to deny the
 *   user's own approval and call it "User denied". It stops when the tab is closed, which is
 *   the abandonment the reaper exists for.
 * - Its intervals are derived from the grace window the server reports rather than hardcoded.
 * - Who settled an ask comes from the server's record, never from the transcript's wording.
 *
 * Everything the poll renders is rendered only when it changed: transcript rows are appended,
 * approval cards are keyed by ask id, so a button press, a focus or a text selection survives
 * the next tick.
 *
 * Sources — uploaded files and fetched URLs — become files in the agent's workspace, and the
 * next message names them. The server does that part; this view's job is to make it visible
 * which sources the agent has been told about and which are still queued. */

"use strict";

var CHAT_POLL_MS = 900;
/* While on another dashboard page, a chat needs only its heartbeat, not a 0.9 s transcript. */
var CHAT_BACKGROUND_MS = 5000;
/* A hidden tab's timers are throttled to at least 1 s, and to once a minute after five hidden
 * minutes in Chrome, so asking for less buys nothing. The server's grace window (90 s by
 * default) is sized to outlast that minute. */
var CHAT_HIDDEN_MS = 15000;
/* Backoff while the dashboard cannot be reached: doubling from the poll interval, capped. */
var CHAT_BACKOFF_MAX_MS = 30000;
var CHAT_MAX_ROWS = 400;
/* Longer transcript text is cut behind a "Show all" button; an answer gets more room than a
 * tool's output, because its conclusion comes last. */
var CHAT_ROW_CHARS = 4000;
var CHAT_ANSWER_CHARS = 12000;
/* The server's own limit on one message (live.MAX_TASK_CHARS; a test keeps them equal). */
var CHAT_MESSAGE_CHARS = 20000;
/* Must stay under the server's own decoded ceiling (grounding.MAX_SOURCE_BYTES, 8 MiB) so an
 * oversized file is refused here, with a sentence, instead of after a 12 MiB upload. */
var MAX_UPLOAD_BYTES = 8 * 1024 * 1024;

var CHAT_ID_KEY = "garuda_chat_id";
var CHAT_DRAFT_KEY = "garuda_chat_draft:";
/* Memory fallback for when sessionStorage is unavailable (private mode, blocked storage). */
var CHAT_MEMORY = {};
/* Every chat this tab has open, by id, each with its own poller (`chat.poller`, never
 * STATE.poller: that slot belongs to whichever view is mounted, and a chat's heartbeat may
 * outlive its view). STATE.chat is the one on screen, or the one to resume. */
var CHAT_OPEN = {};
/* The Runtimes group of the New chat picker (GET /api/chat/runtimes): external harnesses
 * with their readiness, models and the permissions each can honour. Loaded when the form
 * opens; the server repeats every check when a chat starts. */
var CHAT_RUNTIMES = { state: "idle", rows: [], error: null };

function chatStore(key, value) {
  try {
    if (value === undefined) {
      var stored = sessionStorage.getItem(key);
      return stored !== null ? stored : (CHAT_MEMORY[key] || null);
    }
    if (value === null) sessionStorage.removeItem(key); else sessionStorage.setItem(key, value);
  } catch (e) { /* storage blocked: the memory copy below still holds for this page */ }
  if (value === undefined) return CHAT_MEMORY[key] || null;
  if (value === null) delete CHAT_MEMORY[key]; else CHAT_MEMORY[key] = value;
  return value;
}

/* --- opening a chat ------------------------------------------------------- */

function chatView() {
  if (!canRun()) {
    render(
      '<div class="page-head"><h1>Chat</h1></div>' +
      '<div class="empty"><p><strong>This dashboard was started read-only.</strong></p>' +
      "<p>Relaunch <code>garuda web</code> without <code>--read-only</code>. It runs tools " +
      "as you, and asks before anything destructive unless you raise " +
      "<code>--max-permission</code>.</p></div>"
    );
    return Promise.resolve();
  }
  // A chat still being watched from another page is resumed as it is, rows and all.
  if (STATE.chat && STATE.chat.poller) return openChat(STATE.chat.id, STATE.chat.info);
  render('<div class="loading">Looking for your chat…</div>');
  return api("/api/chat")
    .then(function (payload) {
      if ((location.hash || "") !== "#/chat") return;
      var chats = payload.chats || [];
      var remembered = STATE.chat ? STATE.chat.id : chatStore(CHAT_ID_KEY);
      var match = null;
      chats.forEach(function (chat) { if (chat.chat_id === remembered) match = chat; });
      if (match) return openChat(match.chat_id, match);
      if (!remembered && chats.length) {
        // Opened from another tab, or before this tab lost its storage: rejoin the newest
        // rather than opening a second one by accident.
        var newest = chats[chats.length - 1];
        return openChat(newest.chat_id, newest);
      }
      renderChatStart({ gone: remembered || null, chats: chats });
      // Said once: the next visit is a plain start page, not the same warning forever.
      if (remembered) {
        chatStore(CHAT_ID_KEY, null);
        chatStore(CHAT_DRAFT_KEY + remembered, null);
      }
      if (STATE.chat && STATE.chat.id === remembered) {
        var stale = STATE.chat;
        STATE.chat = null;
        unwatchChat(stale);
      }
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      if (err.status === 401) { render(tokenRequiredPanel()); return; }
      render('<div class="page-head"><h1>Chat</h1></div>' +
             '<div class="notice err"><div class="notice-title">Can\'t reach the dashboard</div>' +
             '<div class="notice-body">' + esc(err.message) + "</div>" +
             '<div class="composer-row"><button type="button" class="btn" id="chat-retry-open">' +
             "Retry</button></div></div>");
      var retry = el("chat-retry-open");
      if (retry) retry.addEventListener("click", chatView);
    });
}

/* An explicit start. Opening the page (or pressing its number key) used to create a chat with
 * its own workspace and environment as a side effect. */
function renderChatStart(options) {
  options = options || {};
  var config = STATE.config || {};
  var gone = options.gone
    ? '<div class="notice chat-gone"><div class="notice-title">Your previous chat is gone</div>' +
      '<div class="notice-body">Chat <span class="mono">' + esc(String(options.gone).slice(0, 8)) +
      "</span> is no longer open on the server — it was ended, reclaimed after sitting " +
      "unwatched, or the dashboard was restarted. Its transcript stays in " +
      '<a href="#/runs">Runs</a>.</div></div>'
    : "";
  var live = (options.chats || []).map(function (chat) {
    return '<div class="source"><span class="mono">' + esc(chat.chat_id.slice(0, 8)) + "</span>" +
      '<span class="meta">' + esc(chat.agent) + " · " + esc(chat.permission_mode) + " · " +
      esc(fmt.num(chat.turns)) + " turns</span>" +
      '<span class="meta source-origin">' + esc(fmt.tail(chat.workspace, 48)) + "</span>" +
      '<span class="flag flag-warn" data-waiting-for="' + esc(chat.chat_id) + '"' +
      (chat.pending_approvals ? "" : " hidden") + ">waiting for your approval</span>" +
      '<button type="button" class="btn" data-resume="' + esc(chat.chat_id) + '">Resume</button></div>';
  }).join("");
  // A chat holds its workspace, so one that is open elsewhere is named and not the default.
  var holders = {};
  (options.chats || []).forEach(function (chat) { holders[chat.workspace] = chat.chat_id; });
  var free = (config.workspaces || []).filter(function (ws) { return !holders[ws.path]; })[0];
  var workspaces = (config.workspaces || []).map(function (ws) {
    return '<option value="' + esc(ws.index) + '"' + (ws === free ? " selected" : "") + ">" + esc(fmt.tail(ws.path, 60)) +
      (holders[ws.path] ? " (open in chat " + esc(holders[ws.path].slice(0, 8)) + ")" : "") + "</option>";
  }).join("");
  var agents = (config.agents || []).map(function (name) {
    return '<option value="' + esc(name) + '"' + (name === config.default_agent ? " selected" : "") +
      ">" + esc(name) + "</option>";
  }).join("");
  var modes = (config.permission_modes || []).map(function (name) {
    return '<option value="' + esc(name) + '"' + (name === config.max_permission ? " selected" : "") +
      ">" + esc(name) + "</option>";
  }).join("");
  var models = (config.recent_models || []).map(function (name) {
    return '<option value="' + esc(name) + '"></option>';
  }).join("");
  var choices = chatModelChoices(config);
  var modelOptions = '<optgroup label="Garuda models">' + choices.map(function (choice, index) {
    return '<option value="' + esc(index) + '">' + esc(choice.label) + "</option>";
  }).join("") + '<option value="other">Other model (type a provider/model)…</option></optgroup>' +
    '<optgroup label="Runtimes" id="chat-new-runtimes">' + runtimeOptionsHtml() + "</optgroup>";
  render(
    '<div class="page-head"><h1>Chat</h1></div>' + gone +
    (live ? '<div class="card"><div class="page-head sub-head"><h2>Open chats</h2></div>' + live + "</div>" : "") +
    '<div class="card"><form id="chat-new-form" class="composer">' +
    '<div class="page-head sub-head"><h2>New chat</h2></div>' +
    '<div class="stat-sub">Opens a conversation with its own environment in the workspace you ' +
    "pick. It holds that workspace until you end it or it sits unwatched long enough for the " +
    "dashboard to reclaim it.</div>" +
    '<div class="composer-row chat-new-fields">' +
    (workspaces ? '<label>Workspace <select id="chat-new-workspace">' + workspaces + "</select></label>" : "") +
    (agents ? '<label>Agent <select id="chat-new-agent">' + agents + "</select></label>" : "") +
    '<label>Model <select id="chat-new-model-choice">' + modelOptions + "</select></label>" +
    '<label id="chat-new-model-other" hidden>Model name <input id="chat-new-model" ' +
    'list="chat-new-models" placeholder="provider/model or a settings.yaml alias"></label>' +
    '<datalist id="chat-new-models">' + models + "</datalist>" +
    (modes ? '<label>Permission <select id="chat-new-permission">' + modes + "</select></label>" : "") +
    "</div>" +
    '<div id="chat-new-model-note"></div>' +
    '<div id="chat-new-runtime-unavailable"></div>' +
    '<div id="chat-new-error"></div>' +
    '<div class="composer-row"><button type="submit" class="btn btn-primary" id="chat-new-start">' +
    'Start chat</button><span class="stat-sub" id="chat-new-state"></span></div>' +
    "</form></div>"
  );
  el("chat-new-form").addEventListener("submit", function (event) {
    event.preventDefault();
    startChat();
  });
  el("chat-new-model-choice").addEventListener("change", function () { showModelChoice(choices); });
  showModelChoice(choices);
  loadChatRuntimes(choices);
  wireResume(view());
  renderOtherChats();
}

function wireResume(root) {
  root.querySelectorAll("[data-resume]").forEach(function (button) {
    button.addEventListener("click", function () {
      var id = button.getAttribute("data-resume");
      chatStore(CHAT_ID_KEY, id);
      openChat(id, null);
      focusComposer();
    });
  });
}

/* Open one chat from another page (the Approvals page's link). */
function goToChat(id) {
  chatStore(CHAT_ID_KEY, id);
  if (!STATE.chat || STATE.chat.id !== id) STATE.chat = CHAT_OPEN[id] || null;
  location.hash = "#/chat";
}

/* After Start, Resume or an answered card the next thing is the message box. On a touch
 * screen that would raise the keyboard over the chat, so focus goes to the page instead. */
function focusComposer() {
  var touch = typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches;
  var node = (!touch && el("chat-task")) || view();
  if (node) node.focus({ preventScroll: true });
}

/* The models Garuda's own loop can call here (`native_models` from /api/config, the same
 * credential readings the Providers page shows): the configured default first, then every
 * settings.yaml alias. Each says whether it is ready — a key variable is set, or the alias
 * names an `api_base` — so a model with no credential is visible before Start, not after
 * a provider 401. `value` is what the start request sends: nothing for the default. */
function chatModelChoices(config) {
  var native = config.native_models || {};
  var out = [];
  var add = function (row, value, name) {
    var cred = row.credential || {};
    out.push({
      value: value, ready: cred.ready !== false, state: cred.state || "unknown",
      detail: cred.detail || "", keyEnv: cred.key_env || [],
      label: name + " — " + row.model + (row.endpoint ? " @ " + row.endpoint : "") +
             " (" + (cred.ready === false ? "not ready" : cred.state === "unknown" ? "not checked" : "ready") + ")"
    });
  };
  if (native.default) add(native.default, undefined, "Default");
  (native.aliases || []).forEach(function (row) { add(row, row.id, row.id); });
  if (!out.length) {
    out.push({ value: undefined, ready: true, state: "unknown", detail: "", keyEnv: [],
               label: "Default — " + (config.default_model || "the configured model") });
  }
  return out;
}

function selectedModelChoice(choices) {
  var node = el("chat-new-model-choice");
  if (!node || node.value === "other" || node.value.indexOf("rt:") === 0) return null;
  return choices[Number(node.value)] || null;
}

/* --- the Runtimes group ---------------------------------------------------- */

var CHAT_RUNTIMES_LOAD = 0;

function loadChatRuntimes(choices) {
  // Only the newest load applies: a form re-rendered while an older one was in flight
  // must not be overwritten by it.
  var load = ++CHAT_RUNTIMES_LOAD;
  CHAT_RUNTIMES = { state: "loading", rows: CHAT_RUNTIMES.rows, error: null };
  api("/api/chat/runtimes")
    .then(function (payload) {
      if (load !== CHAT_RUNTIMES_LOAD) return;
      CHAT_RUNTIMES = { state: "ready", rows: payload.runtimes || [], error: null };
    })
    .catch(function (err) {
      if (load !== CHAT_RUNTIMES_LOAD) return;
      CHAT_RUNTIMES = isSuperseded(err) ? { state: "idle", rows: [], error: null }
        : { state: "failed", rows: [], error: err.code + ": " + err.message };
    })
    .then(function () {
      if (load !== CHAT_RUNTIMES_LOAD) return;
      var group = el("chat-new-runtimes");
      var node = el("chat-new-model-choice");
      if (!group || !node) return;
      var kept = node.value;
      group.innerHTML = runtimeOptionsHtml();
      // A choice made while the list loaded stays made, when it is still on offer.
      if (kept && node.querySelector('option[value="' + kept + '"]:not([disabled])')) node.value = kept;
      showModelChoice(choices);
    });
}

function runtimeLoginWords(row) {
  var login = row.login || {};
  var age = typeof login.age_seconds === "number" ? " (checked " + fmt.duration(login.age_seconds * 1000) + " ago)" : "";
  return (login.words || "login not checked yet") + (login.state === "authenticated" ? age : "");
}

function runtimeShortState(row) {
  return { "harness.logged_out": "logged out", "harness.cli_missing": "not installed",
           "harness.disabled": "disabled", "role.workspace_unsupported": "not available here",
           "role.mode_exceeds_permissions": "needs a looser permission" }[row.code] ||
    "not available";
}

function runtimeOptionsHtml() {
  if (CHAT_RUNTIMES.state === "failed") {
    return '<option disabled value="">Runtimes could not be listed (see the Runtimes page)</option>';
  }
  if (CHAT_RUNTIMES.state !== "ready") return '<option disabled value="">Loading runtimes…</option>';
  if (!CHAT_RUNTIMES.rows.length) return '<option disabled value="">No external harness is configured</option>';
  return CHAT_RUNTIMES.rows.map(function (row, index) {
    if (!row.ready) {
      return '<option disabled value="rt:' + index + ':x" data-runtime="' + esc(row.runtime_id) + '">' +
        esc(row.name + " — " + runtimeShortState(row) + " (see Runtimes)") + "</option>";
    }
    var state = row.login && row.login.state === "authenticated" ? "logged in" : "ready, login not confirmed";
    var out = '<option value="rt:' + index + ':d" data-runtime="' + esc(row.runtime_id) + '">' +
      esc(row.name + " — harness default (" + state + ")") + "</option>";
    (row.models || []).forEach(function (model, m) {
      out += '<option value="rt:' + index + ":" + m + '" data-runtime="' + esc(row.runtime_id) + '">' +
        esc(row.name + " — " + model + " (" + state + ")") + "</option>";
    });
    return out;
  }).join("");
}

/* The selected runtime as {row, model}, or null for a Garuda model. */
function selectedRuntimeChoice() {
  var node = el("chat-new-model-choice");
  if (!node || node.value.indexOf("rt:") !== 0) return null;
  var parts = node.value.split(":");
  var row = CHAT_RUNTIMES.rows[Number(parts[1])];
  if (!row) return null;
  return { row: row, model: parts[2] === "d" ? null : (row.models || [])[Number(parts[2])] || null };
}

/* The permissions the selected runtime can honour, under the dashboard's ceiling; a
 * Garuda model gets the ceiling's list back. The server refuses the rest regardless. */
function renderPermissionOptions(runtime) {
  var node = el("chat-new-permission");
  if (!node) return [];
  var config = STATE.config || {};
  var kept = node.value || config.max_permission;
  var fits = {};
  if (runtime) (runtime.row.permission_modes || []).forEach(function (entry) { fits[entry.mode] = entry.reason; });
  var refused = [];
  node.innerHTML = (config.permission_modes || []).map(function (name) {
    var reason = runtime ? (name in fits ? fits[name] : "above this dashboard's ceiling") : null;
    if (reason) refused.push({ mode: name, reason: reason });
    return '<option value="' + esc(name) + '"' + (reason ? " disabled" : "") +
      (reason ? ' title="' + esc(reason) + '"' : "") + ">" + esc(name + (reason ? " (not on this runtime)" : "")) +
      "</option>";
  }).join("");
  var usable = Array.prototype.filter.call(node.options, function (o) { return !o.disabled; });
  var keep = usable.filter(function (o) { return o.value === kept; })[0] ||
    usable.filter(function (o) { return o.value === config.max_permission; })[0] || usable[usable.length - 1];
  if (keep) node.value = keep.value;
  return refused;
}

function runtimeNoteHtml(runtime, refused) {
  var row = runtime.row;
  var authenticated = row.login && row.login.state === "authenticated";
  var head = (authenticated ? "ready: " : "") + row.name + " " + runtimeLoginWords(row) +
    (row.version ? " · adapter " + row.version : "") + " · runs " +
    (runtime.model ? runtime.model : "its default model");
  var html = '<div class="stat-sub" data-model-state="' + (authenticated ? "ready" : "unconfirmed") +
    '" data-runtime-note="' + esc(row.runtime_id) + '">' + esc(head) +
    (authenticated ? "" : " — the start checks the login again") + "</div>";
  if (row.note) html += '<div class="stat-sub">' + esc(row.note) + "</div>";
  if (refused.length) {
    html += '<div class="stat-sub" data-runtime-permissions>Not offered on ' + esc(row.name) + ": " +
      refused.map(function (r) { return esc(r.mode) + " — " + esc(r.reason); }).join("; ") + "</div>";
  }
  return html;
}

function renderUnavailableRuntimes() {
  var box = el("chat-new-runtime-unavailable");
  if (!box) return;
  var off = CHAT_RUNTIMES.rows.filter(function (row) { return !row.ready; });
  var failed = CHAT_RUNTIMES.state === "failed";
  if (!off.length && !failed) { box.innerHTML = ""; return; }
  // Each harness that cannot chat says why; the ones simply not installed share one line.
  var missing = off.filter(function (row) { return row.code === "harness.cli_missing"; });
  var other = off.filter(function (row) { return row.code !== "harness.cli_missing"; });
  var lines = other.map(function (row) {
    return "<strong>" + esc(row.name) + "</strong> — " +
      esc(String(row.reason || runtimeShortState(row)).replace(/[.\s]+$/, ""));
  });
  if (missing.length) {
    lines.push("not installed: " + missing.map(function (row) { return esc(row.name); }).join(", "));
  }
  box.innerHTML = '<div class="stat-sub" data-runtimes-unavailable>' +
    (failed ? "Runtimes could not be listed — " + esc(CHAT_RUNTIMES.error) + ". "
            : "Not available to chat: " + lines.join(" · ") + ". ") +
    'See the <a href="#/runtimes">Runtimes</a> page.</div>';
}

/* Under the picker: what the selected model needs. A model with no credential disables
 * Start and names every way out; the server refuses it the same way regardless. */
function showModelChoice(choices) {
  var runtime = selectedRuntimeChoice();
  var choice = runtime ? null : selectedModelChoice(choices);
  var other = el("chat-new-model-other");
  if (other) other.hidden = !!choice || !!runtime;
  // An external harness runs its own agent: Garuda's agent profiles do not apply to it.
  var agent = el("chat-new-agent");
  if (agent && agent.parentNode) agent.parentNode.hidden = !!runtime;
  var refused = renderPermissionOptions(runtime);
  renderUnavailableRuntimes();
  var note = el("chat-new-model-note");
  var button = el("chat-new-start");
  if (runtime) {
    var permission = el("chat-new-permission");
    var noMode = !!(permission && (!permission.value || permission.selectedOptions[0].disabled));
    if (button) button.disabled = !runtime.row.ready || noMode;
    if (note) note.innerHTML = runtimeNoteHtml(runtime, refused);
    return;
  }
  var blocked = !!(choice && !choice.ready);
  if (button) button.disabled = blocked;
  if (!note) return;
  if (!blocked) {
    note.innerHTML = choice && choice.detail
      ? '<div class="stat-sub" data-model-state="' + esc(choice.state) + '">' + esc(choice.detail) + "</div>"
      : "";
    return;
  }
  note.innerHTML = modelCredentialNotice(choice.detail, choice.keyEnv);
}

function modelCredentialNotice(message, keyEnv) {
  var key = keyEnv && keyEnv.length ? keyEnv[0] : "the provider's API key variable";
  return '<div class="notice err" data-model-credential="missing">' +
    '<div class="notice-title">This model has no usable credential</div>' +
    '<div class="notice-body">' + esc(message) + "</div>" +
    '<div class="notice-body">Ways out: export ' + esc(key) + " where the dashboard runs and " +
    "restart it; or add a local OpenAI-compatible model alias with <code>api_base</code> to " +
    "your global settings.yaml and pick it here; or run a Claude or Codex role from " +
    '<a href="#/starters">Starters</a> or <a href="#/flows">Flows</a>. ' +
    "No request was sent.</div></div>";
}

function startChat() {
  var button = el("chat-new-start");
  if (!button || button.disabled) return Promise.resolve();
  var config = STATE.config || {};
  var value = function (id) { var node = el(id); return node ? node.value : ""; };
  var choices = chatModelChoices(config);
  var runtime = selectedRuntimeChoice();
  var choice = runtime ? null : selectedModelChoice(choices);
  var spec = {
    workspace: value("chat-new-workspace") === "" ? 0 : Number(value("chat-new-workspace")),
    agent: value("chat-new-agent") || config.default_agent || undefined,
    model: choice ? choice.value : value("chat-new-model").trim(),
    permission_mode: value("chat-new-permission") || config.max_permission || undefined
  };
  if (runtime) {
    // The same request names the harness; the server checks it is installed, logged in,
    // allowed and able to honour the permission before anything starts.
    spec = { workspace: spec.workspace, runtime: runtime.row.runtime_id,
             model: runtime.model || undefined, permission_mode: spec.permission_mode };
  }
  if (!runtime && !choice && !spec.model) {
    // Sending no model would start the default one, which is not what "Other model" asked for.
    var missing = el("chat-new-error");
    if (missing) {
      missing.innerHTML = '<div class="notice err" role="alert" data-model-name="missing">Enter a model name, ' +
        "or pick one from the Model list. Nothing was started.</div>";
    }
    var name = el("chat-new-model");
    if (name) name.focus();
    return Promise.resolve();
  }
  button.disabled = true;
  var state = el("chat-new-state");
  if (state) state.textContent = "Opening a workspace and an environment…";
  var failure = el("chat-new-error");
  if (failure) failure.innerHTML = "";
  return api("/api/chat", { method: "POST", body: spec })
    .then(function (chat) {
      chatStore(CHAT_ID_KEY, chat.chat_id);
      if ((location.hash || "") !== "#/chat") return;
      return openChat(chat.chat_id, chat).then(focusComposer);
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      if (err.status === 401) { render(tokenRequiredPanel()); return; }
      var node = el("chat-new-state");
      if (err.code === "model_credential_missing") {
        // Refused before any session, lease or request: say what is missing and the ways out.
        if (node) node.textContent = "";
        var box = el("chat-new-error");
        if (box) box.innerHTML = modelCredentialNotice(err.message, []);
      } else if (/^(harness|role|workspace|config)\./.test(err.code || "")) {
        // A runtime the server would not start (logged out since the list loaded, ...).
        if (node) node.textContent = "";
        var refusal = el("chat-new-error");
        if (refusal) {
          refusal.innerHTML = '<div class="notice err" data-runtime-refusal="' + esc(err.code) + '">' +
            '<div class="notice-title">This runtime cannot start a chat now</div>' +
            '<div class="notice-body">' + esc(err.code) + ": " + esc(err.message) + "</div>" +
            '<div class="notice-body">See the <a href="#/runtimes">Runtimes</a> page. Nothing was started.</div></div>';
        }
        loadChatRuntimes(choices);
      } else if (err.code === "workspace_busy") {
        if (node) node.textContent = "";
        showWorkspaceBusy(spec.workspace, err);
      } else if (node) {
        node.textContent = "Could not start the chat — " + err.code + ": " + err.message;
      }
      var again = el("chat-new-start");
      if (again) again.disabled = false;
    });
}

/* The workspace is held. Say by which chat when it is one of ours, and offer it. */
function showWorkspaceBusy(index, err) {
  var workspace = ((STATE.config || {}).workspaces || []).filter(function (ws) { return ws.index === index; })[0];
  return api("/api/chat").catch(function () { return {}; }).then(function (payload) {
    var box = el("chat-new-error");
    if (!box) return;
    var holder = (payload.chats || []).filter(function (chat) { return workspace && chat.workspace === workspace.path; })[0];
    box.innerHTML = '<div class="notice err" role="alert" data-workspace-busy>' +
      '<div class="notice-title">That workspace is in use</div><div class="notice-body">' +
      (holder ? 'Chat <span class="mono">' + esc(holder.chat_id.slice(0, 8)) + "</span> is open in it. Resume that chat, " +
                "end it, or pick another workspace."
              : "Another chat, run or flow is editing it. Pick another workspace, or wait until it ends.") +
      '</div><div class="stat-sub">' + esc(err.code + ": " + err.message) + "</div>" +
      (holder ? '<div class="composer-row"><button type="button" class="btn" data-resume="' + esc(holder.chat_id) +
                '">Resume chat</button></div>' : "") + "</div>";
    wireResume(box);
  });
}

function newChatState(chatId, known) {
  return {
    id: chatId, info: known || null, offset: 0, poller: null,
    rows: [], seq: 0, renderedSeq: 0, liveHtml: null,
    approvals: [], settled: [], usedSettled: Object.create(null), seenAsks: Object.create(null),
    answering: Object.create(null), graceSeconds: null, timeoutSeconds: null,
    sources: [], pending: [], sourceErrors: [], sourcesOpen: false, lastEvent: null, childOpen: Object.create(null),
    sending: false, stopping: false, ending: false, fetchingUrl: false,
    uploads: Promise.resolve(), failures: 0, offline: null, mounted: false, turnFailed: null,
    // Turns, numbered by the user's messages: which ones the user expanded, and which
    // are known to be over (see chatTurnRunning).
    turnCount: 0, turnOpen: Object.create(null), turnDone: Object.create(null),
    // When each turn's message was recorded, the stops already drawn, the turn seen running.
    turnStart: Object.create(null), stopsShown: Object.create(null), sawRunning: null
  };
}

/* Mount a chat in the view. The chat being left (if another) is unmounted, not dropped: its
 * heartbeat continues while it has a turn running or an approval waiting. */
function openChat(chatId, known) {
  var chat = CHAT_OPEN[chatId] || null;
  var previous = STATE.chat;
  if (previous && previous !== chat) {
    unmountChat(previous);
    if (!previous.poller) delete CHAT_OPEN[previous.id];
  }
  if (!chat) {
    chat = newChatState(chatId, known);
    CHAT_OPEN[chatId] = chat;
  }
  STATE.chat = chat;
  chatStore(CHAT_ID_KEY, chatId);
  chat.mounted = true;
  chat.renderedSeq = 0;      // the shell is new, so every row it keeps is drawn again
  chat.liveHtml = null;
  render(chatShellHtml(chatId));
  // A task typed on the Start page waits for the first chat opened after it.
  var draft = chatStore(CHAT_DRAFT_KEY + chatId) || chatStore("garuda_chat_first");
  chatStore("garuda_chat_first", null);
  if (draft) chatStore(CHAT_DRAFT_KEY + chatId, draft);
  if (draft) el("chat-task").value = draft;
  wireChat();
  renderMessageCount();
  renderChatInfo();
  renderChatLog();
  renderApprovals();
  renderOffline();
  renderOtherChats();
  setChatNavCount();
  watchChat(chat);
  refreshSources();
  return Promise.resolve();
}

/* Start (or hurry) a chat's poll. One Poller per chat this tab has open, each its own
 * heartbeat, so an approval waiting in one chat is not reaped while the user works in another. */
function watchChat(chat) {
  if (!chat.poller) {
    chat.poller = new Poller(function () { return pollChat(chat); }, CHAT_POLL_MS, {
      hiddenInterval: CHAT_HIDDEN_MS,
      keepAliveHidden: function () { return chatNeedsHeartbeat(chat); }
    });
    chatSetIntervals(chat);
    chat.poller.start();
  } else {
    chatSetIntervals(chat);
    chat.poller.now();
  }
}

/* Stop watching a chat entirely: it ended, vanished, or has nothing left to keep alive. */
function unwatchChat(chat) {
  if (chat.poller) { chat.poller.stop(); chat.poller = null; }
  if (CHAT_OPEN[chat.id] === chat && STATE.chat !== chat) delete CHAT_OPEN[chat.id];
}

function chatShellHtml(chatId) {
  return (
    '<div class="chat-page">' +
    '<div class="page-head"><h1>Chat</h1>' +
    '<span class="meta" id="chat-meta">' + esc(chatId.slice(0, 8)) + "</span>" +
    '<a class="meta" id="chat-trace" href="#/runs">trace</a>' +
    '<button type="button" class="btn" id="chat-stop" hidden>Stop</button>' +
    '<button type="button" class="btn" id="chat-new">New chat</button>' +
    '<button type="button" class="btn" id="chat-close">End chat</button>' +
    "</div>" +
    '<div id="chat-others"></div>' +
    '<div class="notice err" id="chat-offline" role="status" hidden>' +
    '<div class="notice-title">Can\'t read this chat</div>' +
    '<div class="notice-body" id="chat-offline-body"></div>' +
    '<div class="composer-row"><button type="button" class="btn" id="chat-retry">Retry now</button>' +
    "</div></div>" +
    sourcesPanelHtml() +
    '<div class="card chat-thread"><div id="chat-log" class="chat-log" role="log" aria-live="off" aria-label="Conversation">' +
    '<div class="stat-sub" id="chat-empty">Nothing yet. Add sources above if you want the answer ' +
    "grounded in a document, then send a message.</div>" +
    '<div id="chat-rows" class="chat-rows"></div><div id="chat-live" class="chat-rows"></div>' +
    "</div></div>" +
    // An approval sits on the message box, which never leaves the screen (app.css .chat-dock):
    // above the thread it was out of sight exactly when someone had scrolled down to type.
    '<div class="chat-dock"><div id="approvals"></div>' +
    '<div class="card"><form id="chat-form" class="composer">' +
    '<textarea id="chat-task" rows="2" aria-label="Message to the agent" aria-describedby="chat-count" ' +
    'placeholder="Ask something. Enter sends, Shift+Enter for a new line."></textarea>' +
    '<div class="composer-row">' +
    '<button type="submit" class="btn btn-primary" id="chat-send">Send</button>' +
    '<span class="stat-sub" id="chat-state"></span>' +
    '<span class="stat-sub" id="chat-count" role="status"></span></div></form></div></div>' +
    // Read out, not shown: a waiting approval at once, a finished turn's reply when idle.
    '<div class="visually-hidden" id="chat-alert" role="alert"></div>' +
    '<div class="visually-hidden" id="chat-said" role="status"></div></div>'
  );
}

/* Take a chat out of the view. A chat that is running a turn, sending one, or waiting on an
 * approval keeps its heartbeat; anything else stops polling. Either way the chat itself stays
 * open on the server, and coming back resumes it. */
function unmountChat(chat) {
  if (!chat || !chat.mounted) return;
  chat.mounted = false;
  if (!chatNeedsHeartbeat(chat)) {
    if (chat.poller) { chat.poller.stop(); chat.poller = null; }
    if (STATE.chat !== chat) delete CHAT_OPEN[chat.id];
    return;
  }
  chatSetIntervals(chat);
  setChatNavCount();
  if (chat.approvals.length) {
    toast("Chat " + chat.id.slice(0, 8) + " is still waiting for your approval. It stays " +
          "parked while this tab is open; closing the tab denies it.");
  }
}

/* Called by the router on every navigation. */
function leaveChat() {
  if (STATE.chat) unmountChat(STATE.chat);
}

/* Show the New chat form from inside a chat, leaving the current one running. */
function showChatStart() {
  if (STATE.chat) {
    var chat = STATE.chat;
    unmountChat(chat);
    // Not the resume target any more unless something keeps it alive (then it is listed).
    if (!chat.poller) delete CHAT_OPEN[chat.id];
    STATE.chat = null;
    chatStore(CHAT_ID_KEY, null);
  }
  render('<div class="loading">Loading…</div>');
  return api("/api/chat")
    .then(function (payload) { renderChatStart({ chats: payload.chats || [] }); view().focus({ preventScroll: true }); })
    .catch(function (err) { if (isSuperseded(err)) return; renderChatStart({ chats: [] }); });
}

/* Every chat this tab watches. Ends with the tab: a closed tab still leads to denial. */
function stopChat() {
  Object.keys(CHAT_OPEN).forEach(function (id) {
    var chat = CHAT_OPEN[id];
    if (chat.poller) { chat.poller.stop(); chat.poller = null; }
  });
  CHAT_OPEN = {};
  STATE.chat = null;
  setChatNavCount();
}

function chatNeedsHeartbeat(chat) {
  return !!(chat && (chat.sending || chat.approvals.length || (chat.info && chat.info.busy)));
}

/* Poll comfortably faster than the server's grace window: this request *is* the heartbeat,
 * and missing it denies the user's own pending approval. */
function chatSetIntervals(chat) {
  if (!chat || !chat.poller) return;
  var grace = typeof chat.graceSeconds === "number" ? chat.graceSeconds * 1000 : null;
  var visible = chat.mounted ? CHAT_POLL_MS : CHAT_BACKGROUND_MS;
  var hidden = CHAT_HIDDEN_MS;
  if (grace !== null) {
    visible = Math.max(400, Math.min(visible, grace / 4));
    hidden = Math.max(500, Math.min(hidden, grace / 6));
  }
  if (chat.failures) {
    var backoff = Math.min(CHAT_BACKOFF_MAX_MS, CHAT_POLL_MS * Math.pow(2, chat.failures));
    visible = Math.max(visible, backoff);
    hidden = Math.max(hidden, backoff);
  }
  chat.poller.interval = visible;
  chat.poller.hiddenInterval = hidden;
}

function chatPollNow(chat) {
  chat = chat || STATE.chat;
  if (chat && chat.poller) chat.poller.now();
}

// Back from an outage: every open chat polls at once instead of waiting out its backoff.
onReconnect(function () {
  Object.keys(CHAT_OPEN).forEach(function (id) { chatPollNow(CHAT_OPEN[id]); });
});

/* Chats this tab keeps alive that are not on screen, with an approval waiting. */
function waitingChats() {
  return Object.keys(CHAT_OPEN).map(function (id) { return CHAT_OPEN[id]; })
    .filter(function (chat) { return !chat.mounted && chat.approvals.length; });
}

function setChatNavCount() {
  var link = el("nav-chat");
  if (!link) return;
  var badge = el("nav-chat-count");
  var count = waitingChats().reduce(function (sum, chat) { return sum + chat.approvals.length; }, 0);
  if (!badge) {
    if (!count) return;
    badge = document.createElement("span");
    badge.className = "nav-count";
    badge.id = "nav-chat-count";
    link.appendChild(badge);
  }
  // Chat's link shows only inside Start; the approvals button carries the count everywhere.
  if (badge.textContent !== String(count)) refreshInboxBadge();
  badge.textContent = String(count);
  badge.hidden = count === 0;
  startWaitingPaint(count);  // Start shows it too (views_start.js)
  badge.title = count + " chat approval" + (count === 1 ? "" : "s") + " waiting";
}

/* Other chats waiting for an answer, each a link back: a strip above the current chat, and a
 * marker on the New chat page's list of open chats. Redrawn only when its markup changes. */
function renderOtherChats() {
  var node = el("chat-others");
  if (node) {
    var html = waitingChats().map(function (chat) {
      var tools = chat.approvals.map(function (ask) { return ask.tool_name || "a tool call"; });
      return '<div class="notice approval chat-other" data-chat="' + esc(chat.id) + '">' +
        '<div class="notice-title">Chat <span class="mono">' + esc(chat.id.slice(0, 8)) +
        "</span> is waiting for your approval</div>" +
        '<div class="composer-row"><span class="stat-sub">' + esc(tools.join(", ")) + "</span>" +
        '<button type="button" class="btn btn-primary" data-switch="' + esc(chat.id) + '">' +
        "Go to it</button></div></div>";
    }).join("");
    if (node._drawn !== html) {
      node._drawn = html;
      node.innerHTML = html;
      node.querySelectorAll("[data-switch]").forEach(function (button) {
        button.addEventListener("click", function () { openChat(button.getAttribute("data-switch"), null); focusComposer(); });
      });
    }
  }
  view().querySelectorAll("[data-waiting-for]").forEach(function (flag) {
    var chat = CHAT_OPEN[flag.getAttribute("data-waiting-for")];
    if (chat) flag.hidden = !chat.approvals.length;
  });
}
/* --- sources -------------------------------------------------------------- */

function sourcesPanelHtml() {
  return (
    // Closed until opened, so the thread and the message box get the screen.
    '<details class="card sources" id="sources"' + (STATE.chat && STATE.chat.sourcesOpen ? " open" : "") + ">" +
    '<summary><h2>Sources</h2> <span class="meta" id="sources-meta"></span></summary>' +
    '<div class="stat-sub">Files land in the agent\'s workspace and the next message tells it ' +
    "to read them. It uses its own file tools, so it can re-read and quote them — nothing is " +
    "pasted into the prompt.</div>" +
    '<div class="composer-row">' +
    '<button type="button" class="btn" id="src-add-files">Add files</button>' +
    '<input type="file" id="src-file" multiple hidden>' +
    '<input type="url" id="src-url" aria-label="Address of a page to add as a source" ' +
    'placeholder="https://… fetch a page as a source">' +
    '<button type="button" class="btn" id="src-add-url">Fetch</button>' +
    "</div>" +
    '<div id="sources-errors" role="alert"></div>' +
    '<div id="sources-list"></div></details>'
  );
}

function refreshSources() {
  var chat = STATE.chat;
  if (!chat || chat.ending) return Promise.resolve();
  chat.sourcesLoad = api("/api/chat/" + encodeURIComponent(chat.id) + "/sources")
    .then(function (payload) {
      if (STATE.chat !== chat) return;
      chat.sources = payload.sources || [];
      chat.pending = payload.pending || [];
      renderSources();
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      // Not worth a banner, but not silence either: a stale list reads as the truth.
      var meta = el("sources-meta");
      if (meta && STATE.chat === chat) meta.textContent = "could not refresh the list — " + err.message;
    });
  return chat.sourcesLoad;
}

function renderSources() {
  var chat = STATE.chat;
  var list = el("sources-list");
  var meta = el("sources-meta");
  if (!list || !chat) return;
  renderSourceErrors();
  if (!chat.sources.length) {
    list.innerHTML = '<div class="stat-sub">No sources yet.</div>';
    if (meta) meta.textContent = "none";
    return;
  }
  var pending = {};
  chat.pending.forEach(function (path) { pending[path] = 1; });
  if (meta) {
    meta.textContent = chat.sources.length + " · " +
      (chat.pending.length
        ? chat.pending.length + " not yet sent to the agent"
        : "all sent");
  }
  list.innerHTML = chat.sources.map(function (source) {
    return (
      '<div class="source">' +
      '<span class="fchip f-' + (source.kind === "url" ? "net" : "read") + '">' +
      (source.kind === "url" ? "⇅" : "◇") + "</span>" +
      '<span class="mono">' + esc(source.path) + "</span>" +
      '<span class="meta">' + esc(fmt.bytes(source.bytes)) + "</span>" +
      (source.reader ? '<span class="meta">' + esc(source.reader) + "</span>" : "") +
      (source.origin
        ? '<span class="meta source-origin">' + esc(fmt.truncate(source.origin, 60)) + "</span>"
        : "") +
      (pending[source.path]
        ? '<span class="flag flag-warn">queued for next message</span>'
        : '<span class="flag">sent</span>') +
      "</div>"
    );
  }).join("");
}

/* A source that was not added stays named here until the next try: a toast is replaced by the
 * next file's, and the user was left believing the agent had it. */
function sourceFailed(chat, name, why) {
  chat.sourceErrors.push(name + ": " + why);
  if (STATE.chat === chat && chat.mounted) renderSourceErrors();
  else toast(name + " was not added: " + why);
}

function renderSourceErrors() {
  var chat = STATE.chat;
  var box = el("sources-errors");
  if (!box || !chat) return;
  var html = chat.sourceErrors.length
    ? '<div class="notice err"><div class="notice-title">Not added</div>' + chat.sourceErrors.map(function (text) {
        return '<div class="notice-body">' + esc(text) + "</div>";
      }).join("") + "</div>"
    : "";
  if (box._drawn === html) return;
  box._drawn = html;
  box.innerHTML = html;
}

function wireChat() {
  // toggle does not bubble. Capture expansion before a polling render replaces it.
  el("chat-log").addEventListener("toggle", function (event) {
    var target = event.target;
    if (STATE.chat && target.classList.contains("chat-child-preview") && target.isConnected) {
      STATE.chat.childOpen[target.dataset.source] = target.open;
    }
    // A turn's activity row: kept per turn for as long as the page has this chat open.
    if (STATE.chat && target.classList.contains("chat-activity")) {
      STATE.chat.turnOpen[target.dataset.turn] = target.open;
    }
  }, true);
  el("chat-log").addEventListener("click", function (event) {
    var button = event.target.closest("[data-show-all]");
    if (button && STATE.chat) toggleChatRow(STATE.chat, button.closest(".chat-row"));
  });
  el("sources").addEventListener("toggle", function () {
    if (STATE.chat && this.isConnected) STATE.chat.sourcesOpen = this.open;
  });
  el("chat-form").addEventListener("submit", function (event) {
    event.preventDefault();
    sendChatTurn();
  });
  el("chat-close").addEventListener("click", endChat);
  el("chat-new").addEventListener("click", showChatStart);
  el("chat-stop").addEventListener("click", stopChatTurn);
  el("chat-retry").addEventListener("click", function () {
    var body = el("chat-offline-body");
    if (body) body.textContent = "Retrying…";
    // While the dashboard is unreachable the app's one probe asks for everyone (core.js);
    // its answer polls every open chat (below).
    if (CONNECTION.down) { probeConnection(); return; }
    chatPollNow();
  });
  var box = el("chat-task");
  // Enter sends (Cmd/Ctrl+Enter too); Shift+Enter is a new line. Enter that commits an IME
  // composition (Japanese, Chinese, …) is the input method's, not a send. An empty box and a
  // send already in flight are refused by sendChatTurn itself.
  box.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.shiftKey || event.altKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    sendChatTurn();
  });
  // Kept per chat, so leaving for another page and coming back does not lose what was typed.
  box.addEventListener("input", function () {
    if (STATE.chat) chatStore(CHAT_DRAFT_KEY + STATE.chat.id, box.value || null);
    renderMessageCount();
  });
  el("src-add-files").addEventListener("click", function () { el("src-file").click(); });
  el("src-file").addEventListener("change", function () {
    uploadFiles(this.files);
    this.value = "";   // so choosing the same file twice fires `change` twice
  });
  el("src-add-url").addEventListener("click", addUrlSource);
  el("src-url").addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); addUrlSource(); }
  });
}

/* Uploads go one at a time, sequentially — including across two picks in a row, which is why
 * the chain lives on the chat rather than in this call. Concurrently would also let two
 * requests race for the same `grounding/<name>` — the server suffixes on collision, so the
 * result would be correct but the names would depend on arrival order, which is a confusing
 * thing to explain to someone who dropped in five files. */
function uploadFiles(files) {
  var chat = STATE.chat;
  var list = Array.prototype.slice.call(files || []);
  if (!list.length || !chat) return;
  chat.sourceErrors = [];
  renderSourceErrors();
  list.forEach(function (file) {
    chat.uploads = chat.uploads.then(function () { return uploadOne(chat, file); });
  });
  chat.uploads = chat.uploads.then(function () {
    if (STATE.chat === chat) return refreshSources();
  });
}

function uploadOne(chat, file) {
  if (file.size > MAX_UPLOAD_BYTES) {
    sourceFailed(chat, file.name, "it is " + fmt.bytes(file.size) + ", over the " +
                 fmt.bytes(MAX_UPLOAD_BYTES) + " limit.");
    return Promise.resolve();
  }
  if (!file.size) {
    sourceFailed(chat, file.name, "the file is empty.");
    return Promise.resolve();
  }
  toast("Uploading " + file.name + "…");
  return readAsBase64(file)
    .then(function (b64) {
      return api("/api/chat/" + encodeURIComponent(chat.id) + "/sources", {
        method: "POST",
        body: { kind: "file", name: file.name, content_b64: b64 }
      });
    })
    .then(function (payload) {
      toast("Added " + payload.source.path);
    })
    .catch(function (err) { if (isSuperseded(err)) return; sourceFailed(chat, file.name, err.message); });
}

/* FileReader, and its base64 taken off the data URL. Reading as an ArrayBuffer and encoding
 * by hand would mean a chunked loop over a typed array to avoid blowing the argument limit in
 * String.fromCharCode — the browser already has a correct implementation. */
function readAsBase64(file) {
  return new Promise(function (resolve, reject) {
    var reader = new FileReader();
    reader.onload = function () {
      var result = String(reader.result || "");
      var comma = result.indexOf(",");
      resolve(comma === -1 ? "" : result.slice(comma + 1));
    };
    reader.onerror = function () { reject(new Error("could not be read")); };
    reader.readAsDataURL(file);
  });
}

function addUrlSource() {
  var chat = STATE.chat;
  var box = el("src-url");
  if (!chat || !box || chat.fetchingUrl) return;
  var url = (box.value || "").trim();
  if (!url) return;
  chat.fetchingUrl = true;
  chat.sourceErrors = [];
  renderSourceErrors();
  var button = el("src-add-url");
  if (button) button.disabled = true;
  toast("Fetching " + url + "…");
  api("/api/chat/" + encodeURIComponent(chat.id) + "/sources", {
    method: "POST", body: { kind: "url", url: url }
  })
    .then(function (payload) {
      var current = el("src-url");
      if (current && STATE.chat === chat && current.value.trim() === url) current.value = "";
      toast("Saved as " + payload.source.path);
      return refreshSources();
    })
    .catch(function (err) { if (isSuperseded(err)) return; sourceFailed(chat, url, err.message); })
    .then(function () {
      chat.fetchingUrl = false;
      var again = el("src-add-url");
      if (again && STATE.chat === chat) again.disabled = false;
    });
}

/* --- turns ---------------------------------------------------------------- */

/* Characters as the server counts them (code points, not UTF-16 units). */
function messageLength(text) {
  return text.length <= CHAT_MESSAGE_CHARS ? text.length : Array.from(text).length;
}

/* Quiet until the limit is near; past it, says what to do and Send does nothing. */
function renderMessageCount() {
  var box = el("chat-task"), node = el("chat-count");
  if (!box || !node) return;
  var length = messageLength((box.value || "").trim());
  var over = length > CHAT_MESSAGE_CHARS;
  var limit = CHAT_MESSAGE_CHARS.toLocaleString("en-US");
  var text = over
    ? "Too long to send: " + length.toLocaleString("en-US") + " of " + limit + " characters. Shorten the message, or add the long text as a source file."
    : length > CHAT_MESSAGE_CHARS * 0.9 ? length.toLocaleString("en-US") + " of " + limit + " characters" : "";
  if (node.textContent !== text) node.textContent = text;
  node.classList.toggle("over", over);
  box.setAttribute("aria-invalid", String(over));
}

function sendChatTurn() {
  var chat = STATE.chat;
  var box = el("chat-task");
  if (!chat || !box || chat.sending || chat.ending) return;
  var task = (box.value || "").trim();
  if (!task) return;
  if (messageLength(task) > CHAT_MESSAGE_CHARS) { renderMessageCount(); return; }
  chat.sending = true;
  var send = el("chat-send");
  if (send) send.disabled = true;
  api("/api/chat/" + encodeURIComponent(chat.id) + "/turn",
      { method: "POST", body: { task: task } })
    .then(function () {
      // Only clear what was sent: text typed while the request was in flight stays.
      var current = el("chat-task");
      if (current && STATE.chat === chat && current.value.trim() === task) {
        current.value = "";
        chatStore(CHAT_DRAFT_KEY + chat.id, null);
        renderMessageCount();
      } else if (!current) {
        if ((chatStore(CHAT_DRAFT_KEY + chat.id) || "").trim() === task) {
          chatStore(CHAT_DRAFT_KEY + chat.id, null);
        }
      }
      // Deliberately NOT echoed here: the harness records the turn as a `user_message` event
      // and the tail delivers it a moment later. And not polled directly either: a second
      // poll racing the poller's own read the same offset and appended every event twice.
      chatPollNow();
      return refreshSources();
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      if (err.status === 404) { chatGone(chat); return; }
      if (err.status === 401) { stopChat(); render(tokenRequiredPanel()); return; }
      // A harness chat whose next session would not start says why (logged out since,
      // model no longer allowed, workspace taken by a flow): the same typed codes as a start.
      toast(err.code === "turn_in_flight"
        ? "Still working on the previous turn — stop it or wait for it to finish."
        : "Not sent — " + err.code + ": " + err.message);
    })
    .then(function () {
      chat.sending = false;
      var again = el("chat-send");
      if (again && STATE.chat === chat) again.disabled = false;
    });
}

function stopChatTurn() {
  var chat = STATE.chat;
  if (!chat || chat.stopping) return;
  chat.stopping = true;
  var button = el("chat-stop");
  if (button) button.disabled = true;
  api("/api/chat/" + encodeURIComponent(chat.id) + "/stop", { method: "POST" })
    .then(function (payload) {
      toast(payload.stopped ? "Stopping the current turn…" : "Nothing was running.");
      chatPollNow();
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      if (err.status === 404) { chatGone(chat); return; }
      toast("Could not stop — " + err.code + ": " + err.message);
    })
    .then(function () {
      chat.stopping = false;
      var again = el("chat-stop");
      if (again && STATE.chat === chat) again.disabled = false;
    });
}

/* One poll carries the chat state, the new events and the approvals, applied together once
 * all three have arrived, so nothing renders out of order: an approval card cannot appear
 * before the tool call that caused it, and a denial row is labelled from the broker's record
 * of who settled it — which the broker writes before the event exists. */
function pollChat(chat) {
  if (!chat || CHAT_OPEN[chat.id] !== chat) return Promise.resolve();
  var info, tail;
  // {keep: true}: this poll is the heartbeat and outlives the page that started it, so a
  // navigation should not abort it mid-request (it would only be retried next tick).
  var keep = { keep: true };
  return api("/api/chat/" + encodeURIComponent(chat.id), keep)
    .then(function (payload) {
      info = payload;
      // A harness chat's messages are kept only by the open chat, not in the run's log.
      if (info.runtime) {
        return api("/api/chat/" + encodeURIComponent(chat.id) + "/transcript?offset=" + chat.offset, keep);
      }
      return api("/api/runs/" + encodeURIComponent(info.session_id) +
                 "/tail?offset=" + chat.offset, keep);
    })
    .then(function (payload) {
      tail = payload;
      // Polling /api/approvals is what refreshes the heartbeat, so it happens every tick
      // whether or not anything is pending.
      return api("/api/approvals?owner=" + encodeURIComponent(chat.id), keep);
    })
    .then(function (approvals) {
      if (CHAT_OPEN[chat.id] !== chat) return;
      var wasOffline = chat.failures > 0;
      chat.failures = 0;
      chat.offline = null;
      chat.info = info;
      if (typeof approvals.grace_seconds === "number") chat.graceSeconds = approvals.grace_seconds;
      if (typeof approvals.timeout_seconds === "number") chat.timeoutSeconds = approvals.timeout_seconds;
      chat.settled = approvals.settled || [];
      if (tail.truncated) {
        chat.offset = 0; chat.rows = []; chat.renderedSeq = 0;
        chat.turnCount = 0; chat.turnDone = Object.create(null);
        chat.turnStart = Object.create(null); chat.stopsShown = Object.create(null);
        chat.usedSettled = Object.create(null);
        var rows = el("chat-rows");
        if (rows) rows.innerHTML = "";
      } else {
        chat.offset = tail.offset;
        (tail.events || []).forEach(function (event) { ingestChatEvent(chat, event); });
      }
      noteStoppedTurns(chat);
      chat.approvals = approvals.approvals || [];
      noticeNewAsks(chat);
      chatSetIntervals(chat);
      if (chat.mounted && STATE.chat === chat) {
        renderChatInfo();
        renderChatLog();
        renderApprovals();
        if (wasOffline) renderOffline();
      } else if (!chatNeedsHeartbeat(chat)) {
        // Off-screen and nothing left to keep alive: stop. Coming back resumes from here.
        unwatchChat(chat);
      }
      setChatNavCount();
      renderOtherChats();
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      if (CHAT_OPEN[chat.id] !== chat) return;
      if (err.status === 401) { stopChat(); render(tokenRequiredPanel()); return; }
      if (err.status === 404 && info === undefined) { chatGone(chat); return; }
      // Unreachable or failing: say so instead of leaving "working… turn N" on screen, and
      // back off rather than hammering a dashboard that is down.
      chat.failures += 1;
      chat.offline = { status: err.status || null, code: err.code, message: err.message };
      chatSetIntervals(chat);
      if (STATE.chat === chat) renderOffline();
    });
}

function noticeNewAsks(chat) {
  chat.approvals.forEach(function (ask) {
    if (chat.seenAsks[ask.ask_id]) return;
    chat.seenAsks[ask.ask_id] = 1;
    if (!chat.mounted) {
      toast("Chat " + chat.id.slice(0, 8) + " needs your approval for " +
            (ask.tool_name || "a tool call") + ".");
    }
  });
}

/* The server no longer has this chat. Say so; never open a replacement silently. */
function chatGone(chat) {
  if (CHAT_OPEN[chat.id] !== chat) return;
  var current = STATE.chat === chat;
  var mounted = current && chat.mounted;
  if (current) STATE.chat = null;
  unwatchChat(chat);
  delete CHAT_OPEN[chat.id];
  setChatNavCount();
  renderOtherChats();
  chatStore(CHAT_DRAFT_KEY + chat.id, null);
  // Off-screen, it is kept so the next visit to the Chat page can say the chat is gone; on
  // screen, it is said right now.
  if (current) chatStore(CHAT_ID_KEY, mounted ? null : chat.id);
  if (mounted && (location.hash || "") === "#/chat") {
    api("/api/chat")
      .then(function (payload) { renderChatStart({ gone: chat.id, chats: payload.chats || [] }); })
      .catch(function (err) { if (isSuperseded(err)) return; renderChatStart({ gone: chat.id, chats: [] }); });
  } else {
    toast("Your chat " + chat.id.slice(0, 8) + " is no longer open on the server.");
  }
}

function renderOffline() {
  var chat = STATE.chat;
  var node = el("chat-offline");
  if (!node || !chat) return;
  if (!chat.offline) { node.hidden = true; return; }
  // No answer at all is the app-wide banner's to say (core.js), with the one Retry; this card is
  // for a dashboard that answers, but with an error for this chat.
  node.hidden = !chat.offline.status;
  if (chat.offline.status) {
    var wait = chat.poller ? Math.round(chat.poller.interval / 100) / 10 : null;
    el("chat-offline-body").textContent = "The dashboard answered " + chat.offline.status + " (" + chat.offline.code + "): " +
      String(chat.offline.message).replace(/[.\s]+$/, "") + ". What is shown below may be out of date. " +
      (wait !== null ? "Retrying in " + wait + "s; " : "") + "this clears by itself.";
  }
  var state = el("chat-state");
  if (state) {
    state.textContent = "status unknown — the dashboard is not answering";
    state.classList.remove("waiting");
  }
}

function renderChatInfo() {
  var chat = STATE.chat;
  var info = chat && chat.info;
  if (!info || !info.session_id) return;
  var state = el("chat-state");
  // A failed turn is over: not "working…", and not a plain turn count either.
  var waiting = chatWaiting(chat);
  var text = waiting ? "waiting for your approval · turn " + info.turns : info.busy
    ? "working… turn " + info.turns
    : info.turns + (info.turns === 1 ? " turn" : " turns") + (chat.turnFailed ? " · the last turn failed" : "") + " · " +
      (info.runtime ? info.agent + " / " + (info.model_id || "harness default") + " · " : "") +
      info.permission_mode + " · " + info.workspace;
  // Only on change: rewriting text nodes every tick clears a selection inside them.
  if (state && state.textContent !== text) state.textContent = text;
  if (state) state.classList.toggle("waiting", waiting);
  var stop = el("chat-stop");
  if (stop && stop.hidden !== !info.busy) stop.hidden = !info.busy;
  var trace = el("chat-trace");
  var href = "#/runs/" + info.session_id;
  if (trace && trace.getAttribute("href") !== href) trace.setAttribute("href", href);
}

/* The agent is parked on an approval: it is not working, it is waiting for the user. */
function chatWaiting(chat) {
  return !!(chat.info && chat.info.busy && chat.approvals.length);
}

/* A stopped turn records nothing in the log, so its last text read as a finished answer. The
 * server keeps when each stop landed (`stopped`) and which calls were withdrawn with it; the
 * line goes into the turn that was running then. */
function noteStoppedTurns(chat) {
  ((chat.info && chat.info.stopped) || []).forEach(function (stop) {
    if (chat.stopsShown[stop.at]) return;
    var turn = 0;
    for (var n = 1; n <= chat.turnCount; n++) if (chat.turnStart[n] <= stop.at) turn = n;
    if (!turn) return;
    chat.stopsShown[stop.at] = 1;
    var calls = stop.withdrawn || [];
    appendChatRow(chat, "stopped", (stop.by_user ? "Stopped by you" : "Stopped") + " before the turn finished." +
      (calls.length ? " Waiting for your approval and never run: " + calls.join(", ") + "." : ""));
    chat.rows[chat.rows.length - 1].turn = turn;
  });
}

function ingestChatEvent(chat, event) {
  var payload = event.payload || {};
  chat.lastEvent = event.timestamp;
  if (event.type === "model_response") {
    // A reply that only calls tools often carries whitespace as its text (a local
    // model's "\n\n" after its thinking): that is no message, so it gets no bubble.
    // The event keeps it verbatim; only the transcript row is skipped or trimmed.
    var thinking = chatProse(payload.reasoning);
    var answer = chatProse(payload.content);
    if (thinking) appendChatRow(chat, "thinking", thinking);
    if (answer) appendChatRow(chat, "agent", answer);
  } else if (event.type === "tool_call") {
    appendChatRow(chat, "tool", payload.name + " " + JSON.stringify(payload.arguments || {}),
                  false, payload.name);
  } else if (event.type === "tool_result") {
    appendChatRow(chat, "result", String(payload.content || ""), payload.is_error);
  } else if (event.type === "permission_ask" && payload.approved === false) {
    appendChatRow(chat, "denied", (payload.name || "a tool") + " — " + denialText(chat, payload, event.timestamp));
  } else if (event.type === "user_message" && payload.content) {
    if (!payload.subagent) {
      chat.turnFailed = null;
      chat.turnCount += 1;
      chat.turnStart[chat.turnCount] = event.timestamp;
    }
    var sent = payload.subagent ? null : splitAnnouncement(payload.content);
    appendChatRow(chat, payload.subagent ? "subagent" : "you", sent ? sent.message : payload.content);
    if (sent) chat.rows[chat.rows.length - 1].added = sent;
  } else if (event.type === "model_call_failed" && payload.accounting !== "auxiliary") {
    // The turn's own model call raised: without this row a failed turn showed nothing at all.
    // (An auxiliary call — a summary, a reminder — failing does not end the turn.)
    var why = chatFailureText(payload.stream_error || payload.error || payload.detail);
    if (payload.outcome === "interrupted") {
      appendChatRow(chat, "system", "model call interrupted" + (why ? " — " + why : ""));
    } else {
      chat.turnFailed = why || "the model call failed";
      appendChatRow(chat, "error", "The model call failed" + (why ? ": " + why : " (no reason was recorded)") +
                    ". Nothing was answered; the trace has the full record.", true);
    }
  } else if (event.type === "chat_note" && payload.text) {
    appendChatRow(chat, "system", payload.text);
  } else if (event.type === "environment_unavailable") {
    chat.turnFailed = "the workspace became unavailable";
    appendChatRow(chat, "error", "The workspace became unavailable" +
                  (payload.reason ? ": " + chatFailureText(payload.reason) : "") + ". The turn stopped.", true);
  } else if (event.type === "session_end") {
    // A failure already shown above is not shown twice; one the log names only here is.
    if (payload.success === false && payload.reason && payload.reason !== "cancelled" && !chat.turnFailed) {
      chat.turnFailed = String(payload.reason);
      appendChatRow(chat, "error", "Stopped: " + payload.reason +
                    (payload.error ? " — " + chatFailureText(payload.error) : ""), true);
    } else {
      appendChatRow(chat, "system", "turn ended · " + (payload.reason || (payload.success === false ? "failed" : "done")));
    }
  }
  if (chat.rows.length > CHAT_MAX_ROWS) chat.rows = chat.rows.slice(-CHAT_MAX_ROWS);
}

/* Model text as a transcript shows it: leading blank lines and trailing whitespace
 * dropped (a first line's own indentation kept), so whitespace alone is "". */
function chatProse(value) {
  return String(value || "").replace(/^(?:[ \t]*\r?\n)+/, "").replace(/\s+$/, "");
}

/* One short line, credentials removed: a provider's error text is its own. */
function chatFailureText(value) {
  return value ? shortErrorText(value, 240) : "";
}

/* The engine words every refused ask as "User denied: <action>", whoever refused it, so the
 * words are not evidence. The broker's record of the settled ask is. */
var USER_DENIED_PREFIX = "User denied: ";

/* Who refused this call. The record is found by the call's own id; the command alone is used
 * only when one side has no id, because the same command is often asked again. A record settled
 * after this row, or withdrawn by a stop (which leaves no row), belongs to another ask. Records
 * that disagree leave the reason unknown: a wrong one is worse than none. */
function denialText(chat, payload, at) {
  var reason = String(payload.reason || "");
  if (reason.indexOf(USER_DENIED_PREFIX) !== 0) return reason || "denied";
  var action = reason.slice(USER_DENIED_PREFIX.length);
  var open = chat.settled.filter(function (item) {
    return !item.approved && item.decided_by !== "cancelled" && !chat.usedSettled[item.ask_id] &&
      !(at && item.settled_at && item.settled_at > at);
  });
  var found = open.filter(function (item) { return payload.id && item.tool_call_id === payload.id; });
  if (!found.length) {
    found = open.filter(function (item) { return !(payload.id && item.tool_call_id) && item.action === action; });
  }
  if (found.length && found.every(function (item) { return item.summary === found[0].summary; })) {
    chat.usedSettled[found[0].ask_id] = 1;
    return found[0].summary;
  }
  return "denied (who decided is unknown: the dashboard has no " + (found.length ? "single " : "") + "record of this ask)";
}

/* The server puts a note about newly added sources before the message (grounding.announce).
 * The model received it; the user did not type it. {message, note, files}, or null. */
var CHAT_ANNOUNCEMENT = new RegExp("^(I have added (?:this file|these files) to your workspace as source material\\. " +
  "Read (?:it|them) before answering, and ground your answer in (?:its|their) contents rather than on prior knowledge:\\n" +
  "(?:- [^\\n]+\\n)+)\\n");

function splitAnnouncement(content) {
  var match = String(content).match(CHAT_ANNOUNCEMENT);
  if (!match) return null;
  var files = match[1].split("\n").slice(1, -1).map(function (line) {
    return line.slice(2).replace(/ \(\d[\d.]* [KM]?B\)(?: — .*)?$/, "");
  });
  return { message: String(content).slice(match[0].length), note: match[1].trim(), files: files };
}

function appendChatRow(chat, kind, text, isError, toolName) {
  chat.seq += 1;
  chat.rows.push({
    seq: chat.seq, kind: kind, text: String(text), error: !!isError,
    family: toolName ? toolFamily(toolName) : null, turn: chat.turnCount
  });
}

function chatRowHtml(row) {
  return (
    '<div class="chat-row chat-' + row.kind + (row.family ? " f-" + row.family : "") +
    '" data-seq="' + row.seq + '">' +
    '<span class="chat-who">' + esc(row.kind) + '</span><div class="chat-cell">' + chatCellHtml(row) + "</div></div>"
  );
}

/* A row's text, whole or cut behind "Show all". The agent's answer is drawn as Markdown
 * (chatMarkdown); tool output, arguments and everything else stay verbatim. */
function chatCellHtml(row) {
  var limit = row.kind === "agent" ? CHAT_ANSWER_CHARS : CHAT_ROW_CHARS;
  var long = row.text.length > limit;
  var text = long && !row.expanded ? row.text.slice(0, limit).replace(/[\ud800-\udbff]$/, "") + "…" : row.text;
  return (row.kind === "agent" ? '<div class="chat-md">' + chatMarkdown(text) + "</div>"
    : "<pre" + (row.error ? ' class="out-err"' : "") + ">" + esc(text) + "</pre>") +
    (long ? '<button type="button" class="btn btn-small" data-show-all aria-expanded="' + !!row.expanded + '">' +
      (row.expanded ? "Show less" : "Show all " + row.text.length.toLocaleString("en-US") + " characters") + "</button>" : "") +
    (row.added ? '<details class="chat-added"><summary>Added with this message: ' + esc(row.added.files.join(", ")) +
      '</summary><div class="stat-sub">Garuda put this before your message, for the agent:</div><pre>' +
      esc(row.added.note) + "</pre></details>" : "");
}

function toggleChatRow(chat, node) {
  var row = chat.rows.filter(function (r) { return String(r.seq) === node.getAttribute("data-seq"); })[0];
  if (!row) return;
  row.expanded = !row.expanded;
  var cell = node.querySelector(".chat-cell");
  cell.innerHTML = chatCellHtml(row);
  cell.querySelector("[data-show-all]").focus({ preventScroll: true });
  if (!row.expanded) node.scrollIntoView({ block: "nearest" });
}

/* --- Markdown in a reply ----------------------------------------------------
 * A reply is untrusted text. This draws the few forms models use (fenced code, lists, headings,
 * rules, bold, inline code, http(s) links) and leaves everything else as typed. Every piece of
 * the reply goes through esc() at the point it is emitted; the tags are only the literals
 * below, so there is no raw HTML, no image and no other attribute to reach. */

var MD_FENCE = /^([ \t]*)(`{3,}|~{3,})[ \t]*([^`]*)$/;
var MD_ITEM = /^([ \t]*)(?:([-*+])|(\d{1,9})[.)])[ \t]+(\S.*)$/;
var MD_HEADING = /^ {0,3}(#{1,6})[ \t]+(.+?)[ \t#]*$/;
var MD_RULE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
var MD_MAX_DEPTH = 6;

/* `noLinks`: a link stays the text it was written as. */
function chatMarkdown(text, noLinks) {
  return mdBlocks(String(text).split(/\r?\n/), 0, !!noLinks);
}

/* --- an agent's text on a page ------------------------------------------------
 * Drawn as Markdown, with a button to the text as it was written: the exact words are the
 * record. The choice is the reader's, for every such text, and is kept (initAgentText). */

/* Garuda's own block marks (`<garuda-artifact type="summary">`) are for its parser. A line
 * that is only a mark is dropped, except inside a code block. */
function withoutArtifactMarks(text) {
  var fence = null;
  return String(text).split(/\r?\n/).filter(function (line) {
    var mark = line.match(MD_FENCE);
    if (mark && !fence) fence = mark[2];
    else if (fence && line.trim().length >= fence.length && line.trim() === fence[0].repeat(line.trim().length)) fence = null;
    return !!fence || !/^\s*<\/?garuda-artifact(?:\s[^<>]*)?>\s*$/.test(line);
  }).join("\n");
}

/* `label` and `key` make it a scrollable region the keyboard reaches; `noLinks` as above. */
function agentTextHtml(text, options) {
  var o = options || {}, plain = withoutArtifactMarks(text), drawn = chatMarkdown(plain, o.noLinks);
  // Nothing to choose between when formatting changes nothing.
  var same = plain === String(text) && !/<(?!\/?p>)/.test(drawn);
  return '<div class="agent-text' + (o.cls ? " " + o.cls : "") + '"' + (o.key ? ' data-key="' + esc(o.key) + '"' : "") +
    (o.label ? ' tabindex="0" role="region" aria-label="' + esc(o.label) + '"' : "") + ">" +
    '<div class="chat-md text-formatted">' + drawn + "</div>" + (same ? "" : '<pre class="text-original">' + esc(text) + "</pre>") + "</div>" +
    (same ? "" : '<button type="button" class="btn btn-small btn-quiet text-toggle" data-text-toggle' + (o.key ? ' data-key="' + esc(o.key) + '-toggle"' : "") + ">" +
      '<span class="text-formatted">Show original text</span><span class="text-original">Show formatted text</span></button>');
}

function initAgentText() {
  var root = document.documentElement;
  if (localStorage.getItem("garuda_text") === "original") root.setAttribute("data-text", "original");
  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("[data-text-toggle]");
    if (!button) return;
    var at = button.getBoundingClientRect().top, original = root.getAttribute("data-text") !== "original";
    if (original) root.setAttribute("data-text", "original"); else root.removeAttribute("data-text");
    localStorage.setItem("garuda_text", original ? "original" : "formatted");
    // Every text on the page changed its height: the button stays under the pointer.
    window.scrollBy(0, button.getBoundingClientRect().top - at);
  });
}

function mdIndent(line) { return line.match(/^[ \t]*/)[0].length; }

/* Index of the line after the fence opened at `start`; an unclosed one runs to the end. */
function mdFenceEnd(lines, start, mark) {
  for (var i = start + 1; i < lines.length; i++) {
    var line = lines[i].trim();
    if (line.length >= mark.length && line === mark[0].repeat(line.length)) return i + 1;
  }
  return lines.length + 1;
}

function mdBlocks(lines, depth, noLinks) {
  var out = "", i = 0;
  while (i < lines.length) {
    var line = lines[i], match;
    if (!line.trim()) { i++; continue; }
    if ((match = line.match(MD_FENCE))) {
      var end = mdFenceEnd(lines, i, match[2]), lead = match[1].length, lang = match[3].trim();
      out += '<pre class="chat-code"' + (lang ? ' data-lang="' + esc(lang) + '"' : "") + "><code>" +
        esc(lines.slice(i + 1, end - 1).map(function (l) { return l.slice(Math.min(lead, mdIndent(l))); }).join("\n")) + "</code></pre>";
      i = end;
    } else if ((match = line.match(MD_HEADING))) {
      // The page already has its h1 and h2.
      var level = Math.min(match[1].length + 2, 6);
      out += "<h" + level + ">" + mdInline(match[2], noLinks) + "</h" + level + ">";
      i++;
    } else if (MD_RULE.test(line)) {
      out += "<hr>";
      i++;
    } else if (depth < MD_MAX_DEPTH && MD_ITEM.test(line)) {
      var list = mdList(lines, i, depth, noLinks);
      out += list.html;
      i = list.next;
    } else {
      var from = i++;
      while (i < lines.length && lines[i].trim() && !mdStartsBlock(lines[i])) i++;
      out += "<p>" + mdInline(lines.slice(from, i).join("\n"), noLinks) + "</p>";
    }
  }
  return out;
}

/* What ends a paragraph without a blank line. A number does only as "1.", so a sentence that
 * wraps before "2024. " stays a sentence. */
function mdStartsBlock(line) {
  var item = line.match(MD_ITEM);
  return MD_FENCE.test(line) || MD_HEADING.test(line) || MD_RULE.test(line) || !!(item && (item[2] || item[3] === "1"));
}

function mdList(lines, start, depth, noLinks) {
  var first = lines[start].match(MD_ITEM), base = first[1].length, ordered = !first[2];
  var items = [], i = start;
  while (i < lines.length) {
    var match = lines[i].match(MD_ITEM);
    if (!match || match[1].length > base + 1 || match[1].length < base || !match[2] !== ordered || MD_RULE.test(lines[i])) break;
    var width = lines[i].length - match[4].length, body = [match[4]];
    i++;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) {
        // A blank line stays in the item only when what follows is indented under it.
        var after = i;
        while (after < lines.length && !lines[after].trim()) after++;
        if (after === lines.length || mdIndent(lines[after]) <= base + 1) break;
        body.push("");
        i = after;
        continue;
      }
      if (mdIndent(line) <= base + 1 && (mdStartsBlock(line) || MD_ITEM.test(line))) break;
      var fence = line.match(MD_FENCE), end = fence ? mdFenceEnd(lines, i, fence[2]) : i + 1;
      for (; i < end && i < lines.length; i++) body.push(lines[i].slice(Math.min(width, mdIndent(lines[i]))));
    }
    items.push("<li>" + mdBlocks(body, depth + 1, noLinks) + "</li>");
    var next = i;
    while (next < lines.length && !lines[next].trim()) next++;
    if (next < lines.length && MD_ITEM.test(lines[next])) i = next;
  }
  var tag = ordered ? "ol" : "ul";
  return { html: "<" + tag + (ordered && first[3] !== "1" ? ' start="' + Number(first[3]) + '"' : "") + ">" + items.join("") +
           "</" + tag + ">", next: i };
}

/* Inline code, bold and links; the lengths are bounded so hostile text cannot make it slow.
 * A link shows where it goes, and one with a user name or a backslash in it (both hide the
 * real host) stays text. */
function mdInline(text, inLink) {
  var token = /(`+)([^`](?:[\s\S]{0,1000}?[^`])??)\1(?!`)|`+|\*\*(?=\S)([\s\S]{0,1000}?\S)\*\*(?![\w*])|\[([^\[\]\n]{1,300})\]\((https?:\/\/([^\s\/?#()<>"'\\@]{1,255})(?:[\/?#][^\s()<>"'\\]{0,2000})?)\)/gi;
  var out = "", at = 0, match;
  while ((match = token.exec(text))) {
    var html = null;
    if (match[2] !== undefined) {
      html = "<code>" + esc(match[2].replace(/^ (.*\S.*) $/, "$1")) + "</code>";
    } else if (match[3] !== undefined) {
      if (!/[\w*]/.test(text.charAt(match.index - 1))) html = "<strong>" + mdInline(match[3], inLink) + "</strong>";
    } else if (match[5] !== undefined && !inLink) {
      html = '<a href="' + esc(match[5]) + '" target="_blank" rel="noopener noreferrer">' + mdInline(match[4], true) + "</a>" +
        (match[4] === match[5] ? "" : ' <span class="meta">(' + esc(match[6]) + ")</span>");
    }
    if (html === null) continue;
    out += esc(text.slice(at, match.index)) + html;
    at = token.lastIndex;
  }
  return out + esc(text.slice(at));
}

/* Rows are appended, never redrawn: a row's text does not change once it exists, and
 * redrawing every tick cleared any selection inside it within a second. The transient part —
 * the streaming preview and child previews — is redrawn only when its markup differs. */
function renderChatLog() {
  var chat = STATE.chat;
  var node = el("chat-log");
  var rowsNode = el("chat-rows");
  var liveNode = el("chat-live");
  if (!chat || !node || !rowsNode || !liveNode) return;
  // The DOM changes before the asynchronous toggle event. Preserve it even if
  // this render replaces the element before the capture listener can run.
  liveNode.querySelectorAll(".chat-child-preview").forEach(function (child) {
    chat.childOpen[child.dataset.source] = child.open;
  });
  // Whether to stick to the bottom is decided *before* anything changes: afterwards the
  // scrollHeight has already grown, so every comparison says "not at the bottom".
  var atBottom = node.scrollHeight - node.scrollTop - node.clientHeight < 80;
  var changed = false;

  var fresh = chat.rows.filter(function (row) { return row.seq > chat.renderedSeq; });
  if (fresh.length) {
    fresh.forEach(function (row) { placeChatRow(chat, rowsNode, row); });
    chat.renderedSeq = fresh[fresh.length - 1].seq;
    changed = true;
  }
  trimChatRows(rowsNode);
  if (updateChatTurns(chat, rowsNode)) changed = true;

  var preview = chat.info && chat.info.preview;
  if (preview && preview.after !== chat.lastEvent) preview = null;
  var children = chat.info && chat.info.child_previews;
  if (children && children.after !== chat.lastEvent) children = null;
  var items = children ? children.items : [];
  Object.keys(chat.childOpen).forEach(function (source) {
    if (!items.some(function (item) { return item.source === source; })) {
      delete chat.childOpen[source];
    }
  });
  var liveHtml = items.map(function (item) {
    return '<details class="chat-row chat-subagent chat-child-preview" data-source="' +
      esc(item.source) + '"' + (chat.childOpen[item.source] ? " open" : "") + '>' +
      '<summary><span class="chat-who">↳ ' + esc(item.agent) + '</span> · depth ' +
      Number(item.depth) + ' · writing…</summary><pre>' + esc(item.text) + '</pre></details>';
  }).join("") + (preview
    ? '<div class="chat-row chat-agent chat-preview"><span class="chat-who">writing…</span><div class="chat-cell"><div class="chat-md">' +
      chatMarkdown(preview.text) + '</div></div></div>' : "");
  if (liveHtml !== chat.liveHtml) {
    liveNode.innerHTML = liveHtml;
    chat.liveHtml = liveHtml;
    changed = true;
  }

  var empty = el("chat-empty");
  // An empty log collapses to a hairline, which reads as a broken pane. Say what it is.
  if (empty) empty.hidden = !!(chat.rows.length || liveHtml);
  if (changed && atBottom) node.scrollTop = node.scrollHeight;
}

/* --- turns: the reply shown, the work folded ------------------------------
 * Each user message starts a turn: <section class="chat-turn"> holding the YOU row, one
 * <details class="chat-activity"> with every other row of the turn (thinking, tool calls,
 * results, notes) behind a one-line summary, and .chat-turn-final with the turn's answer.
 * Rows are still appended once and never redrawn; the one row that is the answer is *moved*
 * out of the folded part (and back, in order, should that change), so expanding shows the
 * turn exactly as it ran, and the DOM holds every row once. */

function chatTurnNode(rowsNode, turn) {
  var node = rowsNode.querySelector('.chat-turn[data-turn="' + turn + '"]');
  if (node) return node;
  rowsNode.insertAdjacentHTML("beforeend",
    '<section class="chat-turn" data-turn="' + turn + '">' +
    '<details class="chat-activity" data-turn="' + turn + '" hidden>' +
    '<summary class="chat-activity-sum"><span class="chat-who">activity</span>' +
    '<span class="chat-activity-text"></span></summary>' +
    '<div class="chat-activity-rows chat-rows"></div></details>' +
    '<div class="chat-turn-final chat-rows"></div></section>');
  node = rowsNode.lastElementChild;
  var chat = STATE.chat;
  if (chat && chat.turnOpen[turn]) node.querySelector(".chat-activity").open = true;
  return node;
}

function placeChatRow(chat, rowsNode, row) {
  var section = chatTurnNode(rowsNode, row.turn);
  if (row.kind === "you") {
    section.insertAdjacentHTML("afterbegin", chatRowHtml(row));
  } else {
    section.querySelector(".chat-activity-rows").insertAdjacentHTML("beforeend", chatRowHtml(row));
  }
}

function trimChatRows(rowsNode) {
  var all = rowsNode.querySelectorAll(".chat-row");
  for (var i = 0; i < all.length - CHAT_MAX_ROWS; i++) all[i].parentNode.removeChild(all[i]);
  Array.prototype.slice.call(rowsNode.children).forEach(function (section) {
    if (!section.querySelector(".chat-row") && section !== rowsNode.lastElementChild) {
      rowsNode.removeChild(section);
    }
  });
}

/* Whether a turn is still running. Only the newest turn can be, and only while the server
 * says the chat is busy. Once the newest turn has been seen idle it stays over: between a
 * Send and the arrival of its YOU row the chat is busy again, and the previous turn must not
 * fold its answer away for that moment. */
function chatTurnRunning(chat, turn) {
  if (turn !== chat.turnCount || chat.turnDone[turn]) return false;
  if (!chat.info) return false;
  if (!chat.info.busy) { chat.turnDone[turn] = true; return false; }
  return true;
}

/* The row a finished turn shows unfolded: its answer (the last AGENT row, when nothing but
 * notes came after it) or the line saying it was stopped, else the error that ended it, else the last thing it did. */
function chatTurnAnswer(rows) {
  var stopped = rows.filter(function (row) { return row.kind === "stopped"; });
  if (stopped.length) return stopped[stopped.length - 1];
  var relevant = rows.filter(function (row) { return row.kind !== "you" && row.kind !== "system"; });
  var last = relevant[relevant.length - 1];
  if (last && (last.kind === "agent" || last.kind === "error")) return last;
  var errors = relevant.filter(function (row) { return row.kind === "error"; });
  if (errors.length) return errors[errors.length - 1];
  if (last) return last;
  var notes = rows.filter(function (row) { return row.kind === "system"; });
  return notes.length ? notes[notes.length - 1] : null;
}

function chatPlural(count, one, many) {
  return count + " " + (count === 1 ? one : many);
}

function chatActivitySummary(rows, running, waiting) {
  var count = function (kind) { return rows.filter(function (row) { return row.kind === kind; }).length; };
  var parts = [];
  var thoughts = count("thinking");
  if (thoughts) parts.push(thoughts === 1 ? "Thought" : "Thought ×" + thoughts);
  if (count("agent")) parts.push(chatPlural(count("agent"), "message", "messages"));
  if (count("tool")) parts.push(chatPlural(count("tool"), "tool call", "tool calls"));
  var results = count("result");
  if (results) {
    var failed = rows.filter(function (row) { return row.kind === "result" && row.error; }).length;
    parts.push(chatPlural(results, "result", "results") + (failed ? " (" + failed + " failed)" : ""));
  }
  if (count("denied")) parts.push(count("denied") + " denied");
  if (count("subagent")) parts.push(chatPlural(count("subagent"), "subagent message", "subagent messages"));
  if (count("error")) parts.push(chatPlural(count("error"), "error", "errors"));
  if (count("system")) parts.push(chatPlural(count("system"), "note", "notes"));
  if (running) parts.unshift(waiting ? "waiting for your approval" : "working…");
  return parts.join(" · ");
}

/* Bring every turn's fold up to date. Writes only what differs, so an unchanged turn is not
 * touched by a poll (a selection inside it survives). True when anything moved. */
function updateChatTurns(chat, rowsNode) {
  var byTurn = {};
  chat.rows.forEach(function (row) { (byTurn[row.turn] = byTurn[row.turn] || []).push(row); });
  var changed = false;
  Array.prototype.forEach.call(rowsNode.children, function (section) {
    var turn = Number(section.getAttribute("data-turn"));
    var rows = byTurn[turn] || [];
    var running = chatTurnRunning(chat, turn);
    var answer = running ? null : chatTurnAnswer(rows);
    var activity = section.querySelector(".chat-activity");
    var list = activity.querySelector(".chat-activity-rows");
    var final = section.querySelector(".chat-turn-final");
    var shown = final.firstElementChild;
    var want = answer ? String(answer.seq) : null;
    if ((shown ? shown.getAttribute("data-seq") : null) !== want) {
      if (shown) {
        // Back into the fold where it ran, so the expanded turn stays in order.
        var seq = Number(shown.getAttribute("data-seq"));
        var after = Array.prototype.find.call(list.children, function (child) {
          return Number(child.getAttribute("data-seq")) > seq;
        });
        list.insertBefore(shown, after || null);
      }
      var node = want ? list.querySelector('[data-seq="' + want + '"]') : null;
      if (node) final.appendChild(node);
      changed = true;
    }
    var folded = rows.filter(function (row) {
      return row.kind !== "you" && (!answer || row.seq !== answer.seq);
    });
    var hide = !folded.length && !running;
    if (activity.hidden !== hide) { activity.hidden = hide; changed = true; }
    var waiting = running && chatWaiting(chat);
    var text = chatActivitySummary(folded, running, waiting);
    var label = activity.querySelector(".chat-activity-text");
    if (label.textContent !== text) label.textContent = text;
    if (activity.classList.contains("working") !== running) activity.classList.toggle("working", running);
    if (activity.classList.contains("waiting") !== waiting) activity.classList.toggle("waiting", waiting);
    // Read out the reply of a turn this page watched end (not a transcript just opened).
    if (running) chat.sawRunning = turn;
    else if (chat.sawRunning === turn) {
      chat.sawRunning = null;
      var said = el("chat-said");
      if (said && answer) said.textContent = "Turn finished. " + answer.kind + ": " + fmt.truncate(answer.text, 500);
    }
  });
  return changed;
}

/* --- approvals ------------------------------------------------------------ */

/* A card is created once per ask and kept until the ask is gone; only its "waiting" text is
 * updated in place. Rebuilding every tick swallowed any press that spanned a tick and threw
 * keyboard focus back to <body>. The card shows the real tool name and arguments when they
 * could be recovered, and the raw screened string when they could not — degraded, never
 * wrong. */
function renderApprovals() {
  var chat = STATE.chat;
  var node = el("approvals");
  if (!node || !chat) return;
  var byId = {};
  var log = el("chat-log");
  var atBottom = log && log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  var changed = false, refocus = false;
  chat.approvals.forEach(function (ask) { byId[ask.ask_id] = ask; });
  Array.prototype.slice.call(node.children).forEach(function (card) {
    if (byId[card.getAttribute("data-ask")]) return;
    // Pressing a button in the card took focus there; without this it falls to <body>.
    if (card.contains(document.activeElement) || (card._answered && document.activeElement === document.body)) refocus = true;
    node.removeChild(card);
    changed = true;
  });
  if (refocus) focusComposer();
  chat.approvals.forEach(function (ask) {
    var card = null;
    for (var i = 0; i < node.children.length; i++) {
      if (node.children[i].getAttribute("data-ask") === ask.ask_id) card = node.children[i];
    }
    if (!card) {
      node.insertAdjacentHTML("beforeend", approvalCardHtml(chat, ask));
      card = node.lastElementChild;
      wireApprovalCard(card, ask);
      changed = true;
    }
    var wait = card.querySelector(".approval-wait");
    var text = " waiting " + Math.round((ask.waiting_ms || 0) / 1000) + "s";
    if (wait && wait.textContent !== text) wait.textContent = text;
  });
  if (!changed) return;
  // The card takes its room from the thread: keep the newest line in view.
  if (atBottom) log.scrollTop = log.scrollHeight;
  var alert = el("chat-alert");
  if (alert) {
    alert.textContent = chat.approvals.length ? "The agent is waiting for your approval: " + chat.approvals.map(function (ask) {
      return fmt.truncate(ask.action || ask.tool_name || "a tool call", 200);
    }).join("; ") + ". Allow and Deny are just before the message box." : "";
  }
}

function approvalCardHtml(chat, ask) {
  var body = ask.arguments
    ? '<pre class="args">' + esc(JSON.stringify(ask.arguments, null, 1)) + "</pre>"
    : '<pre class="args">' + esc(ask.action) + "</pre>";
  var grace = typeof chat.graceSeconds === "number" ? chat.graceSeconds + "s" : "a short while";
  var timeout = typeof chat.timeoutSeconds === "number" ? chat.timeoutSeconds + "s" : "its timeout";
  return (
    '<div class="notice approval" data-ask="' + esc(ask.ask_id) + '">' +
    '<div class="notice-title">Allow <span class="mono">' +
    esc(ask.tool_name || "this tool call") + "</span>?" +
    '<span class="meta approval-wait"></span>' +
    "</div>" + body +
    '<div class="composer-row">' +
    '<button type="button" class="btn btn-primary" data-approve="' + esc(ask.ask_id) + '">Allow</button>' +
    '<button type="button" class="btn" data-deny="' + esc(ask.ask_id) + '">Deny</button>' +
    '<span class="stat-sub approval-note">It waits up to ' + esc(timeout) + " for an answer while this tab is open, then it is denied.</span></div>" +
    '<details class="stat-sub"><summary>What if I leave this page?</summary>It keeps waiting while the tab is in the ' +
    "background or on another dashboard page. Closing the tab denies it after " + esc(grace) +
    ", ending the chat denies it at once — the agent carries on as if refused, and the transcript says why.</details>" +
    '<div class="stat-sub approval-status" role="status"></div></div>'
  );
}

function wireApprovalCard(card, ask) {
  // The owner and digest name the exact ask this card showed; a stale card is refused.
  card.querySelector("[data-approve]").addEventListener("click", function () {
    answerApproval(card, ask, true);
  });
  card.querySelector("[data-deny]").addEventListener("click", function () {
    answerApproval(card, ask, false);
  });
}

function answerApproval(card, ask, approved) {
  var chat = STATE.chat;
  if (!chat || chat.answering[ask.ask_id]) return;
  chat.answering[ask.ask_id] = true;
  card._answered = true;
  var buttons = card.querySelectorAll("button");
  var setDisabled = function (value) {
    for (var i = 0; i < buttons.length; i++) buttons[i].disabled = value;
  };
  var status = card.querySelector(".approval-status");
  setDisabled(true);
  if (status) status.textContent = approved ? "Approving…" : "Denying…";
  api("/api/approvals/" + encodeURIComponent(ask.ask_id), {
    method: "POST", body: { approved: approved, owner: ask.owner, digest: ask.digest }
  })
    .then(function () {
      if (status) status.textContent = approved ? "Allowed." : "Denied.";
      chatPollNow();
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      var settled = err.status === 409 || err.status === 404 || err.status === 410;
      // The server's own words: it knows whether this was a timeout, the reaper, another tab
      // or a stale card, and one fixed sentence for all of them was a guess.
      var text = err.code + ": " + err.message;
      if (status) status.textContent = text;
      toast(text);
      if (!settled) {
        // Nothing was decided (the request failed), so the buttons come back.
        delete chat.answering[ask.ask_id];
        setDisabled(false);
      }
      chatPollNow();
    });
}

function endChat() {
  var chat = STATE.chat;
  if (!chat || chat.ending) return;
  var running = chat.sending || (chat.info && chat.info.busy);
  var waiting = chat.approvals.length;
  if ((running || waiting) && !window.confirm(
    "End this chat?" +
    (running ? " The turn in progress will be stopped." : "") +
    (waiting ? " " + waiting + " pending approval" + (waiting === 1 ? " will be" : "s will be") +
               " denied." : "") +
    " Its workspace is released.")) {
    return;
  }
  chat.ending = true;
  var button = el("chat-close");
  if (button) { button.disabled = true; button.textContent = "Ending…"; }
  // Stop asking about the chat before ending it, and let what is in flight land first. The
  // server forgets the chat as soon as the DELETE arrives but answers only after tearing the
  // workspace down, so a poll in that window asked about a chat that no longer existed: a 404
  // Chrome logs as an error, and a "gone" page racing the real outcome. Ending denies any
  // pending approval anyway, so the heartbeat has nothing left to protect.
  var poller = chat.poller;
  if (poller) poller.stop();
  Promise.all([poller ? poller.idle() : null, chat.sourcesLoad])
    .then(function () {
      return api("/api/chat/" + encodeURIComponent(chat.id), { method: "DELETE" });
    })
    .then(function () {
      if (STATE.chat === chat) STATE.chat = null;
      unwatchChat(chat);
      delete CHAT_OPEN[chat.id];
      setChatNavCount();
      chatStore(CHAT_ID_KEY, null);
      chatStore(CHAT_DRAFT_KEY + chat.id, null);
      toast("Chat closed and its workspace released.");
      location.hash = "#/runs";
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      chat.ending = false;
      if (err.status === 404) { chatGone(chat); return; }
      // Still open: watch it again.
      if (CHAT_OPEN[chat.id] === chat) { chat.poller = null; watchChat(chat); }
      toast("Could not end the chat — " + err.code + ": " + err.message);
      var again = el("chat-close");
      if (again && STATE.chat === chat) { again.disabled = false; again.textContent = "End chat"; }
    });
}
