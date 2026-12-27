/* Connections: which subscriptions are logged in, and logging in and out of each one.
 *
 * One read of /api/connections, which runs no login check: the page shows the last recorded
 * answer with its age, and "Check now" (write mode) asks the tools again. Every login and
 * logout runs in the shared dialog (login_dialog.js). A tool with no way to tell reads
 * "unknown", never logged in or out. */

"use strict";

var CONN_STATES = {
  ready: ["completed", "Logged in"], signed_out: ["failed", "Logged out"], unknown: ["unknown", "Unknown"],
  not_installed: ["unknown", "Not installed"], off: ["cancelled", "Turned off"]
};

/* What needs the user first, then what works, then what nobody is waiting for. */
function connRank(card) {
  if (card.state === "off") return 5;
  if (card.why === "no_check") return 4;
  if (card.state === "signed_out") return card.roles.length || card.fallback_roles.length ? 0 : 3;
  return card.state === "unknown" ? 1 : 2;
}

function connectionsView() {
  render('<header class="lead"><h1 class="visually-hidden">Connections</h1><svg class="bone" height="104" aria-hidden="true">' +
    '<rect width="46%" height="46" rx="10"/><rect y="58" width="60%" height="46" rx="10"/></svg></header>' +
    '<div role="status"><span class="visually-hidden loading">Loading</span></div><svg class="bone" height="150" aria-hidden="true">' +
    '<rect width="49.4%" height="150" rx="18"/><rect x="50.6%" width="49.4%" height="150" rx="18"/></svg>');
  return connLoad();
}

function connLoad() {
  return api("/api/connections").then(connRender, function (err) {
    if (isSuperseded(err)) return;
    if (err.status === 401) { render(tokenRequiredPanel()); return; }
    render('<section class="blank" data-kind="error"><h1 class="visually-hidden">Connections</h1><h2>Your connections could not be read</h2><p>' + esc(apiErrorText(err)) +
      '</p><div class="blank-actions"><button type="button" class="btn btn-primary btn-large" id="conn-retry-load">Try again</button></div></section>');
    el("conn-retry-load").addEventListener("click", connectionsView);
  });
}

function connNames(rows) {
  var names = rows.map(function (c) { return c.name; });
  return names.length < 2 ? names.join("") : names.slice(0, -1).join(", ") + " and " + names[names.length - 1];
}

/* The page's answer in one sentence: how many are logged in, and which one needs the user. */
function connLead(here) {
  var by = function (state) { return here.filter(function (c) { return c.state === state; }); };
  var ready = by("ready"), out = by("signed_out"), unknown = by("unknown");
  if (!here.length) return ["Connect your first subscription.", "Install one of the tools below, then log in here."];
  var first = ready.length === here.length ? (here.length === 1 ? connNames(here) + " is logged in." : "All " + here.length + " are logged in.")
    : ready.length + " of " + here.length + (ready.length === 1 ? " is logged in." : " are logged in.");
  // What no role uses can wait: it is on its card, not in the headline.
  var used = out.filter(function (c) { return c.roles.length || c.fallback_roles.length; });
  var second = used.length ? connNames(used) + (used.length === 1 ? " needs a login." : " need a login.")
    : out.length ? connNames(out) + (out.length === 1 ? " is" : " are") + " logged out."
    : unknown.length ? (unknown.length === 1 ? connNames(unknown) + " is" : unknown.length + " are") + " unknown." : "";
  return [first, second, used.length > 0];
}

function connMeter(left) {
  var width = Math.max(0, Math.min(100, left));
  return '<svg class="fig meter" aria-hidden="true"><rect class="fig-track" width="100%" height="8"/><rect class="' + (left < 25 ? "fig-low" : "fig-fill") +
    '" width="' + width + '%" height="8"/></svg>';
}

function connWindow(minutes, name) {
  if (minutes === 300) return "5 hours";
  if (minutes === 10080) return "this week";
  if (typeof minutes === "number" && minutes > 0) return minutes % 1440 === 0 ? minutes / 1440 + " days" : minutes % 60 === 0 ? minutes / 60 + " hours" : minutes + " minutes";
  return name || "its limit";
}

/* What is left of each limit, with when it was read; "unknown" with the reason otherwise. */
function connLimits(card) {
  var limits = card.limits || {}, windows = (limits.windows || []).filter(function (w) { return typeof w.used_fraction === "number"; });
  var active = (limits.events || []).filter(function (e) { return e.state === "active"; })[0];
  if (active) return '<p class="conn-limit"><span class="state" data-state="paused">Limit reached</span> ' + (active.reset_at ? "Resets " + esc(untilEpochText(active.reset_at)) : "") + "</p>";
  if (!windows.length) {
    return '<p class="conn-limit meta">Limits unknown' + (/no documented/.test(limits.reason || "") ? ": " + esc(card.name) + ' has no command for them. <a href="#/usage">Usage</a> shows what its runs last reported.' : ": not read yet.") + "</p>";
  }
  return windows.map(function (w) {
    var left = Math.max(0, Math.round((1 - w.used_fraction) * 100));
    return '<div class="conn-limit"><p><b>' + left + "% left</b> of " + esc(connWindow(w.window_minutes, w.name)) +
      (w.resets_at ? '<span class="meta"> resets ' + esc(untilEpochText(w.resets_at)) + "</span>" : "") + "</p>" + connMeter(left) + "</div>";
  }).join("") + '<p class="meta">Limits read ' + esc(ageText(limits.age_seconds)) + (limits.status === "stale" ? ", may have changed" : "") + ".</p>";
}

function connWhy(card) {
  var login = card.login || {};
  if (card.state === "signed_out" || card.state === "ready") return "Checked " + ageText(login.age_seconds) + ".";
  if (card.why === "no_check") return card.name + " has no command that tells whether you are logged in.";
  if (card.why === "not_checked") return "Not checked yet. Use Check now.";
  return "The last check gave no answer" + (login.reason ? ": " + login.reason.replace(/`/g, "") : "") + ". Use Check now, or log in again.";
}

function connUsers(card) {
  var out = [];
  if (card.roles.length) out.push("Used by " + card.roles.join(", "));
  if (card.fallback_roles.length) out.push((card.roles.length ? "fallback for " : "Fallback for ") + card.fallback_roles.join(", "));
  return out.length ? out.join("; ") + "." : "No role uses it.";
}

function connButtons(card) {
  var has = card.commands, known = card.state !== "unknown", out = "";
  var button = function (action, label, cls) {
    return '<button type="button" class="btn ' + cls + '" data-conn-act="' + action + '">' + label + '<span class="visually-hidden"> (' + esc(card.name) + ")</span></button>";
  };
  if (!has.login && !has.logout) return "";
  if (card.state !== "ready" && has.login) out += button("login", "Log in", connRank(card) === 0 ? "btn-primary" : "");
  if (card.state === "ready" || (!known && has.logout)) out += button("logout", "Log out", "");
  if (card.state === "ready" && has.login && has.logout) out += button("switch", "Switch account", "btn-quiet");
  return '<div class="conn-actions">' + out + "</div>";
}

/* How to do by hand what no vendor command does; closed until asked for. */
function connManual(card) {
  return ["login", "logout"].filter(function (action) { return !card.commands[action]; }).map(function (action) {
    return '<details class="conn-how"><summary>How to log ' + (action === "login" ? "in" : "out") + "</summary>" + manualHtml(card, action) + "</details>";
  }).join("");
}

function connCard(card) {
  var state = CONN_STATES[card.state], off = card.state === "off";
  return '<section class="conn" data-conn="' + esc(card.id) + '" data-conn-state="' + esc(card.state) + '" aria-label="' + esc(card.name) + '">' +
    '<div class="conn-head"><h2>' + esc(card.name) + "</h2>" + (off ? "" : connButtons(card)) + "</div>" +
    '<p><span class="state" data-state="' + state[0] + '">' + state[1] + '</span> <span class="meta">' +
    (off ? "Turned off in your settings (<code>disabled_runtimes</code>)." : esc(connWhy(card))) + "</span></p>" +
    '<p class="meta">' + esc(connUsers(card)) + (card.note && card.state !== "ready" ? " " + esc(card.note) : "") + "</p>" +
    (card.active.length ? '<p><span class="state" data-state="running">Working now</span> <span class="meta">' + esc(loginRunsText(card.active)) + "</span></p>" : "") +
    (card.state === "ready" || (card.limits && card.limits.windows.length) ? connLimits(card) : "") + (off ? "" : connManual(card)) + "</section>";
}

function connInstall(card) {
  // Its own tool may be here while the connector Garuda starts it through is not.
  var missing = card.can_log_in ? "Its connector for Garuda is not installed" : "Not installed";
  return '<li data-conn="' + esc(card.id) + '" data-conn-state="not_installed"><details class="conn-how"><summary><b>' + esc(card.name) + '</b> <span class="meta">' +
    esc(card.roles.length ? missing + ". " + connUsers(card) : missing) + "</span></summary>" + installHtml(card) +
    (card.can_log_in ? "<p>" + esc(card.name) + " itself is here, so you can already log in.</p>" + connButtons(Object.assign({}, card, { state: card.login.state === "authenticated" ? "ready" : "unknown" })) : "") +
    connManual(card) + "</details></li>";
}

function connKey(row) {
  var ready = row.state === "ready", missing = row.state === "missing_key", names = row.names.join(" or ");
  var title = row.via === "api_base" ? "Own endpoint" : names ? row.names[0].replace(/_API_KEY$/, "").replace(/_/g, " ").toLowerCase().replace(/\b[a-z]/g, function (c) { return c.toUpperCase(); }) + " API key" : "Model key";
  return '<section class="conn" data-conn-key="' + esc(names) + '" data-conn-state="' + (ready ? "ready" : missing ? "signed_out" : "unknown") + '" aria-label="' + esc(title) + '"><div class="conn-head"><h2>' + esc(title) + "</h2></div>" +
    '<p><span class="state" data-state="' + (ready ? "completed" : missing ? "failed" : "unknown") + '">' +
    (row.via === "api_base" ? "Set up" : ready ? "Key is set" : missing ? "Key is not set" : "Unknown") + '</span> <span class="meta">' +
    (row.via === "api_base" ? "Calls " + esc(row.endpoint || "your endpoint") + "." : names ? "Garuda looks for " + row.names.map(function (n) { return "<code>" + esc(n) + "</code>"; }).join(" or ") + "." : "Garuda does not know which key this provider needs.") + "</span></p>" +
    '<p class="meta">For ' + esc(row.models.slice(0, 3).join(", ")) + (row.models.length > 3 ? " and " + (row.models.length - 3) + " more" : "") + ". Pays per use.</p>" +
    (missing ? '<details class="conn-how"><summary>How to set it</summary><p>In the terminal where you start Garuda, put your own key in this line, then start the dashboard again. Never paste a key into this page.</p>' +
      commandLine("export " + row.names[0] + "=your-key") + commandLine("garuda web") + "</details>" : "") + "</section>";
}

function connRoles(payload) {
  if (!payload.roles.length) {
    return '<p class="meta">' + (payload.config_error ? "Your configuration could not be read: " + esc(payload.config_error) : "No roles yet. This writes a first set for you to look at:") + "</p>" +
      (payload.config_error ? "" : commandLine("garuda init"));
  }
  var name = function (rid) {
    var card = payload.connections.filter(function (c) { return c.id === rid; })[0];
    return card ? card.name : rid === "native" ? "Garuda" : rid;
  };
  var runs = function (spec) { return esc(name(spec.harness)) + (spec.model_id ? ', <span class="mono">' + esc(spec.model_id) + "</span>" : ", its own default model"); };
  return '<div class="table-wrap"><table class="table-stack conn-roles"><thead><tr><th>Role</th><th>Runs on</th><th>If that is not available</th></tr></thead><tbody>' +
    payload.roles.map(function (role) {
      return "<tr><td><b>" + esc(role.role) + "</b></td><td>" + runs(role) + "</td><td>" + (role.fallback.map(runs).join("<br>") || '<span class="meta">nothing else</span>') + "</td></tr>";
    }).join("") + "</tbody></table></div>";
}

function connRender(payload) {
  var here = payload.connections.filter(function (c) { return c.state !== "not_installed"; });
  var away = payload.connections.filter(function (c) { return c.state === "not_installed"; });
  var counted = here.filter(function (c) { return c.state !== "off"; }), lead = connLead(counted);
  here.sort(function (a, b) { return connRank(a) - connRank(b) || (b.roles.length > 0) - (a.roles.length > 0) || (a.name < b.name ? -1 : 1); });
  away.sort(function (a, b) { return b.roles.length - a.roles.length || (a.name < b.name ? -1 : 1); });
  render('<header class="lead conn-lead"><h1 class="lead-line"><span>' + esc(lead[0]) + "</span>" + (lead[1] ? " <span" + (lead[2] ? "" : ' class="quiet"') + ">" + esc(lead[1]) + "</span>" : "") + "</h1>" +
    (payload.can_write && here.length ? '<div class="conn-check"><button type="button" class="btn" id="conn-check">Check now</button><span class="meta" id="conn-check-note" role="status"></span></div>' : "") + "</header>" +
    (payload.can_write ? "" : '<section class="notice" id="conn-readonly"><div class="notice-title">You can look, but not log in or out</div><div class="notice-body"><p>This dashboard was started in read-only mode. Stop it, then start it again without <code>--read-only</code>:</p>' + commandLine("garuda web") + "</div></section>") +
    (here.length ? '<div class="conns" id="conn-cards">' + here.map(connCard).join("") + "</div>" : "") +
    (away.length ? '<section class="conn-section"><div class="section-head"><h2>Not on this computer</h2></div><ul class="conn-away">' + away.map(connInstall).join("") + "</ul></section>" : "") +
    '<section class="conn-section" id="conn-keys"><div class="section-head"><h2>API keys</h2><span class="meta">for Garuda\'s own models</span></div>' +
    (payload.keys.length ? '<div class="conns">' + payload.keys.map(connKey).join("") + "</div>" : '<p class="meta">' + esc(payload.keys_error || "No model is set up for Garuda's own agent.") + "</p>") + "</section>" +
    '<section class="conn-section"><div class="section-head"><h2>Which model each role uses</h2></div>' + connRoles(payload) + "</section>" +
    '<p class="conn-more meta"><a href="#/providers">Limits in detail</a> <a href="#/runtimes">Versions and capabilities</a> <a href="#/setup">Check the whole setup</a></p>');
  view().querySelectorAll("[data-conn-act]").forEach(function (button) {
    button.addEventListener("click", function () {
      var id = button.closest("[data-conn]").getAttribute("data-conn");
      openLogin(id, { action: button.getAttribute("data-conn-act"), name: payload.connections.filter(function (c) { return c.id === id; })[0].name, onDone: connReload });
    });
  });
  var check = el("conn-check");
  if (check) check.addEventListener("click", function () {
    guardAction(check, function () {
      var here = viewGuard();
      return api("/api/providers/refresh", { method: "POST", body: {} }).then(function () { return here() && connLoad(); }).then(function () {
        if (el("conn-check")) { el("conn-check").focus(); el("conn-check-note").textContent = "Checked just now."; }
      });
    }, { busy: "Checking", errorTarget: "conn-check-note" });
  });
}

/* A command ended behind the dialog: draw what is true now. */
function connReload() {
  if (/^#\/connections(?:$|\?)/.test(location.hash || "")) connLoad();
}
