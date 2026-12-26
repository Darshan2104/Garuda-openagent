/* Log in to or out of a subscription, from any page: openLogin(runtimeId, {action, onDone}).
 *
 * One dialog runs the vendor's own documented command (runtime_login.py) and turns what it
 * prints into steps for someone who has never used a terminal: a button that opens the
 * sign-in page, the code to type there, the command's questions as buttons or one field,
 * and an ending in plain words with the next thing to do. `action` is "login" (default),
 * "logout" (asks first, and says what stops working) or "switch" (out, then in again).
 * `onDone(session)` runs when a command has ended and the login was checked again.
 *
 * The page sends a runtime id and answers, nothing else. Polling is the command's
 * heartbeat; leaving the page or closing the tab cancels it at once. */

"use strict";

var LOGIN = null;  // the open dialog's state; null when closed
var LOGIN_POLL_MS = 700;

function openLogin(runtimeId, opts) {
  opts = opts || {};
  if (loginBusy()) return;  // one at a time; its dialog is on the screen
  LOGIN = { id: runtimeId, name: opts.name || runtimeId, action: opts.action || "login", step: null, card: null,
            session: null, poller: null, prompt: null, answered: null, painted: {}, onDone: opts.onDone || null,
            phase: "loading", note: "" };
  var state = LOGIN, dialog = loginDialog();
  loginPaint();
  if (!dialog.open) dialog.showModal();
  api("/api/connections").then(function (payload) {
    if (LOGIN !== state) return;
    state.card = payload.connections.filter(function (c) { return c.id === runtimeId; })[0] || null;
    if (!state.card) return loginFail("Garuda does not know this tool any more", "It is not in your settings. Reload the page.");
    state.name = state.card.name;
    if (!payload.can_write) state.phase = "readonly";
    else if (state.card.state === "off") state.phase = "off";
    else if (state.action === "login") loginBegin("login");
    else state.phase = state.card.commands.logout ? "confirm" : "manual";
    loginPaint();
  }).catch(function (err) {
    if (LOGIN === state && !isSuperseded(err)) loginFail("Garuda could not read your connections", apiErrorText(err));
  });
}

function loginBusy() { return !!(LOGIN && LOGIN.session && !loginOver(LOGIN.session)); }

/* Over once the login was checked again: a stopped command is `done` a moment before that. */
function loginOver(session) { return session.done && session.finished_at !== null; }

function loginBegin(action, whileRunning) {
  var state = LOGIN, card = state.card;
  state.step = action;
  state.session = null; state.prompt = null; state.answered = null; state.note = ""; state.painted = {};
  var out = action === "logout";
  if (!card.commands[action]) { state.phase = card.install.length && !out ? "install" : "manual"; loginPaint(); return; }
  if (!card.can_log_in) { state.phase = "install"; loginPaint(); return; }
  state.phase = "starting";
  loginPaint();
  var body = { action: action };
  if (whileRunning) body.while_running = true;
  api(loginPath(state.id), { method: "POST", body: body }).then(function (session) {
    if (LOGIN !== state) { loginCancelNow(state.id, session.login_id); return; }
    loginUpdate(session);
    if (loginOver(session)) return;
    // Keep asking in a hidden tab: the user is signing in on another one.
    state.poller = new Poller(function () { return loginPoll(state); }, LOGIN_POLL_MS,
      { keepAliveHidden: function () { return LOGIN === state && loginBusy(); }, hiddenInterval: 5000 }).start();
  }).catch(function (err) {
    if (LOGIN !== state || isSuperseded(err)) return;
    if (err.code === "runtime_in_use") {  // work started after the question was drawn
      state.phase = "confirm"; state.note = err.message; loginPaint();
      return;
    }
    loginFail(err.code === "login_in_progress" ? "Another window is already doing this"
      : (out ? "Logging out" : "Logging in") + " could not start", apiErrorText(err));
  });
}

function loginFail(title, text) {
  LOGIN.phase = "error"; LOGIN.failure = { title: title, text: text };
  loginPaint();
}

function loginPath(runtimeId) { return "/api/runtimes/" + encodeURIComponent(runtimeId) + "/login"; }

function loginPoll(state) {
  var s = state.session;
  if (LOGIN !== state || !s || loginOver(s)) return null;
  return api(loginPath(state.id) + "?login_id=" + encodeURIComponent(s.login_id)).then(function (next) {
    if (LOGIN === state && state.session.login_id === next.login_id) loginUpdate(next);
  }, function (err) {
    if (LOGIN !== state || isSuperseded(err) || err.status !== 404) return;
    loginStopPolling(state);
    state.session = Object.assign({}, s, { done: true, finished_at: 0 });
    loginFail("The dashboard lost track of it", "It may have been restarted. Try again.");
  });
}

function loginStopPolling(state) {
  if (state.poller) state.poller.stop();
  state.poller = null;
}

function loginUpdate(session) {
  var state = LOGIN, ended = loginOver(session) && !(state.session && loginOver(state.session));
  state.session = session;
  state.phase = loginOver(session) ? "done" : "running";
  // The question stays on screen while the command redraws; it goes once it was answered
  // (the screen changed since) or the command is over.
  if (state.answered !== null && (session.version !== state.answered.version ||
      Date.now() - state.answered.at > 5000)) state.answered = null;
  if (session.state !== "running") state.prompt = null;
  else if (state.answered === null && session.prompt) state.prompt = session.prompt;
  if (ended) {
    loginStopPolling(state);
    if (state.onDone) state.onDone(session);
    var check = (session.login_check || {}).state;
    if (state.action === "switch" && session.action === "logout" && session.state === "succeeded" &&
        check !== "authenticated") { loginBegin("login"); return; }
  }
  loginPaint();
}

/* Send one answer; the server refuses it unless the command is asking for exactly that. */
function loginAnswer(body, button) {
  var state = LOGIN, s = state.session;
  state.note = "";
  guardAction(button, function () {
    var before = s.version;
    return api(loginPath(state.id) + "/input", { method: "POST", body: Object.assign({ login_id: s.login_id }, body) })
      .then(function (next) {
        if (LOGIN !== state) return;
        if (!("search" in body)) { state.prompt = null; state.answered = { version: before, at: Date.now() }; }
        loginUpdate(next);
        el("login-title").focus();
      }, function (err) {
        if (LOGIN !== state || isSuperseded(err)) return;
        state.note = err.message; loginPaint();
      });
  }, { busy: "Sending" });
}

function loginCancelNow(runtimeId, loginId) {
  try {
    fetch(loginPath(runtimeId) + "/cancel", {
      method: "POST", keepalive: true,
      headers: { "X-Garuda-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({ login_id: loginId })
    }).catch(function () { /* the server stops it when the page stops asking */ });
  } catch (e) { /* as above */ }
}

/* The page is going away: stop the command and close. */
function closeLogin() {
  var state = LOGIN;
  LOGIN = null;
  var dialog = el("login-dialog");
  if (dialog && dialog.open) dialog.close();
  if (!state) return;
  loginStopPolling(state);
  if (state.session && !loginOver(state.session)) loginCancelNow(state.id, state.session.login_id);
}

/* --- drawing ---------------------------------------------------------------------------- */

function copyButton(text, label) {
  return '<button type="button" class="btn btn-small" data-copy-value="' + esc(text) + '">' + esc(label || "Copy") + "</button>";
}

/* One command to paste in a terminal, with Copy. */
function commandLine(command) {
  return '<div class="conn-cmd"><code>' + esc(command) + "</code>" + copyButton(command) + "</div>";
}

function installHtml(card) {
  var steps = (card.install || []).map(function (step) {
    return "<li><p>" + esc(step.what) + "</p>" + commandLine(step.command) + "</li>";
  }).join("");
  return steps ? "<p>Open a terminal on this computer and run:</p><ol class=\"login-steps\">" + steps + "</ol>"
    : (card.setup ? "<p>" + codeText(card.setup) + "</p>" : "<p>Garuda has no install step for it. See its own website.</p>");
}

function manualHtml(card, action) {
  var guide = card.manual[action];
  if (!guide) {
    return "<p>" + esc(card.name) + " documents no " + (action === "logout" ? "log out" : "log in") +
      " command. " + (action === "logout" ? "Sign out inside " + esc(card.name) + " itself." : "See its own website.") + "</p>";
  }
  return "<p>" + codeText(guide.text) + "</p>" + (guide.command ? commandLine(guide.command) : "");
}

function loginHost(url) {
  try { return new URL(url).host; } catch (e) { return url; }
}

function loginRunsText(runs) {
  var names = runs.map(function (r) { return r.name; }).filter(function (n, i, all) { return all.indexOf(n) === i; });
  var shown = names.slice(0, 3);
  if (names.length > 3) shown.push((names.length - 3) + " more");
  var text = shown.length > 1 ? shown.slice(0, -1).join(", ") + " and " + shown[shown.length - 1] : shown.join("");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function loginConfirmHtml(state) {
  var card = state.card, runs = card.active || [];
  return (runs.length || state.note ? '<div class="notice err" id="login-active"><div class="notice-title">' + esc(card.name) + " is working now</div>" +
      '<div class="notice-body">' + (runs.length ? esc(loginRunsText(runs)) + (runs.length === 1 ? " uses it" : " use it") +
        " and will probably fail." : esc(state.note)) + "</div></div>" : "") +
    "<p>Garuda cannot start new work on " + esc(card.name) + " until you log in again." +
    (card.roles.length ? " It is used by: " + esc(card.roles.join(", ")) + "." : "") + "</p>" +
    "<p>Your terminal is signed out too: " + esc(card.name) + " keeps one login for this computer, and Garuda uses the same one.</p>" +
    (state.action === "switch" ? "<p>Then the login starts, where you pick the other account.</p>" : "");
}

function loginPromptHtml(state) {
  var p = state.prompt, s = state.session;
  if (!p) return "";
  if (p.kind === "secret") {
    return "<p><b>" + esc(p.title) + '</b></p><p>Garuda does not take keys or passwords. Cancel, then run this in a terminal and answer there, ' +
      "or choose a sign-in with an account instead.</p>" + commandLine(s.command);
  }
  if (p.kind === "unsupported") {
    return "<p><b>" + esc(p.title || "The command asks something this page cannot answer.") + "</b></p><p>Cancel, then run it in a terminal.</p>" + commandLine(s.command);
  }
  if (p.kind === "choice") {
    var search = p.search ? '<form class="login-field" data-login-form="search"><input id="login-search" type="text" maxlength="64" autocomplete="off" spellcheck="false" ' +
      'aria-label="Search this list" placeholder="Type a name to find it"><button class="btn">Search</button></form>' : "";
    return '<p><b id="login-question">' + esc(p.title || "Choose one") + "</b></p>" + search +
      '<div class="login-options" role="group" aria-labelledby="login-question">' + p.options.map(function (option) {
        return '<button type="button" class="btn" data-login-choose="' + esc(option) + '">' + esc(option) + "</button>";
      }).join("") + "</div>" + (p.options.length ? "" : "<p>Nothing matches.</p>") +
      (p.more ? '<p class="meta">There are more choices' + (p.search ? ". Search to find yours." : " than fit here. Use a terminal for those.") + "</p>" : "");
  }
  return '<form class="login-field" data-login-form="text"><label for="login-text">' + esc((p.title || "").replace(/[\s>:]+$/, "") || "Paste the code the page gave you") +
    '</label><input id="login-text" type="text" autocomplete="off" spellcheck="false"><button class="btn btn-primary">Send</button></form>';
}

function loginStepsHtml(state) {
  var s = state.session, out = "";
  if (s.sign_in_link && s.state === "running") {
    out += '<li><a class="btn btn-large' + (state.prompt && state.prompt.kind === "text" ? "" : " btn-primary") + '" id="login-open" href="' + esc(s.sign_in_link) +
      '" target="_blank" rel="noopener noreferrer">Open the sign-in page</a> ' + copyButton(s.sign_in_link, "Copy link") +
      '<p class="meta">Goes to <b>' + esc(loginHost(s.sign_in_link)) + "</b>. If a page already opened by itself, use that one.</p></li>";
  }
  if (s.state === "running") {
    (s.codes || []).slice(-1).forEach(function (code) {
      out += '<li><p>Type this code there:</p><div class="login-code"><code id="login-code">' + esc(code) + "</code>" + copyButton(code, "Copy code") + "</div></li>";
    });
  }
  return out ? '<ol class="login-steps">' + out + "</ol>" : "";
}

function loginStatusText(state) {
  var s = state.session, out = state.step === "logout";
  if (!s) return out ? "Logging out…" : "Starting the login…";
  if (s.done || s.state === "checking") return "Checking whether you are logged " + (out ? "out…" : "in…");
  if (state.prompt) return state.prompt.kind === "choice" ? "Choose one to go on." : state.prompt.kind !== "text" ? ""
    : s.sign_in_link ? "Sign in on that page. If it gives you a code, paste it here." : "Waiting for your answer.";
  if (out) return "Logging out…";
  if (s.sign_in_link || (s.codes || []).length) return "Finish signing in on that page. This window notices by itself.";
  return state.answered ? "Working on it…" : "Waiting for " + state.name + "…";
}

/* The ending: {title, text, state, retry} in plain words. The check decides, not the command:
 * a logout that did not take effect never reads as logged out. */
function loginEnding(state) {
  var s = state.session, name = state.name, out = s.action === "logout", check = (s.login_check || {}).state;
  var still = check === "authenticated" ? " You are still logged in to " + name + "."
    : check === "logged_out" ? " You are logged out of " + name + "." : "";
  // The command's own last line usually says why it stopped.
  var said = (s.output || "").split("\n").map(function (l) { return l.trim(); }).filter(Boolean).pop();
  if (s.state === "cancelled") return { title: "Cancelled", text: still || "Whether you are logged in is unknown.", state: "cancelled", retry: true };
  if (s.state === "timed_out") return { title: "Stopped: it took too long", text: "Nobody finished the sign-in in time." + still, state: "failed", retry: true };
  if (s.state === "succeeded" && check !== "no_probe") {
    return out ? { title: "Logged out of " + name, text: "Garuda and your terminal are both signed out.", state: "completed" }
      : { title: "Logged in to " + name, text: "Garuda can use it now.", state: "completed" };
  }
  if (s.state === "succeeded") {
    return { title: out ? "The logout command finished" : "The login command finished",
      text: name + " has no way to tell Garuda whether you are logged in, so the card says unknown.", state: "unknown" };
  }
  if (s.exit_code === 0 && out && check === "authenticated") {
    return { title: "Still logged in", text: "The command finished, but " + name + " says you are still logged in. It may hold more than one account: log out again.", state: "failed", retry: true };
  }
  if (s.exit_code === 0 && !out && check === "logged_out") {
    return { title: "Not logged in yet", text: "The command finished, but " + name + " says you are not logged in.", state: "failed", retry: true };
  }
  if (s.exit_code === 0) {
    return { title: "Could not check the login", text: "The command finished, but the check after it gave no answer. Use Check now on the Connections page.", state: "unknown", retry: true };
  }
  return { title: out ? "The logout did not work" : "The login did not work",
    text: s.exit_code === null || s.exit_code === undefined ? (s.error || "The command could not run.")
      : said ? name + " said: " + fmt.truncate(said, 200) : name + " stopped with an error and gave no reason.", state: "failed", retry: true };
}

function loginParts(state) {
  var card = state.card, name = state.name, s = state.session, verb = state.action === "switch" ? "Switch account on " : state.step === "logout" || state.action === "logout" ? "Log out of " : "Log in to ";
  var title = esc(verb + name), status = "", body = "", foot = "";
  var close = '<button type="button" class="btn" data-login-act="close">Close</button>';
  if (state.phase === "loading") { status = "Getting ready…"; foot = close; }
  else if (state.phase === "readonly") {
    body = "<p>This dashboard was started in read-only mode, so it cannot log in or out. Stop it, then start it again without <code>--read-only</code>:</p>" +
      commandLine("garuda web");
    foot = close;
  } else if (state.phase === "off") {
    body = "<p>" + esc(name) + " is turned off in your settings (<code>disabled_runtimes</code> in <code>settings.yaml</code>). Remove it from that list, then come back.</p>";
    foot = close;
  } else if (state.phase === "install") {
    title = "Install " + esc(name);
    body = "<p>" + esc(name) + " is not on this computer yet.</p>" + installHtml(card);
    foot = close + '<button type="button" class="btn btn-primary" data-login-act="recheck">I installed it</button>';
  } else if (state.phase === "manual") {
    body = manualHtml(card, state.step || "logout");
    foot = close + '<button type="button" class="btn btn-primary" data-login-act="recheck-close">Done</button>';
  } else if (state.phase === "confirm") {
    title = state.action === "switch" ? "Switch the account of " + esc(name) + "?" : "Log out of " + esc(name) + "?";
    body = loginConfirmHtml(state);
    foot = '<button type="button" class="btn" data-login-act="close">Keep me logged in</button>' +
      '<button type="button" class="btn btn-danger" data-login-act="logout">Log out' + (state.action === "switch" ? " and log in again" : "") + "</button>";
  } else if (state.phase === "error") {
    title = esc(state.failure.title);
    body = "<p>" + codeText(state.failure.text) + "</p>";
    foot = close + '<button type="button" class="btn btn-primary" data-login-act="restart">Try again</button>';
  } else if (state.phase === "done") {
    var end = loginEnding(state);
    title = esc(end.title);
    body = '<p data-login-end="' + esc(end.state) + '"><span class="state" data-state="' + esc(end.state) + '">' +
      esc((s.login_check || {}).state === "authenticated" ? "Logged in" : (s.login_check || {}).state === "logged_out" ? "Logged out" : "Unknown") + "</span></p><p>" + esc(end.text) + "</p>";
    foot = (end.retry ? '<button type="button" class="btn" data-login-act="done">Close</button><button type="button" class="btn btn-primary" data-login-act="again">' +
      (s.action === "logout" ? "Log out again" : "Try again") + "</button>" : '<button type="button" class="btn btn-primary" data-login-act="done">Done</button>');
  } else {
    status = loginStatusText(state);
    foot = '<button type="button" class="btn btn-danger" data-login-act="cancel" id="login-cancel">Cancel</button>';
  }
  var device = card && card.commands["device-login"] && state.step === "login" && s && (s.state === "running" || (s.done && s.state !== "succeeded"))
    ? '<p class="meta">Is Garuda on another computer, or does the page not come back? <button type="button" class="btn btn-small" data-login-act="device">Use a code instead</button></p>' : "";
  return {
    "login-title": title,
    "login-status": status ? '<span class="login-wait" aria-hidden="true"></span>' + esc(status) : "",
    "login-body": body,
    "login-steps": state.phase === "running" ? loginStepsHtml(state) : "",
    "login-prompt": state.phase === "running" ? loginPromptHtml(state) : "",
    "login-note": state.note && state.phase === "running" ? '<div class="notice err">' + esc(state.note) + "</div>" : "",
    "login-extra": device,
    "login-foot": foot
  };
}

/* Each part is replaced only when it changes, so typing and focus survive a poll. */
function loginPaint() {
  var state = LOGIN;
  if (!state) return;
  var parts = loginParts(state), dialog = loginDialog(), lost = false;
  dialog.setAttribute("data-phase", state.phase);
  dialog.setAttribute("data-login-state", state.session ? state.session.state : "");
  Object.keys(parts).forEach(function (id) {
    if (state.painted[id] === parts[id]) return;
    state.painted[id] = parts[id];
    var node = el(id);
    if (node.contains(document.activeElement) && node !== document.activeElement) lost = true;
    node.innerHTML = parts[id];
    if (id === "login-prompt" && parts[id]) {
      var field = node.querySelector("#login-text, #login-search, [data-login-choose]");
      if (field) { field.focus(); lost = false; }
    }
  });
  var s = state.session, details = el("login-details");
  details.hidden = !s;
  if (s && el("login-output").textContent !== s.output) el("login-output").textContent = s.output || "";
  if (s) el("login-command").textContent = s.command;
  if (lost) el("login-title").focus();
}

function loginDialog() {
  var dialog = el("login-dialog");
  if (dialog) return dialog;
  dialog = document.createElement("dialog");
  dialog.id = "login-dialog";
  dialog.className = "login-dialog";
  dialog.setAttribute("aria-labelledby", "login-title");
  dialog.innerHTML = '<h2 id="login-title" tabindex="-1"></h2><p id="login-status" role="status" aria-live="polite"></p>' +
    '<div id="login-body"></div><div id="login-steps"></div><div id="login-prompt"></div><div id="login-note" role="alert"></div><div id="login-extra"></div>' +
    '<details id="login-details" class="login-details" hidden><summary>Details</summary><p class="meta">Garuda runs <code id="login-command"></code> on this computer, ' +
    "the tool's own command. Garuda never reads or stores your login.</p><pre id=\"login-output\" tabindex=\"0\" aria-label=\"What the command printed\"></pre></details>" +
    '<div id="login-foot" class="login-foot"></div>';
  document.body.appendChild(dialog);
  dialog.addEventListener("click", loginClicked);
  dialog.addEventListener("submit", loginSubmitted);
  // Escape closes, but never stops a sign-in by accident: it goes to Cancel first.
  dialog.addEventListener("cancel", function (event) {
    event.preventDefault();
    if (loginBusy()) { var cancel = el("login-cancel"); if (cancel) cancel.focus(); return; }
    closeLogin();
  });
  // A second Escape closes it whatever the page says: the command is stopped then.
  dialog.addEventListener("close", function () { if (LOGIN) closeLogin(); });
  // The page's single-key shortcuts stay out of the dialog.
  dialog.addEventListener("keydown", function (event) { event.stopPropagation(); });
  return dialog;
}

function loginSubmitted(event) {
  event.preventDefault();
  var form = event.target, field = form.querySelector("input"), button = form.querySelector("button");
  if (!LOGIN || !field.value) return;
  if (form.getAttribute("data-login-form") === "search") { loginAnswer({ search: field.value }, button); return; }
  var text = field.value;
  field.value = "";
  loginAnswer({ text: text }, button);
}

function loginClicked(event) {
  var choice = event.target.closest("[data-login-choose]"), button = event.target.closest("[data-login-act]"), state = LOGIN;
  if (!state) return;
  if (choice) { loginAnswer({ choose: choice.getAttribute("data-login-choose") }, choice); return; }
  if (!button) return;
  var act = button.getAttribute("data-login-act");
  if (act === "close" || act === "done") { closeLogin(); return; }
  if (act === "logout") { loginBegin("logout", !!(state.card.active.length || state.note)); return; }
  if (act === "again") {
    var again = state.session.action;
    if (again === "logout" && state.action === "logout") { loginReopen("logout"); return; }
    loginBegin(again); return;
  }
  if (act === "restart") { loginReopen(state.action); return; }
  if (act === "recheck" || act === "recheck-close") {
    var id = state.id, opts = { action: state.action, onDone: state.onDone, name: state.name };
    guardAction(button, function () {
      return api("/api/providers/refresh", { method: "POST", body: {} }).then(function () {
        if (LOGIN !== state) return;
        if (state.onDone) state.onDone(null);
        closeLogin();
        if (act === "recheck") openLogin(id, opts);
      });
    }, { busy: "Checking", errorTarget: "login-note" });
    return;
  }
  if (act === "cancel" || act === "device") {
    var s = state.session;
    if (!s || loginOver(s)) { if (act === "device") loginBegin("device-login"); else closeLogin(); return; }
    guardAction(button, function () {
      return api(loginPath(state.id) + "/cancel", { method: "POST", body: { login_id: s.login_id } }).then(function (next) {
        if (LOGIN !== state) return null;
        if (act === "cancel") { loginUpdate(next); return null; }
        loginStopPolling(state);
        loginBegin("device-login");
        return null;
      });
    }, { busy: act === "cancel" ? "Cancelling" : "Switching", errorTarget: "login-note" });
  }
}

/* The same question again, with who uses the harness read again. */
function loginReopen(action) {
  var opts = { action: action, onDone: LOGIN.onDone, name: LOGIN.name }, id = LOGIN.id;
  closeLogin();
  openLogin(id, opts);
}

/* Any [data-copy-value] button on any page. */
document.addEventListener("click", function (event) {
  var button = event.target.closest && event.target.closest("[data-copy-value]");
  if (!button) return;
  var label = button.getAttribute("data-label") || button.textContent;
  button.setAttribute("data-label", label);
  (navigator.clipboard && navigator.clipboard.writeText ? navigator.clipboard.writeText(button.getAttribute("data-copy-value")) : Promise.reject())
    .then(function () { button.textContent = "Copied"; }, function () { button.textContent = "Copy failed"; })
    .then(function () { setTimeout(function () { button.textContent = label; }, 1800); });
});
window.addEventListener("hashchange", closeLogin);
window.addEventListener("pagehide", closeLogin);
