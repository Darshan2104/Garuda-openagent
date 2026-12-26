/* Hash routing. Loaded last; bootstraps the app.
 *
 * Hash rather than the History API: no server-side rewrite rules, the back button is free,
 * and a reload of a deep link cannot 404. One handler, and each navigation tears down the
 * previous view\'s poller before mounting the next — a leaked poller would keep fetching a
 * run nobody is looking at.
 *
 * Starters compile read-only previews. Existing session and trace views show their
 * recorded evidence; navigation also invalidates pending starter requests. */

"use strict";

var ROUTES = [
  [/^#\/(?:overview)?$/, function () { return overviewView(); }],
  [/^#\/starters(?:\/([^/?]+))?(?:\?(.*))?$/, function (m) { return startersView(m[1] ? decodeURIComponent(m[1]) : null, m[2]); }],
  [/^#\/runs\/([^/]+)$/, function (m) { return runDetailView(decodeURIComponent(m[1])); }],
  // A list page's filters ride in its query (routeParams() below), so a filtered list
  // survives a reload, can be shared, and back/forward steps through it.
  [/^#\/runs(?:\?.*)?$/, function () { return runsView(); }],
  // `?operation=<uuid>`: a dashboard start landed here; the page shows that operation too.
  [/^#\/sessions\/([^/?]+)(?:\?.*)?$/, function (m) { return sessionDetailView(decodeURIComponent(m[1])); }],
  [/^#\/flows(?:\?.*)?$/, function () { return flowsView(); }],
  [/^#\/flows\/([^/?]+)(?:\?.*)?$/, function (m) { return flowDetailView(decodeURIComponent(m[1])); }],
  [/^#\/activity(?:\?.*)?$/, function () { return activityView(); }],
  // The old Sessions list: the same list, with its filters carried over.
  [/^#\/sessions(?:\?.*)?$/, function () { return sessionsLink(); }],
  [/^#\/inbox$/, function () { return inboxView(); }],
  [/^#\/providers$/, function () { return providersView(); }],
  [/^#\/setup$/, function () { return setupView(); }],
  [/^#\/usage(?:\?range=([0-9a-z]+))?$/, function (m) { return usageView(m[1]); }],
  [/^#\/runtimes$/, function () { return runtimesView(); }],
  [/^#\/chat$/, function () { return chatView(); }],
  // The places without a page of their own yet lead to the first page inside them. The issue
  // that builds the page replaces its line here (#1274 Start and Connections).
  [/^#\/(?:start|connections)(?:\?.*)?$/, function () { return openPlace(); }]
];

/* `#/start` and the like: go to the page the place's link names, without a history entry. */
function openPlace() {
  var link = placeOf(routeSection(location.hash));
  location.replace(link.getAttribute("href"));
}

function navigate() {
  // stopLive() clears STATE.live as well as the poller: an in-flight poll checks that
  // reference to decide whether its response is still wanted, so leaving it set lets a late
  // response render into the view that replaced it. leaveChat() unmounts the chat but keeps
  // its heartbeat while a turn runs or an approval waits: the chat lives on the server either
  // way, and stopping here denied the user's own approval. Closing the tab still stops it.
  // A new generation first: reads the old view still has in flight reject as Superseded.
  beginNavigation();
  VIEW_RECONNECTS_IN_PLACE = false;
  stopLive();
  leaveChat();
  if (typeof stopSessionStream === "function") stopSessionStream();
  stopStarterViews();
  stopFlowViews();
  stopHomeView();
  var hash = location.hash || "#/";
  setActiveNav(hash);
  // A path that does not decode (`#/runs/%zz`) names nothing: no route below may decode it.
  var readable = true;
  try { decodeURIComponent(hash.split("?")[0]); } catch (e) { readable = false; }
  for (var i = 0; readable && i < ROUTES.length; i++) {
    var match = hash.match(ROUTES[i][0]);
    if (match) { ROUTES[i][1](match); return; }
  }
  setPageTitle("No such view");
  render('<div class="empty" id="no-such-view"><p><strong>No such view.</strong></p>' +
         '<p class="stat-sub">Nothing lives at <code>' + esc(hash) + "</code>.</p>" +
         '<p class="empty-links"><a class="btn btn-primary" href="#/">Go to Home</a> ' +
         '<a class="btn" href="#/activity">Activity</a></p></div>');
}

/* --- route query -------------------------------------------------------------
 * routeParams() reads the current route's query (`#/runs?q=fib&status=failed`) as a plain
 * object of strings: {q: "fib", status: "failed"}; {} when there is none.
 * setRouteParams(params, {push}) writes `params` back into the current route's query
 * without re-mounting the view (history.pushState/replaceState fire no hashchange). Empty
 * and null values are dropped. `push: true` adds a history entry (a filter was chosen);
 * otherwise the current entry is replaced (typing in a search box). Back and forward
 * change the hash, so the router re-mounts the view from the URL. */

function routeParams(hash) {
  hash = hash === undefined ? (location.hash || "") : hash;
  var params = {};
  var at = hash.indexOf("?");
  if (at < 0) return params;
  new URLSearchParams(hash.slice(at + 1)).forEach(function (value, key) { params[key] = value; });
  return params;
}

function setRouteParams(params, options) {
  var hash = location.hash || "#/";
  var query = new URLSearchParams();
  Object.keys(params || {}).forEach(function (key) {
    var value = params[key];
    if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
  });
  var next = hash.split("?")[0] + (query.toString() ? "?" + query.toString() : "");
  if (next === hash) return;
  var url = location.pathname + location.search + next;
  if (options && options.push) history.pushState(null, "", url);
  else history.replaceState(null, "", url);
}

/* --- places and pages ---------------------------------------------------------
 * index.html is the one table: a `.place` link per place, naming in `data-owns` the route
 * sections that belong to it, and a `.subnav` with a `.nav-link` per page inside it. Every
 * page of a place keeps the place marked, so a run still says you are in Activity. */

function routeSection(hash) {
  return (hash || "").slice(2).split("?")[0].split("/")[0] || "overview";
}

function placeOf(section) {
  return Array.prototype.filter.call(document.querySelectorAll(".place"), function (link) {
    return link.getAttribute("data-owns").split(" ").indexOf(section) !== -1;
  })[0] || null;
}

function markCurrent(node, on) {
  if (on) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current");
}

function setActiveNav(hash) {
  var section = routeSection(hash);
  var place = placeOf(section);
  var page = null;
  document.querySelectorAll(".place").forEach(function (link) { markCurrent(link, link === place); });
  document.querySelectorAll(".nav-link").forEach(function (link) {
    var on = link.getAttribute("data-nav") === section;
    markCurrent(link, on);
    if (on) page = link;
  });
  document.querySelectorAll(".subnav").forEach(function (nav) {
    nav.hidden = !place || nav.getAttribute("data-place") !== place.getAttribute("data-place");
  });
  var inbox = section === "inbox";
  markCurrent(el("approvals-button"), inbox);
  // The page's own heading replaces this once it renders (core.js render()).
  setPageTitle(page || place ? navLabel(page || place) : inbox ? "Approvals" : "");
}

/* A link's own words: Chat also carries a count of waiting chats. */
function navLabel(link) {
  var copy = link.cloneNode(true);
  copy.querySelectorAll(".nav-count").forEach(function (count) { count.remove(); });
  return copy.textContent.trim();
}

/* --- token arriving in an open tab -------------------------------------------- */

// Set while the router swaps a `#t=` hash for the real route: the hashchange that swap
// causes re-boots with the new token instead of only re-mounting the view.
var REBOOT_ON_HASH = false;

function adoptToken(token) {
  setToken(token);
  var route = takeReturnRoute();
  if ((location.hash || "") === route) { boot(); return; }
  REBOOT_ON_HASH = true;
  location.replace(route);
}

/* Listening from the start, so a `#t=` link pasted into the token page is seen. While a
 * boot is in flight a plain hash change is left to it: boot's own navigate() reads the
 * current hash, and mounting here too mounted the view twice (#840: the second mount's
 * "Loading…" wiped the first one's table). */
function onHashChange(event) {
  var token = hashToken(location.hash);
  if (token !== null) { adoptToken(token); return; }
  if (REBOOT_ON_HASH) { REBOOT_ON_HASH = false; boot(); return; }
  if (BOOT.pending) return;
  // Another page: focus its container, which outlives the page's own renders, so Tab goes on
  // from the new content and not from <body>. A filter in the same page keeps what it has.
  if (routePath(event.oldURL) !== routePath(event.newURL)) view().focus({ preventScroll: true });
  navigate();
}

function routePath(url) {
  return (String(url).split("#")[1] || "/").split("?")[0];
}

/* A pasted dashboard link: {token, url} for this dashboard or another loopback one. */
function parseDashboardLink(text) {
  var at = text.indexOf("#t=");
  if (at < 0) return /^[A-Za-z0-9_.~-]{8,}$/.test(text) ? { token: text, url: null } : null;
  var token = hashToken(text.slice(at));
  if (!token) return null;
  if (at === 0) return { token: token, url: null };
  var url = null;
  try { url = new URL(text); } catch (e) { return null; }
  var loopback = ["127.0.0.1", "localhost", "[::1]"].indexOf(url.hostname) !== -1;
  if (!/^https?:$/.test(url.protocol) || !loopback) return null;
  return { token: token, url: url };
}

document.addEventListener("submit", function (event) {
  if (!event.target || event.target.id !== "token-form") return;
  event.preventDefault();
  var link = parseDashboardLink(el("token-input").value.trim());
  if (!link) {
    el("token-error").textContent = "That is not a dashboard link: paste the whole URL `garuda web` printed, " +
      "ending in #t= and the token.";
    return;
  }
  // The dashboard came back on another port: open the link there (its page reads the token).
  if (link.url && link.url.origin !== location.origin) { location.assign(link.url.href); return; }
  el("token-error").textContent = "Checking the link…";
  adoptToken(link.token);
});

/* --- boot ------------------------------------------------------------------- */

var THEME_READY = false;
// `seq` lets only the latest boot finish (a token pasted mid-boot starts another one);
// `pending` is true while one is in flight.
var BOOT = { seq: 0, pending: false };

function boot() {
  if (!THEME_READY) { initTheme(); THEME_READY = true; }
  var seq = ++BOOT.seq;
  BOOT.pending = true;
  // Health and config together: the chat composer is built from config, and rendering it from
  // a second round trip would flash an empty panel on every navigation. A 401 on health is
  // the one error worth replacing the whole view for.
  // App-wide reads ({keep: true}): a navigation while booting must not drop them.
  Promise.all([api("/api/health", { keep: true }),
               api("/api/config", { keep: true }).catch(function () { return {}; })])
    .then(function (both) {
      if (seq !== BOOT.seq) return;
      BOOT.pending = false;
      var health = both[0];
      STATE.config = both[1];
      STATE.health = health;
      var badge = el("mode-badge");
      badge.textContent = health.mode;
      badge.classList.toggle("rw", health.mode === "read-write");
      el("version-label").textContent = "Garuda " + health.version + ", port " + health.port;
      el("help-mode").textContent = health.mode === "read-write"
        ? "This dashboard can start work and answer approvals." : "This dashboard is read-only: it shows work and changes nothing.";
      // Chat needs an agent loop and a dashboard not started read-only, so the nav entry is
      // hidden rather than leading to a page that explains it cannot work.
      if (!health.capabilities.chat) {
        var chatLink = el("nav-chat");
        if (chatLink) chatLink.hidden = true;
        el("keys-chat").hidden = true;
      }
      navigate();
      if (INBOX_BADGE) refreshInboxBadge(); else startInboxBadge();
      // Operations this tab started or opened keep their approvals alive from any page.
      resumeOperationWatch();
    })
    .catch(function (err) {
      if (seq !== BOOT.seq) return;
      BOOT.pending = false;
      if (err.status === 401) {
        authLost();
        var note = el("token-error");
        if (note && note.textContent) note.textContent = "That link was refused: it is not this dashboard's current link.";
        return;
      }
      render('<div class="notice err" id="boot-error"><div class="notice-title">Dashboard unreachable</div>' +
             '<div class="notice-body">' + esc(apiErrorText(err)) + "</div></div>");
    });
}

/* A view that refreshes itself in place when the dashboard comes back (its own onReconnect
 * handler polls now) calls this while mounting, so a reconnect does not re-mount it. */
var VIEW_RECONNECTS_IN_PLACE = false;

function reconnectInPlace() { VIEW_RECONNECTS_IN_PLACE = true; }

/* Re-mounting would discard unsubmitted edits (including after a field loses focus), and
 * the chat keeps its own poll. */
function canRemountView() {
  return (location.hash || "").indexOf("#/chat") !== 0 && !view().querySelector("[data-dirty]");
}

// Back from an outage: boot if it never finished, else refresh what is on screen.
onReconnect(function () {
  if (el("boot-error") || !STATE.health) { boot(); return; }
  if (el("token-panel")) return;
  if (canRemountView() && !VIEW_RECONNECTS_IN_PLACE) navigate();
  refreshInboxBadge();
});

/* --- approvals count in the top bar -------------------------------------------
 * A slow read-only poll of the same /api/inbox the Approvals view renders, so a parked
 * request is visible from any page. It answers nothing and refreshes no heartbeat, and the
 * Poller pauses it while the tab is hidden. While the dashboard is unreachable it sends
 * nothing (the connection probe is the one request then), a failure doubles its interval up
 * to BADGE_MAX_MS, and a success or a reconnect resets it. The button is drawn by
 * paintApprovalsButton() (approvals_sheet.js): a count, "No approvals", or, when the last
 * check failed, just "Approvals". */

var INBOX_BADGE = null;
var BADGE_BASE_MS = 20000;
var BADGE_MAX_MS = 160000;

function startInboxBadge() {
  if (INBOX_BADGE) return;
  INBOX_BADGE = new Poller(refreshInboxBadge, BADGE_BASE_MS).start();
}

function refreshInboxBadge() {
  if (CONNECTION.down) { paintApprovalsButton(null); return Promise.resolve(); }
  return api("/api/inbox", { keep: true }).then(function (payload) {
    if (INBOX_BADGE) INBOX_BADGE.interval = BADGE_BASE_MS;
    paintApprovalsButton(openApprovals(payload).length);
  }).catch(function () {
    // The sheet and the Approvals page report errors; the button only stops claiming a count.
    paintApprovalsButton(null);
    if (INBOX_BADGE) INBOX_BADGE.interval = Math.min(INBOX_BADGE.interval * 2, BADGE_MAX_MS);
  });
}

/* --- keyboard shortcuts ------------------------------------------------------
 * Single keys, never while typing in a field and never with a modifier, so they cannot
 * collide with the chat composer (Enter sends) or with browser shortcuts. */

function isTypingTarget(node) {
  if (!node) return false;
  var tag = node.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || node.isContentEditable;
}

// Mark the fields themselves so replacing a view clears its edits. Views that preserve
// values across a render must preserve these markers too (as the runtime board does).
// A control marked `data-route-param` keeps its value in the URL (setRouteParams), so a
// re-mount restores it and it never counts as an unsubmitted edit.
var VIEW_INPUT_REVISION = 0;

function markViewInputDirty(event) {
  if (event.target.matches("input, textarea, select") && !event.target.hasAttribute("data-route-param")) {
    event.target.setAttribute("data-dirty", String(++VIEW_INPUT_REVISION));
  }
}

function submittedViewInputs(root) {
  var revisions = Array.from(root.querySelectorAll("[data-dirty]")).map(function (node) {
    return node.getAttribute("data-dirty");
  });
  // Call only after success: a failed request or edits made while it was in flight
  // must keep blocking reload. Unique revisions also survive a value-preserving render.
  return function () {
    view().querySelectorAll("[data-dirty]").forEach(function (node) {
      if (revisions.indexOf(node.getAttribute("data-dirty")) !== -1) node.removeAttribute("data-dirty");
    });
  };
}

function toggleKeysHelp(show) {
  var help = el("keys-help");
  if (!help) return;
  var open = show === undefined ? !help.open : !!show;
  if (open === help.open) return;
  // Modal: the browser keeps focus inside it and gives it back on close.
  if (open) { listTabKeys(); help.showModal(); } else help.close();
}

/* The place keys, listed from the bar itself, so the help cannot drift from what they do. */
function listTabKeys() {
  var list = el("keys-tabs");
  if (!list) return;
  list.textContent = "";
  document.querySelectorAll(".place").forEach(function (link, index) {
    var item = document.createElement("li");
    var key = document.createElement("kbd");
    key.textContent = String(index + 1);
    item.appendChild(key);
    item.appendChild(document.createTextNode(" " + navLabel(link)));
    list.appendChild(item);
  });
}

function onShortcut(event) {
  // The one shortcut with a modifier, so it also works while typing in a field.
  if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k") {
    event.preventDefault();
    if (!event.repeat) toggleFinder();
    return;
  }
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  // Search and the approvals sheet are modal: the browser closes them on Escape, and no
  // single key may act on the page behind them.
  if (el("finder").open || el("approvals-sheet").open) return;
  if (event.key === "Escape") {
    toggleKeysHelp(false);
    if (isTypingTarget(document.activeElement)) document.activeElement.blur();
    return;
  }
  if (isTypingTarget(event.target)) return;
  if (event.key === "?") { toggleKeysHelp(); event.preventDefault(); return; }
  if (event.key === "/") {
    var search = view().querySelector('input[type="search"]');
    event.preventDefault();
    if (search) { search.focus(); search.select(); } else { toggleKeysHelp(false); openFinder(); }
    return;
  }
  if (event.key === "r") {
    if (canRemountView()) { navigate(); refreshInboxBadge(); }
    return;
  }
  if (event.key === "t") { toggleTheme(); return; }
  if (event.key === "a") { event.preventDefault(); toggleKeysHelp(false); openApprovalsSheet(); return; }
  if (event.key === "c" && !el("nav-chat").hidden) { toggleKeysHelp(false); location.hash = "#/chat"; return; }
  var place = /^[1-5]$/.test(event.key) && document.querySelectorAll(".place")[Number(event.key) - 1];
  if (place) { toggleKeysHelp(false); location.hash = place.getAttribute("href"); }
}

document.addEventListener("keydown", onShortcut);
view().addEventListener("input", markViewInputDirty);
view().addEventListener("change", markViewInputDirty);
el("keys-toggle").addEventListener("click", function () { toggleKeysHelp(); });
el("keys-close").addEventListener("click", function () { toggleKeysHelp(false); });
// The href is for the reader; following it would replace the route in the hash.
el("skip-link").addEventListener("click", function (event) {
  event.preventDefault();
  view().focus();
});
el("keys-help").addEventListener("click", function (event) {
  if (event.target === el("keys-help")) toggleKeysHelp(false);
});

el("conn-retry").addEventListener("click", retryConnection);

window.addEventListener("hashchange", onHashChange);
boot();
