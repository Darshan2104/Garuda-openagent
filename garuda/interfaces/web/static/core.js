/* Shared helpers. Loaded first; everything else assumes these globals.
 *
 * No modules, no build step, one global scope — the same posture as the rest of this
 * package's zero-dependency approach. */

"use strict";

/* --- token bootstrap ------------------------------------------------------
 * The token and the route both live in the hash, so the token occupies it for
 * exactly one tick before being swapped for the real route — at load here, and on every
 * later hash change in router.js: pasting the printed `#t=…` URL into an open tab is a
 * same-document hash change, not a page load. location.replace() keeps the token out of
 * the address bar and out of history.
 *
 * sessionStorage, not localStorage: per-tab, and it does not persist for whatever
 * else binds this port next week. A tab opened from history therefore has no token
 * and is told to relaunch, which is the fail-closed outcome. */

var TOKEN = "";
try { TOKEN = sessionStorage.getItem("garuda_token") || ""; } catch (e) { TOKEN = ""; }

function setToken(token) {
  TOKEN = token;
  try { sessionStorage.setItem("garuda_token", token); } catch (e) { /* this tab only */ }
}

/* The token in a `#t=…` hash, or null when the hash carries none. */
function hashToken(hash) {
  if ((hash || "").indexOf("#t=") !== 0) return null;
  var token = hash.slice(3);
  try { token = decodeURIComponent(token); } catch (e) { /* keep it as typed */ }
  return token;
}

/* Where to go once a token arrives: the page that lost its token, else the overview. */
function takeReturnRoute() {
  var route = "";
  try {
    route = sessionStorage.getItem("garuda_return") || "";
    sessionStorage.removeItem("garuda_return");
  } catch (e) { route = ""; }
  return route.indexOf("#/") === 0 ? route : "#/";
}

if (hashToken(location.hash) !== null) {
  setToken(hashToken(location.hash));
  location.replace(takeReturnRoute());
}

var STATE = {
  health: null, runs: [], run: null, config: null, poller: null, filters: {},
  // The live tail\'s state object, checked by identity so a late poll can tell it belongs to
  // a view that has since been replaced.
  live: null, chat: null, raw: null, openTurns: null
};

/* --- navigation generation ------------------------------------------------
 * Every navigation (router.js navigate()) starts a new generation. A GET the previous view
 * still had in flight — answered after the view that asked is gone — rejects with a
 * `Superseded` error (code "superseded"). It is not aborted: an aborted request is a failed
 * request in every log and check that watches them, for no gain at this scale. Every promise
 * settles: a Poller's call returns and its next tick runs, a chain's cleanup runs. What must
 * not happen is the old view painting over the new one, so every error path starts with
 * `if (isSuperseded(err)) return;` and success paths never see a superseded read. Writes
 * (any non-GET) settle normally.
 *
 * {keep: true} keeps a GET out of this (the nav badge, boot, a chat's heartbeat): an
 * optimisation for reads that truly outlive their view, not something correctness needs.
 *
 * viewGuard() returns a function that stays true while the view that called it is the one
 * on screen; check it before touching the DOM after anything asynchronous that is not a
 * GET through api() (a timer, a write's response, a chained re-render). */

var NAVIGATION = { generation: 0 };

function beginNavigation() {
  NAVIGATION.generation += 1;
}

function viewGuard() {
  var generation = NAVIGATION.generation;
  return function () { return generation === NAVIGATION.generation; };
}

function supersededError() {
  var err = new Error("Superseded by a navigation");
  err.name = "Superseded";
  err.code = "superseded";
  err.status = 0;
  return err;
}

/* True for a read the user navigated away from: ignore it, silently. */
function isSuperseded(err) {
  return !!err && err.code === "superseded";
}

// A superseded read nobody handled is not an error worth a console line. (Guarded: the
// static tests run this file in a bare VM context.)
if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("unhandledrejection", function (event) {
    if (isSuperseded(event.reason)) event.preventDefault();
  });
}

/* --- fetch ---------------------------------------------------------------- */

function api(path, opts) {
  opts = opts || {};
  var method = opts.method || "GET";
  var tied = method === "GET" && !opts.keep;
  var current = tied ? viewGuard() : function () { return true; };
  // While the dashboard is unreachable, one backed-off probe asks for everyone: a read fails
  // here without a request, so N pollers do not become N retry loops against a dead server.
  // A view's own backoff still runs on these failures; onReconnect() is the all-clear.
  // Writes still go out (a user's click is worth one real attempt, and its success ends
  // the outage early).
  if (CONNECTION.down && method === "GET") return Promise.reject(connectionDownError());
  var headers = { "X-Garuda-Token": TOKEN };
  if (opts.body) headers["Content-Type"] = "application/json";
  return fetch(path, {
    method: method,
    headers: headers,
    body: opts.body ? JSON.stringify(opts.body) : undefined
  }).then(function (response) {
    if (!current()) throw supersededError();
    return response.text().then(function (text) {
      if (!current()) throw supersededError();
      var payload = null;
      try { payload = text ? JSON.parse(text) : null; } catch (e) { payload = null; }
      if (response.ok) {
        if (CONNECTION.down) connectionRestored();
        return payload;
      }
      var err = new Error((payload && payload.error && payload.error.message) || response.statusText);
      err.code = (payload && payload.error && payload.error.code) || "unavailable";
      err.status = response.status;
      if (isConnectionLimit(response, payload)) {
        err.code = "too_many_connections";
        err.retryAfter = retryAfterSeconds(response);
        err.message = TOO_MANY_TABS;
        connectionLost(err);
      } else {
        if (CONNECTION.down) connectionRestored();
        if (response.status === 401) confirmAuthLost();
      }
      throw err;
    }, function () {
      throw current() ? unreachableError() : supersededError();
    });
  }, function () {
    // Failed after a navigation: the view that asked is gone.
    if (!current()) throw supersededError();
    // fetch() rejects only when no response arrived: the server is down or unreachable. The
    // browser's own words ("Failed to fetch", "Load failed") say nothing a user can act on.
    throw unreachableError();
  });
}

function connectionDownError() {
  var tabs = CONNECTION.reason === "too_many_connections";
  var err = new Error(tabs ? TOO_MANY_TABS : UNREACHABLE);
  err.code = tabs ? "too_many_connections" : "network";
  err.status = 0;
  return err;
}

function unreachableError() {
  var err = new Error(UNREACHABLE);
  err.code = "network";
  err.status = 0;
  connectionLost(err);
  return err;
}

/* --- DOM ----------------------------------------------------------------- */

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

/* Escaped text whose `backticked` spans read as code: server messages and fixes name commands
 * that way ("Create one with `garuda init`."), and a literal backtick on a card is noise. */
function codeText(value) {
  return esc(value).replace(/`([^`]+)`/g, "<code>$1</code>");
}

/* A provider error as one short line, with anything that looks like a credential removed: a
 * failed model call's text is the provider's own and may echo a key, a bearer token or a
 * credentialed URL. "AuthenticationError: litellm.AuthenticationError: AuthenticationError:
 * OpenrouterException - {"error":{"message":"…"}}" reads as "AuthenticationError:
 * OpenrouterException - …". The full record stays in the session's own files. */
function shortErrorText(value, limit) {
  var text = String(value === null || value === undefined ? "" : value).split(/\r?\n/)[0];
  text = text
    .replace(/\b(sk|pk|rk)-[A-Za-z0-9_-]{6,}/g, "$1-…")
    .replace(/\b(Bearer|Basic)\s+[A-Za-z0-9._~+\/=-]+/gi, "$1 [redacted]")
    .replace(/(:\/\/)[^\/\s:@]+:[^\/\s@]+@/g, "$1[redacted]@")
    .replace(/((?:api[_-]?key|access[_-]?token|token|secret|password|authorization)["']?\s*[:=]\s*["']?)[^\s"',}&]+/gi, "$1[redacted]")
    .replace(/[A-Za-z0-9_+=-]{40,}/g, "[redacted]")
    .replace(/\blitellm\./g, "")
    .replace(/\b(\w+(?:Error|Exception)): (?:\1: )+/g, "$1: ");
  var message = text.match(/"message"\s*:\s*"([^"]+)"/);
  var brace = text.indexOf("{");
  if (message && brace !== -1) text = text.slice(0, brace) + message[1];
  text = text.replace(/\s+/g, " ").trim();
  return fmt.truncate(text, limit || 200);
}

function el(id) { return document.getElementById(id); }

function view() { return el("view"); }

/* Draw a page, and name the browser tab after its heading ("Runs", a run's task). */
function render(html) {
  var node = view();
  node.innerHTML = html;
  var heading = node.querySelector ? node.querySelector("h1") : null;
  if (heading) setPageTitle(heading.textContent);
}

function setPageTitle(name) {
  document.title = (name ? fmt.truncate(name, 60) + " · " : "") + "Garuda";
}

function toast(message) {
  var node = el("toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(function () { node.hidden = true; }, 4200);
}

/* --- formatting ---------------------------------------------------------- */

var fmt = {
  cost: function (value) {
    if (value === null || value === undefined) return "—";
    if (value === 0) return "$0";
    return value < 0.01 ? "$" + value.toFixed(5) : "$" + value.toFixed(4);
  },
  tokens: function (value) {
    if (value === null || value === undefined) return "—";
    if (value >= 1000000) return (value / 1000000).toFixed(1) + "M";
    if (value >= 1000) return (value / 1000).toFixed(1) + "k";
    return String(value);
  },
  duration: function (ms) {
    if (ms === null || ms === undefined) return "—";
    if (ms < 1000) return Math.round(ms) + "ms";
    if (ms < 59950) return (ms / 1000).toFixed(1) + "s";
    var total = Math.round(ms / 1000);  // rounded first, so 39m 59.9s is "40m", not "39m 60s"
    var minutes = Math.floor(total / 60);
    var seconds = total % 60;
    return minutes + "m" + (seconds ? " " + seconds + "s" : "");
  },
  when: function (iso) {
    if (!iso) return "—";
    var then = new Date(iso);
    if (isNaN(then.getTime())) return "—";
    var seconds = (Date.now() - then.getTime()) / 1000;
    if (seconds < 60) return "just now";
    if (seconds < 3600) return Math.floor(seconds / 60) + "m ago";
    if (seconds < 86400) return Math.floor(seconds / 3600) + "h ago";
    if (seconds < 604800) return Math.floor(seconds / 86400) + "d ago";
    return then.toISOString().slice(0, 10);
  },
  bytes: function (value) {
    if (value === null || value === undefined) return "—";
    if (value >= 1048576) return (value / 1048576).toFixed(1) + " MB";
    if (value >= 1024) return Math.round(value / 1024) + " KB";
    return value + " B";
  },
  num: function (value) {
    if (value === null || value === undefined) return "—";
    return String(value);
  },
  /* Keeps the end of a path, which is the part that tells two workspaces apart. */
  tail: function (text, limit) {
    text = text === null || text === undefined ? "" : String(text);
    return text.length > limit ? "…" + text.slice(text.length - limit + 1) : text;
  },
  truncate: function (text, limit) {
    text = text === null || text === undefined ? "" : String(text);
    return text.length > limit ? text.slice(0, limit - 1) + "…" : text;
  }
};

/* Every legacy `status` word a session record carries, by meaning: a native run writes
 * `success`, an external harness or a flow `completed`, a dashboard chat `finished` — one
 * outcome, three words. Anything else (queued, cancelled, a word from a newer writer) stays
 * the neutral colour rather than claiming success or failure. */
var STATUS_PILL = { success: "success", completed: "success", finished: "success",
                    failed: "failed", refused: "failed", running: "running" };

/* A harness login reading, always with when it was taken: a check days old must not read
 * as current. Runtimes, Providers and Setup all render the same record through this. */
/* An age in seconds as "just now", "5m ago", "3h ago" or "3d ago"; "unknown" when absent. */
function ageText(seconds) {
  if (typeof seconds !== "number" || !isFinite(seconds)) return "unknown";
  if (seconds < 60) return "just now";
  if (seconds < 3600) return Math.floor(seconds / 60) + "m ago";
  if (seconds < 86400) return Math.floor(seconds / 3600) + "h ago";
  return Math.floor(seconds / 86400) + "d ago";
}

/* A future epoch-seconds time as "in 3h"; a past one as "3h ago" (via ageText). */
function untilEpochText(epochSeconds) {
  var seconds = epochSeconds - Date.now() / 1000;
  if (seconds <= 0) return ageText(-seconds);
  return seconds < 60 ? "in under a minute" : "in " + ageText(seconds).replace(/ ago$/, "");
}

function loginAge(check) {
  if (check && check.state === "no_probe") return "no documented status command";
  if (!check || typeof check.age_seconds !== "number") return "never checked";
  return "checked " + ageText(check.age_seconds);
}

function loginPill(check) {
  var state = (check && check.state) || "not_checked";
  var cls = state === "authenticated" ? "success" : (state === "logged_out" ? "failed" : "unknown");
  var why = check && check.reason ? ' title="' + esc(check.reason) + '"' : "";
  return '<span class="pill ' + cls + '"' + why + ' data-login="' + esc(state) + '">login: ' + esc(state.replace(/_/g, " ")) +
         "</span> " + '<span class="stat-sub login-age">' + esc(loginAge(check)) + "</span>";
}

function statusPill(status) {
  var cls = STATUS_PILL[status] || "unknown";
  return '<span class="pill ' + cls + '" data-status="' + esc(status || "") + '">' + esc(status || "?") + "</span>";
}

/* --- polling -------------------------------------------------------------
 * A setTimeout chain, never setInterval: a slow poll must not stack requests
 * behind itself. One call in flight at a time: `now()` (and a tab becoming
 * visible) during a call does not start a second one — it runs the next call as
 * soon as this one settles. Two calls in flight both read the same cursor, and
 * each used to schedule its own successor, so one visibility change doubled the
 * poll for the rest of the view's life.
 *
 * Pauses while the tab is hidden: nobody is looking, so ordinary views stop
 * fetching. A poll that is also a heartbeat — the chat's, which keeps a parked
 * approval alive — passes `keepAliveHidden`, a predicate; while it returns true
 * the poll keeps running in a hidden tab at `hiddenInterval` (browsers throttle
 * hidden-tab timers anyway, so asking for less than a few seconds buys nothing). */

function Poller(fn, intervalMs, options) {
  options = options || {};
  this.fn = fn;
  this.base = intervalMs;
  this.interval = intervalMs;
  this.hiddenInterval = options.hiddenInterval || intervalMs;
  this.keepAliveHidden = options.keepAliveHidden || null;
  this.timer = null;
  this.stopped = false;
  this.running = false;
  this.again = false;
  this.inflight = null;
  var self = this;
  this._onVisible = function () {
    if (!document.hidden) {
      if (!self.stopped) self.tick();
    } else if (self._paused()) {
      clearTimeout(self.timer);
    }
  };
  document.addEventListener("visibilitychange", this._onVisible);
}

Poller.prototype._paused = function () {
  return !!document.hidden && !(this.keepAliveHidden && this.keepAliveHidden());
};

Poller.prototype.tick = function () {
  var self = this;
  clearTimeout(this.timer);
  this.timer = null;
  if (this.stopped || this._paused()) return;
  if (this.running) { this.again = true; return; }
  this.running = true;
  var result;
  try { result = this.fn(); } catch (err) { result = null; }
  this.inflight = Promise.resolve(result).catch(function () { /* handled by the caller */ }).then(function () {
    self.running = false;
    self.inflight = null;
    if (self.stopped) return;
    if (self.again) { self.again = false; self.tick(); return; }
    var delay = document.hidden ? Math.max(self.interval, self.hiddenInterval) : self.interval;
    self.timer = setTimeout(function () { self.tick(); }, delay);
  });
};

/* Resolves once no call is in flight. After `stop()`, that means nothing more will be sent:
 * what a caller about to delete the thing being polled needs to wait for. */
Poller.prototype.idle = function () { return this.inflight || Promise.resolve(); };

/* Poll as soon as possible without overlapping the call in flight. */
Poller.prototype.now = function () { this.tick(); return this; };

Poller.prototype.start = function () { this.stopped = false; this.tick(); return this; };

Poller.prototype.stop = function () {
  this.stopped = true;
  this.again = false;
  clearTimeout(this.timer);
  document.removeEventListener("visibilitychange", this._onVisible);
};

/* --- theme -------------------------------------------------------------- */

function initTheme() {
  var stored = localStorage.getItem("garuda_theme");
  if (stored) document.documentElement.setAttribute("data-theme", stored);
  el("theme-toggle").addEventListener("click", toggleTheme);
}

function toggleTheme() {
  var current = document.documentElement.getAttribute("data-theme");
  if (!current) {
    current = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  var next = current === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("garuda_theme", next);
}

/* --- phone tables ------------------------------------------------------------------
 * A .table-stack table becomes a card of labelled cells at phone width (app.css). A cell
 * without its own data-th takes its column header's text, so a renderer only adds the class;
 * labelled once per render, by a light observer of the view. */

function labelStackTables(root) {
  if (!root || !root.querySelectorAll) return;
  root.querySelectorAll("table.table-stack").forEach(function (table) {
    var heads = Array.prototype.map.call(table.querySelectorAll("thead th"), function (th) {
      return th.textContent.trim();
    });
    if (!heads.length) return;
    table.querySelectorAll("tbody tr, tfoot tr").forEach(function (tr) {
      var column = 0;
      Array.prototype.forEach.call(tr.children, function (cell) {
        if (!cell.hasAttribute("data-th") && heads[column]) cell.setAttribute("data-th", heads[column]);
        column += cell.colSpan || 1;
      });
    });
  });
}

if (typeof MutationObserver !== "undefined" && typeof document !== "undefined" && document.getElementById) {
  (function () {
    var pending = false;
    var watch = function () {
      var root = document.getElementById("view");
      if (!root) return;
      new MutationObserver(function () {
        if (pending) return;
        pending = true;
        (window.requestAnimationFrame || setTimeout)(function () { pending = false; labelStackTables(root); });
      }).observe(root, { childList: true, subtree: true });
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watch);
    else watch();
  })();
}

/* --- sessions a list could not read -------------------------------------------------
 * A list route skips a session whose record is damaged instead of failing (and says so
 * in `unreadable_sessions`), so one bad directory cannot hide every other run. The page
 * says how many were left out rather than silently showing fewer; the ids are in the
 * tooltip and the server log has the reason. */

function unreadableNote(payload) {
  var info = payload && payload.unreadable_sessions;
  var count = info && typeof info.count === "number" ? info.count : 0;
  if (count < 1) return "";
  var ids = Array.isArray(info.ids) ? info.ids : [];
  var busy = Array.isArray(info.being_written) ? info.being_written : [];
  // Each named id links to its session page, which says in one sentence what is wrong.
  var links = ids.map(function (id) {
    return '<a class="unreadable-id" href="#/sessions/' + encodeURIComponent(id) + '"><code>' + esc(id) + "</code></a>" +
      (busy.indexOf(id) >= 0 ? ' <span class="stat-sub">(being written)</span>' : "");
  }).join(", ");
  return '<div class="notice unreadable-note" role="status">' +
    esc(count + (count === 1 ? " session" : " sessions") + " could not be read") +
    '<span class="notice-body"> — left out of this list' + (links ? ": " + links : "") +
    (count > ids.length ? " and " + esc(count - ids.length) + " more" : "") +
    ". Open one to see what is wrong with its record.</span></div>";
}

/* --- lost or missing token --------------------------------------------------
 * Any 401 means this tab's token is not the running dashboard's: it never had one, or the
 * dashboard restarted with a new one. One full-page state for both, with a field to paste
 * the printed link into (router.js handles it), since a hard reload was the only other way
 * to replace a token sessionStorage still holds. */

function tokenRequiredPanel() {
  return (
    '<div class="empty token-panel" id="token-panel">' +
    "<p><strong>" + (TOKEN
      ? "This dashboard was restarted or the link expired — open the new link printed by <code>garuda web</code>"
      : "This dashboard needs its link — open the one printed by <code>garuda web</code>") + "</strong></p>" +
    "<p>Or paste that link here (it ends in <code>#t=…</code>):</p>" +
    '<form id="token-form" class="token-form" autocomplete="off">' +
    '<input type="text" id="token-input" spellcheck="false" aria-label="Dashboard link printed by garuda web"' +
    ' placeholder="http://127.0.0.1:…/#t=…">' +
    '<button type="submit" class="btn btn-primary">Open</button></form>' +
    '<p class="stat-sub" id="token-error" role="alert"></p>' +
    "</div>"
  );
}

/* A 401 from one request is confirmed with /api/health before the whole page is replaced:
 * a refused token fails every route, so health refuses it too; anything narrower stays that
 * view's to report (the session tail says so in its own status line). */
var AUTH_CHECK = { running: false };

function confirmAuthLost() {
  if (AUTH_CHECK.running || el("token-panel")) return;
  AUTH_CHECK.running = true;
  fetch("/api/health", { headers: { "X-Garuda-Token": TOKEN }, cache: "no-store" }).then(function (response) {
    AUTH_CHECK.running = false;
    if (response.status === 401) authLost();
  }, function () { AUTH_CHECK.running = false; });
}

/* Show the token state once, remembering the page to come back to. */
function authLost() {
  if (el("token-panel")) return;
  var hash = location.hash || "";
  if (hash.indexOf("#/") === 0) {
    try { sessionStorage.setItem("garuda_return", hash); } catch (e) { /* back to the overview */ }
  }
  render(tokenRequiredPanel());
}

/* --- connection ------------------------------------------------------------
 * One banner for the whole app when the dashboard cannot be reached (the server stopped, or
 * it refuses connections because too many tabs are open). A light /api/health probe retries
 * with exponential backoff, capped at 30 s and never sooner than a Retry-After; when it
 * answers, the banner clears itself and every onReconnect() callback runs (the router's
 * refreshes the current view). api() reports failures here itself, so a view renders
 * `err.message` (or apiErrorText(err)) and never needs its own banner or retry loop.
 *
 * A request that got no answer is first confirmed with one probe: only when /api/health
 * fails too is the dashboard declared unreachable (banner, reads fail fast, one backed-off
 * probe). If the probe answers, the failure was that one request's, and the view's own
 * backoff handles it — declaring an outage there, and a reconnect a moment later, made a
 * view that kept failing retry in a tight loop. A connection-limit 503 is the server's own
 * word, so it is declared at once. */

var UNREACHABLE = "Can’t reach the dashboard — is `garuda web` still running?";
var TOO_MANY_TABS = "Too many open dashboard tabs — the dashboard serves at most 32 connections at once; close some tabs.";
var PROBE_MAX_MS = 30000;
var CONNECTION = { down: false, checking: false, attempt: 0, delay: 0, timer: null, listeners: [],
                   probing: false, nudged: false };

/* The server's connection-limit refusal: a 503 without a route's error envelope, or with a
 * Retry-After. A route that 503s (read-only, no flow gateway) answers in its envelope. */
function isConnectionLimit(response, payload) {
  return response.status === 503 &&
    (!(payload && payload.error) || !!retryAfterHeader(response));
}

function retryAfterHeader(response) {
  return response.headers && typeof response.headers.get === "function" ? response.headers.get("Retry-After") : null;
}

function retryAfterSeconds(response) {
  var value = Number(retryAfterHeader(response));
  return isFinite(value) && value > 0 ? value : 0;
}

/* Whether `err` (from api()) is about the connection rather than the request. */
function isConnectionError(err) {
  return !!err && (err.code === "network" || err.code === "too_many_connections");
}

/* A request failure as one line: the server's message and its error code. */
function apiErrorText(err) {
  if (!err) return "Request failed";
  if (isConnectionError(err) || !err.code) return String(err.message || "Request failed");
  return err.message + " (" + err.code + (err.status ? ", HTTP " + err.status : "") + ")";
}

/* Run `fn` each time the dashboard becomes reachable again. Returns an unsubscribe. */
function onReconnect(fn) {
  CONNECTION.listeners.push(fn);
  return function () {
    CONNECTION.listeners = CONNECTION.listeners.filter(function (other) { return other !== fn; });
  };
}

function connectionLost(err) {
  if (err && err.code === "too_many_connections") { declareDown(err); return; }
  if (CONNECTION.down || CONNECTION.checking) return;
  CONNECTION.checking = true;
  fetch("/api/health", { headers: { "X-Garuda-Token": TOKEN }, cache: "no-store" }).then(function (response) {
    CONNECTION.checking = false;
    if (isConnectionLimit(response, null)) {
      declareDown({ code: "too_many_connections", retryAfter: retryAfterSeconds(response) });
    } else if (response.status === 401) {
      authLost();
    }
  }, function () {
    CONNECTION.checking = false;
    declareDown(err);
  });
}

function declareDown(err) {
  CONNECTION.reason = (err && err.code) || "network";
  showConnectionBanner(err);
  if (CONNECTION.down) return;
  CONNECTION.down = true;
  CONNECTION.attempt = 0;
  scheduleProbe(err && err.retryAfter);
}

function scheduleProbe(retryAfter) {
  clearTimeout(CONNECTION.timer);
  CONNECTION.nudged = false;  // this backoff step may be cut short once
  var delay = Math.min(1000 * Math.pow(2, CONNECTION.attempt), PROBE_MAX_MS);
  if (retryAfter) delay = Math.max(delay, retryAfter * 1000);
  CONNECTION.attempt += 1;
  CONNECTION.delay = delay;
  CONNECTION.timer = setTimeout(function () { CONNECTION.timer = null; probeConnection(); }, delay);
}

/* One probe at a time. `eager`: the user came back (below) and this probe cuts the current
 * backoff step short; if the dashboard is still down, the step's own timer still runs, so
 * the backoff goes on as before instead of restarting. */
function probeConnection(eager) {
  if (!CONNECTION.down || CONNECTION.probing) return;
  if (!eager) clearTimeout(CONNECTION.timer);
  CONNECTION.probing = true;
  fetch("/api/health", { headers: { "X-Garuda-Token": TOKEN }, cache: "no-store" }).then(function (response) {
    CONNECTION.probing = false;
    if (isConnectionLimit(response, null)) {
      var err = { code: "too_many_connections", retryAfter: retryAfterSeconds(response) };
      CONNECTION.reason = err.code;
      showConnectionBanner(err);
      scheduleProbe(err.retryAfter);
      return;
    }
    connectionRestored();
    if (response.status === 401) authLost();
  }, function () {
    CONNECTION.probing = false;
    CONNECTION.reason = "network";
    showConnectionBanner({ code: "network" });
    // The backoff goes on: a regular probe reschedules; an eager one only when no step is
    // pending (the step it cut short fired while it was in flight).
    if (!eager || !CONNECTION.timer) scheduleProbe();
  });
}

/* While the dashboard is believed down, the user coming back to the tab (it is shown again,
 * the window is focused, the network is back) probes at once instead of waiting out the
 * backoff, which can be 30 s after a restart. At most one such probe per backoff step and
 * one probe in flight, so repeated focus events cannot become a hot loop. Retry, an
 * explicit click, always probes (one in flight). */
function probeWhenBack() {
  if (!CONNECTION.down || CONNECTION.probing || CONNECTION.nudged) return;
  CONNECTION.nudged = true;
  probeConnection(true);
}

function retryConnection() {
  probeConnection(true);
}

if (typeof window !== "undefined" && window.addEventListener) {
  document.addEventListener("visibilitychange", function () { if (!document.hidden) probeWhenBack(); });
  window.addEventListener("focus", probeWhenBack);
  window.addEventListener("online", probeWhenBack);
}

function connectionRestored() {
  if (!CONNECTION.down) return;
  CONNECTION.down = false;
  clearTimeout(CONNECTION.timer);
  var banner = el("conn-banner");
  if (banner) banner.hidden = true;
  CONNECTION.listeners.slice().forEach(function (fn) {
    try { fn(); } catch (e) { /* one listener must not stop the rest */ }
  });
}

function showConnectionBanner(err) {
  var banner = el("conn-banner");
  if (!banner) return;
  var tabs = err && err.code === "too_many_connections";
  el("conn-banner-text").textContent = (tabs ? TOO_MANY_TABS : UNREACHABLE) + " Retrying…";
  banner.setAttribute("data-reason", tabs ? "too_many_connections" : "network");
  banner.hidden = false;
}

/* --- write actions -----------------------------------------------------------
 * guardAction(button, fn, {confirm, busy, errorTarget}) runs one write behind a button: it
 * asks `confirm` first when given, disables the button and shows "working…" (or `busy`)
 * until the promise `fn` returns settles, so a double-click sends one request, then
 * restores the button. A failure is shown with the server's message and error code, in
 * `errorTarget` (an element or its id) or else a toast, and resolves to undefined; success
 * resolves to what `fn` returned. */

function guardAction(button, fn, options) {
  options = options || {};
  if (!button || button.disabled || button.getAttribute("aria-busy") === "true") return Promise.resolve(undefined);
  if (options.confirm && !window.confirm(options.confirm)) return Promise.resolve(undefined);
  var label = button.innerHTML;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.textContent = options.busy || "working…";
  function restore() {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.innerHTML = label;
  }
  return Promise.resolve().then(fn).then(function (value) {
    restore();
    return value;
  }, function (err) {
    restore();
    if (isSuperseded(err)) return undefined;  // the page moved on; nothing to report
    var text = apiErrorText(err);
    var target = typeof options.errorTarget === "string" ? el(options.errorTarget) : options.errorTarget;
    if (target) {
      target.innerHTML = '<div class="notice err" role="alert"><div class="notice-title">Request failed</div>' +
        '<div class="notice-body">' + esc(text) + "</div></div>";
    } else {
      toast(text);
    }
    return undefined;
  });
}
