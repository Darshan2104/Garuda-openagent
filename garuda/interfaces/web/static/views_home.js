/* Home: the landing page (#1269). What is happening, what needs you, and how today went.
 *
 * In reading order: one sentence, the things only the user can do with the action on each,
 * what is working as strips, today's figures, and what finished last. Five reads feed it, each
 * on its own, so a slow or failing one never blanks the page:
 *
 *   /api/overview   (fast) sessions: what stopped, what is working, what finished
 *   /api/inbox      (fast) the approvals, with the digest each answer is bound to
 *   /api/today      (30 s)  what finished and was recorded since the reader's day began
 *   /api/setup      (slow) configuration errors, and which harnesses the roles use
 *   /api/providers  (slow) each harness's availability, login command and recorded login
 *
 * Nothing is computed here that the read model does not say: unknown stays "unknown", and a
 * review is never shown as verification. Every action runs the code of the page it comes from,
 * with its checks: answerInboxApproval (Approvals), requestFlowResume (a session's Resume) and
 * rtLoginStart (Runtimes).
 *
 * A refresh changes nodes in place (homeMorph) and never moves what the user is on: while
 * something is hovered or has the keyboard's focus, a row that is over stays where it is and
 * says so, and new rows go last (homeBusy). What is added above is made up for by scrolling
 * (homeAnchored). All pollers live on HOME and stop on navigation. */

"use strict";

var HOME = null;
// Globals rather than constants so the browser check can shorten them.
var HOME_FAST_MS = 10000;
var HOME_INBOX_MS = 5000;
var HOME_TODAY_MS = 30000;   // it reads the whole usage ledger of the month
var HOME_SLOW_MS = 60000;
var HOME_SETTLED_MS = 4000;  // how long an answered approval is shown at least
var HOME_APPROVALS = 2;      // approval cards shown in full; more are one line to Approvals
var HOME_NEEDS = 5;          // other needs shown before the rest fold
var HOME_FLIGHTS = 6;
var HOME_FINISHED = 6;

function stopHomeView() {
  if (!HOME) return;
  HOME.pollers.forEach(function (p) { p.stop(); });
  if (window.removeEventListener) window.removeEventListener("resize", HOME.onResize);
  HOME = null;
}

function overviewView() {
  stopHomeView();
  reconnectInPlace();
  var state = { pollers: [], settled: {}, answered: {}, asked: {}, deferred: false, needs: null, skew: 0 };
  ["overview", "inbox", "today", "setup", "providers"].forEach(function (key) {
    state[key] = null; state[key + "Error"] = null; state[key + "At"] = null;
  });
  render(
    '<div id="home-root" data-phase="loading">' +
    '<p class="visually-hidden" role="status" id="home-said"></p>' +
    '<div class="home-now"><header class="lead"><h1 class="lead-line" id="home-lead" tabindex="-1"></h1>' +
    '<div id="home-sub"></div></header><div id="home-facts"></div></div>' +
    '<section class="home-needs" id="home-attention" aria-labelledby="home-attention-h">' +
    '<h2 class="visually-hidden" id="home-attention-h">Needs you</h2><ul class="needs" id="home-attention-list"></ul>' +
    '<div id="rt-login-panel"></div><div class="home-status" id="home-attention-status"></div></section>' +
    '<div id="home-unreadable"></div><div id="home-start"></div>' +
    '<section class="home-block" id="home-running" aria-labelledby="home-running-h" hidden>' +
    '<div class="section-head"><h2 id="home-running-h">Working now</h2></div>' +
    '<ul class="flights" id="home-running-list"></ul><div class="home-status" id="home-running-status"></div></section>' +
    '<section class="home-block" id="home-recent" aria-labelledby="home-recent-h" hidden>' +
    '<div class="section-head"><h2 id="home-recent-h">Finished</h2><a href="#/activity">All activity</a></div>' +
    '<ul class="row-list" id="home-recent-list"></ul></section>' +
    "</div>"
  );
  setPageTitle("Home");
  HOME = state;
  var root = el("home-root");
  root.addEventListener("click", copyClicked);
  root.addEventListener("click", function (event) {
    if (HOME === state) homeClicked(state, event);
  });
  state.onResize = function () {
    clearTimeout(state.resizing);
    state.resizing = setTimeout(function () { if (HOME === state) homeDrawStrips(state); }, 120);
  };
  if (window.addEventListener) window.addEventListener("resize", state.onResize);
  homeRenderAll(state);
  RT_LOGIN.painted = "";
  rtLoginPaint();
  function every(ms, fn) { state.pollers.push(new Poller(fn, ms).start()); }
  every(HOME_FAST_MS, function () { return homeLoad(state, "/api/overview", "overview"); });
  every(HOME_TODAY_MS, function () { return homeLoadToday(state); });
  every(HOME_INBOX_MS, function () { return homeLoad(state, "/api/inbox", "inbox"); });
  every(HOME_SLOW_MS, function () { return homeLoadSlow(state); });
  every(1000, function () { homeTick(state); });
}

// Back from an outage: read now, in place; the router leaves this page mounted.
onReconnect(function () { if (HOME) HOME.pollers.forEach(function (p) { p.now(); }); });

/* --- loading: each read settles into its own slot, then the page re-renders -----------
 * The first failure of a read is shown as an error. After a good answer the page keeps it and
 * says since when it is old (homeSubHtml): a page that empties itself on one lost request
 * would move everything under the user's hand. */

function homeLoad(state, path, key) {
  var turn = state.asked[key] = (state.asked[key] || 0) + 1;  // a late answer never undoes a newer one
  return api(path).then(function (payload) {
    if (HOME !== state || state.asked[key] !== turn) return;
    state[key] = payload;
    state[key + "Error"] = null;
    state[key + "At"] = Date.now();
    // Listing an ask here opens its run in this tab: the app-level watcher keeps it alive.
    if (key === "inbox") {
      var asked = openApprovals(payload);
      asked.forEach(function (a) { if (a.source === "dashboard-operation") watchOperation(a.owner); });
      paintApprovalsButton(asked.length);  // the top bar never says less than the page below it
    }
    if (key === "overview" && payload.generated_at) state.skew = payload.generated_at * 1000 - Date.now();
    homeRenderAll(state);
  }, function (err) {
    if (isSuperseded(err) || HOME !== state || state.asked[key] !== turn) return;
    if (err.status === 401) { stopHomeView(); render(tokenRequiredPanel()); return; }
    state[key + "Error"] = err;
    homeRenderAll(state);
  });
}

function homeLoadSlow(state) {
  return Promise.all([homeLoad(state, "/api/setup", "setup"), homeLoad(state, "/api/providers", "providers")]);
}

/* The reader's own day: the dashboard may run on a machine in another time zone. */
function homeDayStart() { var d = new Date(); d.setHours(0, 0, 0, 0); return d; }

function homeLoadToday(state) {
  return homeLoad(state, "/api/today?since=" + homeDayStart().getTime() / 1000, "today");
}

function homeRetry(state) {
  homeLoad(state, "/api/overview", "overview");
  homeLoad(state, "/api/inbox", "inbox");
  homeLoadToday(state);
  homeLoadSlow(state);
}

/* --- in-place updates -------------------------------------------------------------------- */

function homeNode(html) {
  var template = document.createElement("template");
  template.innerHTML = html;
  return template.content.firstElementChild;
}

/* What makes a control the one it is: two controls that differ here are never turned into each
 * other, the new one replaces the old. */
function homeIdentity(node) {
  return ["data-key", "id", "href", "data-act", "data-resume-flow", "data-rt-login", "data-copy", "data-home-retry"]
    .map(function (name) { return node.getAttribute(name) || ""; }).join("|");
}

/* Make `node` look like `fresh` while keeping every element that is still the same one, so
 * focus, hover and running animations survive. `data-keep`: another function owns what is
 * inside. An open fold stays open. */
function homeMorph(node, fresh) {
  if (node.isEqualNode(fresh)) return;
  if (node.getAttribute("aria-busy") === "true") return;  // its request is out (guardAction)
  Array.prototype.slice.call(node.attributes).forEach(function (a) {
    if (!fresh.hasAttribute(a.name) && a.name !== "open" && a.name !== "tabindex") node.removeAttribute(a.name);
  });
  Array.prototype.slice.call(fresh.attributes).forEach(function (a) {
    if (node.getAttribute(a.name) !== a.value) node.setAttribute(a.name, a.value);
  });
  if (!fresh.hasAttribute("data-keep")) homeMorphChildren(node, fresh);
}

function homeMorphChildren(node, fresh) {
  var want = Array.prototype.slice.call(fresh.childNodes);
  want.forEach(function (child, i) {
    var have = node.childNodes[i];
    if (!have) { node.appendChild(child); return; }
    if (have.nodeType !== child.nodeType || have.nodeName !== child.nodeName ||
        (child.nodeType === 1 && homeIdentity(have) !== homeIdentity(child))) { node.replaceChild(child, have); return; }
    if (child.nodeType === 1) homeMorph(have, child);
    else if (have.nodeValue !== child.nodeValue) have.nodeValue = child.nodeValue;
  });
  while (node.childNodes.length > want.length) node.lastChild.remove();
}

/* Whether the user is on something: hovering a control, or on it with the keyboard. */
function homeBusy(root) {
  var hover = typeof window.matchMedia !== "function" || window.matchMedia("(hover: hover)").matches;
  return !!root.querySelector((hover ? "a:hover, button:hover, summary:hover, " : "") + ":focus-visible");
}

/* Make `list` hold `items` ({key, html}) in order, touching only what changed. An approval that
 * is being answered or was answered is never redrawn. While the user is on something (`busy`) nothing changes place: what
 * is gone stays, told so by `gone(node)`, and new rows go last. Returns whether work is left. */
function homePatchList(list, items, busy, gone) {
  if (!list) return false;
  var existing = {}, left = false, previous = null;
  Array.prototype.slice.call(list.children).forEach(function (node) { existing[node.getAttribute("data-key")] = node; });
  items.forEach(function (item) {
    var node = existing[item.key];
    delete existing[item.key];
    if (node && node.hasAttribute("data-gone")) { node.remove(); node = null; }  // it came back
    if (!node) {
      node = homeNode(item.html);
      node.homeHtml = item.html;
      if (busy) { list.appendChild(node); left = true; return; }
    } else if (!node.hasAttribute("data-busy") && !node.hasAttribute("data-state") && node.homeHtml !== item.html) {
      if (busy && node.classList.contains("home-fold") && homeBusy(node)) left = true;
      else { homeMorph(node, homeNode(item.html)); node.homeHtml = item.html; }
    }
    if (busy) return;
    var wanted = previous ? previous.nextSibling : list.firstChild;
    if (node !== wanted) list.insertBefore(node, wanted);
    previous = node;
  });
  Object.keys(existing).forEach(function (key) {
    var node = existing[key];
    if (!busy) { node.remove(); return; }
    left = true;
    if (node.hasAttribute("data-gone")) return;
    node.setAttribute("data-gone", "");
    if (gone) gone(node);
  });
  return left;
}

/* A need that no longer waits, while the user is on the page: the same row without its buttons. */
function homeNeedGone(node) {
  if (node.hasAttribute("data-state")) return;  // an answered approval already says how it ended
  node.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
  var told = node.querySelector(".need-from");
  if (told) told.textContent = "This is no longer waiting for you.";
}

function homeFlightGone(node) {
  var word = node.querySelector(".flight-state");
  if (word) word.innerHTML = homeState("unknown", "No longer working");
  var clock = node.querySelector("[data-clock]");
  if (clock) clock.removeAttribute("data-clock");
}

/* Run `change`, then scroll by as much as the element the user is on (or, further down the
 * page, the first one in view) was moved. Browsers do this only in part, and some not at all. */
function homeAnchored(root, change) {
  var hover = root.querySelectorAll("a:hover, button:hover, summary:hover");
  var anchor = hover[hover.length - 1] || root.querySelector(":focus-visible");
  if (!anchor && window.scrollY > 0) {
    anchor = Array.prototype.filter.call(root.querySelectorAll("li[data-key], h2"), function (node) {
      var box = node.getBoundingClientRect();
      return box.height > 0 && box.top >= 0;
    })[0];
  }
  var before = anchor ? anchor.getBoundingClientRect().top : 0;
  change();
  if (!anchor || !anchor.isConnected) return;
  var moved = anchor.getBoundingClientRect().top - before;
  if (Math.abs(moved) >= 1) window.scrollBy(0, moved);
}

/* A fold redrawn by a refresh reopens if the user had it open. */
function homeApplyFolds(list) {
  if (!list) return;
  if (!list.homeFoldWatch) {
    list.homeFoldWatch = true;
    // `toggle` does not bubble: listen in the capture phase.
    list.addEventListener("toggle", function (event) {
      var fold = event.target.getAttribute && event.target.getAttribute("data-fold");
      if (fold) HOME_FOLDS_OPEN[fold] = event.target.open;
    }, true);
  }
  list.querySelectorAll("details[data-fold]").forEach(function (d) {
    var want = !!HOME_FOLDS_OPEN[d.getAttribute("data-fold")];
    if (d.open !== want) d.open = want;
  });
}

/* Set `node`'s content, keeping the elements that did not change. */
function homeSet(node, html) {
  if (!node || node.homeHtml === html) return;
  var fresh = node.cloneNode(false);
  fresh.innerHTML = html;
  homeMorphChildren(node, fresh);
  node.homeHtml = html;
}

/* --- words ---------------------------------------------------------------------------------- */

function homePlural(count, word) { return count + " " + word + (count === 1 ? "" : "s"); }

function homeState(state, word, attrs) {
  return '<span class="state" data-state="' + esc(state) + '"' + (attrs || "") + ">" + esc(word) + "</span>";
}

/* A step's or a role's id as words: "check-links" is "Check links". */
function homeWords(id) { return homeCap(String(id || "").replace(/[-_]+/g, " ").trim()); }

function homeCap(text) { text = String(text || ""); return text.charAt(0).toUpperCase() + text.slice(1); }

var HOME_HARNESSES = { claude: "Claude Code", codex: "Codex", opencode: "OpenCode", cursor: "Cursor",
                       pi: "Pi", goose: "Goose", omp: "oh-my-pi", native: "Garuda's own agent" };

function homeHarnessName(id) {
  return Object.prototype.hasOwnProperty.call(HOME_HARNESSES, id) ? HOME_HARNESSES[id] : String(id);
}

function homeList(words) {
  return words.length < 2 ? words.join("") : words.slice(0, -1).join(", ") + " and " + words[words.length - 1];
}

function homeName(row) {
  return row.name || (row.flow && row.flow.name) || firstLine(row.task) || String(row.session_id).slice(0, 8);
}

function homeSessionLink(row, focus) {
  return '<a class="home-name" href="#/sessions/' + encodeURIComponent(row.session_id) + (focus || "") +
    '" title="' + esc(row.session_id) + '">' + esc(homeName(row)) + "</a>";
}

/* Which harness and model a session runs, and as which role: "Coder on Claude Code, sonnet". */
function homeWho(row) {
  var model = row.reported_model || (/^acp:/.test(row.model || "") ? "" : row.model);
  var runtime = homeHarnessName(row.runtime || "native");
  return (row.role && row.role.name ? homeWords(row.role.name) + " on " + runtime : runtime) +
    (model && model !== "flow" ? ", " + model : "");
}

/* A running time for the large clock: 0:48, 24:18, 3:02:10, then days. */
function homeClock(ms) {
  if (isNaN(ms)) return "unknown";
  var s = Math.max(0, Math.floor(ms / 1000)), pad = function (n) { return (n < 10 ? "0" : "") + n; };
  if (s >= 86400) return Math.floor(s / 86400) + "d " + Math.floor(s % 86400 / 3600) + "h";
  return (s >= 3600 ? Math.floor(s / 3600) + ":" + pad(Math.floor(s / 60) % 60) : String(Math.floor(s / 60))) + ":" + pad(s % 60);
}

function homeEpochWhen(epoch) { return fmt.when(new Date(epoch * 1000).toISOString()); }

function homeUntil(ms) {
  var s = Math.round(ms / 1000);
  if (s <= 0) return "Its time is over, it will be denied";
  return "Denied by itself in " + (s < 60 ? s + " s" : s < 3600 ? Math.ceil(s / 60) + " min" : Math.ceil(s / 3600) + " h");
}

/* Once a second, only the text of each clock; and what waited for the user's hand to leave. */
function homeTick(state) {
  var root = el("home-root");
  if (!root || HOME !== state) return;
  var now = Date.now() + state.skew;
  root.querySelectorAll("[data-clock]").forEach(function (node) {
    var at = Number(node.getAttribute("data-at"));
    var text = node.getAttribute("data-clock") === "until" ? homeUntil(at - now) : homeClock(now - at);
    if (node.textContent !== text) node.textContent = text;
  });
  if (state.deferred && !homeBusy(root) && !homeSettling(state)) homeRenderAll(state);
}

/* --- needs attention: older and further rows fold ------------------------------------------
 * Rows older than a day, and those past the newest few, fold into one expandable line per
 * kind, newest first, so one cause cannot push everything else off the screen. Nothing is
 * hidden or deleted, and a fold the user opened stays open across refreshes. */
var HOME_FOLD_AGE_MS = 24 * 3600 * 1000;
var HOME_ROWS_PER_KIND = 3;
var HOME_FOLDS_OPEN = {};
var HOME_FOLD_WORDS = { crashed: "crashed session", waiting: "waiting session", paused: "paused flow" };

function homeFoldOld(items, rows, kind) {
  var now = Date.now();
  var fresh = [], old = [];
  rows.forEach(function (pair) {
    var at = new Date(pair.row.updated_at).getTime();
    (!isNaN(at) && now - at > HOME_FOLD_AGE_MS ? old : fresh).push(pair.item);
  });
  // One row more than the limit is shown: a line saying "1 more" would take its place.
  var more = fresh.length > HOME_ROWS_PER_KIND + 1 ? fresh.splice(HOME_ROWS_PER_KIND) : [];
  fresh.forEach(function (item) { items.push(item); });
  var words = HOME_FOLD_WORDS[kind] || kind;
  var summary = !more.length ? homePlural(old.length, words) + " older than a day"
    : more.length + old.length + " more " + words + "s" + (old.length ? ", " + old.length + " older than a day" : "");
  old = more.concat(old);
  if (!old.length) return;
  var inner = old.map(function (item) { return item.html; }).join("");
  items.push({ key: "fold:" + kind, html: '<li class="need home-row home-fold" data-key="fold:' + esc(kind) + '" data-kind="' + esc(kind) + '">' +
    '<details class="home-fold-details" data-fold="' + esc(kind) + '"><summary>' +
    esc(summary) + "</summary>" +
    '<ul class="needs home-fold-list">' + inner + "</ul></details></li>" });
}

/* One need: a title, one line about it, and what to do. */
function homeNeed(key, kind, title, from, action, attrs) {
  return { key: key, html: '<li class="need home-row" data-size="row" data-key="' + esc(key) + '" data-kind="' + esc(kind) + '"' + (attrs || "") + ">" +
    '<div class="need-text"><p class="need-title">' + title + '</p><p class="need-from">' + from + "</p></div>" + (action || "") + "</li>" };
}

function homeOpen(row, word, focus) {
  return '<a class="btn" href="#/sessions/' + encodeURIComponent(row.session_id) + (focus || "") + '">' + esc(word) +
    '<span class="visually-hidden"> ' + esc(homeName(row)) + "</span></a>";
}

function homeCommand(text) { return "<code>" + esc(text) + "</code> " + copyButtonHtml(text); }

/* --- harness health: which harnesses the roles use, joined with the providers source ------ */

/* The recorded login reading of one harness and when it was taken, from the /api/providers
 * card. One function on purpose: if the login source changes, this is the only place to
 * change. `checked_at` is epoch seconds or null; null means no reading was ever recorded. */
function homeLoginReading(card) {
  var login = (card && card.login) || {};
  return { state: login.state || "unknown", checkedAt: login.checked_at || null };
}

/* `null` until both slow reads answered. Harnesses come from the role table: each role's
 * harness and its fallback chain. The built-in native runtime has no login to show. */
function homeHarnesses(state) {
  if (!state.setup || !state.providers) return null;
  var used = {}, order = [];
  (state.setup.roles || []).forEach(function (role) {
    var chain = [{ harness: role.harness, fallback: false }].concat((role.fallback || []).map(function (f) {
      return { harness: f.harness, fallback: true };
    }));
    chain.forEach(function (entry) {
      if (!entry.harness || entry.harness === "native") return;
      if (!used[entry.harness]) { used[entry.harness] = []; order.push(entry.harness); }
      used[entry.harness].push(role.role + (entry.fallback ? " (fallback)" : ""));
    });
  });
  var cards = {};
  (state.providers.harnesses || []).forEach(function (card) { cards[card.id] = card; });
  return order.sort().map(function (id) {
    var card = cards[id] || null;
    var reading = homeLoginReading(card);
    return { id: id, roles: used[id], card: card, reading: reading,
             unavailable: card ? card.available === false : true,
             loggedOut: reading.state === "logged_out" };
  });
}

/* --- approvals: the Approvals page's requests, answered by its own code ---------------------- */

function homeApprovals(state) {
  if (!state.inbox) return null;
  return openApprovals(state.inbox);
}

function homeApprovalKey(a) { return "approval:" + approvalKey(a).replace(/\u0000/g, ":"); }

/* The flow whose step a session works on, when Working now lists it. */
function homeParent(state, sessionId) {
  return ((state.overview && state.overview.running.items) || []).filter(function (r) {
    return (r.children || []).some(function (c) { return c.session_id === sessionId; });
  })[0];
}

/* The key holds the digest that binds the answer to the request the user read: a changed
 * request is another card, never this one with other words. */
function homeApprovalItem(state, a) {
  var live = a.source === "dashboard-operation", chat = a.chat, key = homeApprovalKey(a);
  var ends = live ? (typeof a.timeout_seconds === "number" ? state.inboxAt + state.skew + a.timeout_seconds * 1000 - (a.waiting_ms || 0) : null)
    : typeof a.expires_at === "number" ? a.expires_at * 1000 : null;
  var what = /^(terminal|bash|shell|execute|command)$/.test(a.family || "") ? "Allow this command?" : "Allow this action?";
  var task = firstLine(chat && chat.message ? chat.message : a.task);
  var href = "#/sessions/" + encodeURIComponent(a.session_id || "") + (live ? "?operation=" + encodeURIComponent(a.operation_id) : "");
  var ids = live ? ' data-live="1" data-ask="' + esc(a.ask_id) + '" data-owner="' + esc(a.owner) + '"'
    : ' data-session="' + esc(a.session_id) + '" data-approval="' + esc(a.approval_id) + '"';
  var actions = canAnswer()
    ? '<button type="button" class="btn" data-act="allow">Allow</button><button type="button" class="btn" data-act="deny">Deny</button>'
    : '<span class="need-note" data-read-only>This dashboard is read-only. Start it without <code>--read-only</code> to answer.</span>';
  var parent = homeParent(state, a.session_id), from = parent ? homeName(parent) : a.name;
  if (parent) task = parent.progress ? "step " + homeWords(parent.progress.step) : "";
  return { key: key, html: '<li class="need home-approval" data-kind="approval" data-key="' + esc(key) + '"' + ids +
    ' data-digest="' + esc(a.digest) + '"><p class="need-title">' + what + "</p>" +
    '<p class="need-from">' + (a.session_id ? '<a class="home-name" href="' + href + '">' + esc(from || (task && fmt.truncate(task, 60)) || String(a.session_id).slice(0, 8)) + "</a>"
      : esc(a.name || "A run of this dashboard")) + (from && task ? (parent ? ", " : ": ") + esc(fmt.truncate(task, 100)) : "") +
    (chat ? ' <a href="#/chat" data-open-chat="' + esc(chat.chat_id) + '">Open chat</a>' : "") + "</p>" +
    '<pre tabindex="0" aria-label="What it asks to do">' + esc(a.action) + "</pre>" +
    '<div class="need-actions">' + actions + '<span class="need-note approval-result" data-keep aria-live="polite"></span>' +
    (ends === null ? "" : '<span class="need-note" data-clock="until" data-at="' + Math.round(ends) + '">' + esc(homeUntil(ends - Date.now() - state.skew)) + "</span>") +
    "</div></li>" };
}

/* Answering is the Approvals page's answerInboxApproval: same request, same digest, same
 * refusals. This adds only what Home shows: the card stays in its place and says how it ended,
 * so no other button can come under the pointer, and the focus stays on it. */
function homeAnswer(state, button) {
  var item = button.closest(".home-approval"), allow = button.getAttribute("data-act") === "allow";
  if (!item || item.hasAttribute("data-busy") || item.hasAttribute("data-state") || item.hasAttribute("data-gone")) return;
  item.tabIndex = -1;
  item.focus({ preventScroll: true });
  var sent = answerInboxApproval(item, allow);
  if (!sent) return;
  sent.then(function () {
    if (HOME !== state) return;
    if (!item.hasAttribute("data-state")) { button.focus({ preventScroll: true }); return; }  // not sent: try again
    var ok = item.getAttribute("data-state") === "recorded";
    item.querySelectorAll("button, [data-clock]").forEach(function (node) { node.remove(); });
    item.querySelector(".need-actions").insertAdjacentHTML("afterbegin",
      homeState(ok ? (allow ? "completed" : "cancelled") : "unknown", ok ? (allow ? "You allowed it" : "You denied it") : "Not answered here"));
    state.settled[item.getAttribute("data-key")] = Date.now();
    state.answered[item.getAttribute("data-key")] = true;
    state.deferred = true;
    homeLoad(state, "/api/inbox", "inbox");
    homeLoad(state, "/api/overview", "overview");
  });
}

function homeSettling(state) {
  return Object.keys(state.settled).some(function (key) { return Date.now() - state.settled[key] < HOME_SETTLED_MS; });
}

/* --- the other needs ------------------------------------------------------------------------ */

var HOME_RESULT = '<div class="resume-result" data-keep aria-live="polite"></div>';

/* The button that resumes a dashboard-started flow, or what to do instead of it. `check` is the
 * engine's own state check; the gateway checks again when asked. */
function homeResume(row, check) {
  var health = STATE.health || {}, can = !!(health.capabilities && health.capabilities.starter_start);
  var open = homeOpen(row, "Open", "?focus=resume");
  if (check && check.available === true && can) {
    return { action: '<button type="button" class="btn" data-resume-flow="' + esc(row.session_id) + '" data-step="' + esc(resumeStepText(row)) +
      '" data-flow="' + esc((row.flow && row.flow.name) || "this flow") + '">Resume<span class="visually-hidden"> ' + esc(homeName(row)) + "</span></button>", why: "" };
  }
  if (check && check.available === true) {
    return { action: open, why: health.mode === "read-only" ? "This dashboard is read-only. Start it without <code>--read-only</code> to resume."
      : "Resuming needs a dashboard on Linux." };
  }
  var known = check && RESUME_REFUSALS[check.code];
  return { action: open, why: known ? esc(known.text) : "" };
}

function homePausedItem(r) {
  var stop = (r.flow && r.flow.stop) || {}, q = r.quota_recovery || {}, how = pauseResume(r.pause, r.session_id);
  var why = r.pause.kind === "quota"
    ? (typeof r.pause.reset_at === "number" ? "It reached a usage limit, which " + pauseResetText(r.pause.reset_at).replace(/^reset passed/, "was reset") + "."
      : "It waits for a usage limit" + (q.reason ? ": " + q.reason : "") + ".")
    : (stop.step ? homeWords(stop.step) + " " : "A step ") + (PAUSE_KINDS[r.pause.kind] || "paused") + ".";
  why += " Stopped " + fmt.when(r.updated_at) + ".";
  var action = "", more = "";
  if (r.dashboard_operation) {
    var resume = homeResume(r, r.resume_check);
    action = resume.action;
    more = resume.why;
  } else {
    // Started in a terminal: the dashboard cannot resume it, the command can.
    more = '<span data-resume="' + esc(how.resume) + '">' + esc(homeCap(how.text)) + ": " + homeCommand(how.command) + "</span>";
  }
  return homeNeed("paused:" + r.session_id, "paused",
    homeSessionLink(r) + " " + (pauseLabel(r.pause) === "interrupted" ? "was interrupted" : "is paused"),
    esc(why) + (more ? " " + more : "") , action + HOME_RESULT,
    stop.code ? ' data-code="' + esc(stop.code) + '"' : "");
}

function homeCrashedItem(r) {
  var died = dashboardCrashPill(r);
  if (!died) {
    return homeNeed("crashed:" + r.session_id, "crashed", homeSessionLink(r) + " crashed",
      "Its process is gone and the work never finished. Last seen " + esc(fmt.when(r.updated_at)) + ".", homeOpen(r, "Open"));
  }
  // A dashboard flow whose dashboard died mid-step: what the crash proof found, and Resume
  // when it holds (the read model's facts; nothing judged here).
  var crash = dashboardCrash(r), check = crash.resume, resume = homeResume(r, check);
  return homeNeed("crashed:" + r.session_id, "crashed", homeSessionLink(r) + " " + homeState("crashed", died.label),
    (crash.step ? "Step " + esc(homeWords(crash.step)) + " never settled. " : "") +
    (check && check.available === true ? "Its processes were proved gone. " + resume.why
      : check && check.available === false ? "It cannot resume yet: " + resume.why
      : "Checking: the dashboard that ran it may still be running."),
    (check && check.available === false ? homeOpen(r, "What to do", "?focus=resume") : resume.action) + HOME_RESULT,
    check && check.code ? ' data-code="' + esc(check.code) + '"' : "");
}

/* A running flow step the live view judges near or past its silence limit (#867): the reader's
 * own silence_state, never a judgement made here. */
function homeQuietItem(r) {
  var live = r.in_flight;
  if (!live || (live.silence_state !== "warn" && live.silence_state !== "over")) return null;
  var over = live.silence_state === "over";
  var limit = live.tool_in_flight ? live.tool_silence_limit_sec : live.silence_limit_sec;
  var quiet = typeof live.idle_sec === "number" ? Math.floor(live.idle_sec / 60) + " min" : "some time";
  var most = typeof limit === "number" ? Math.round(limit / 60) + " min" : null;
  return homeNeed("quiet:" + r.session_id, over ? "quiet-over" : "quiet", homeSessionLink(r) + " has been quiet for " + esc(quiet),
    (live.step ? "Step " + esc(homeWords(live.step)) + ". " : "") + (over
      ? "This is past its silence limit" + (most ? " of " + esc(most) : "") + "."
      : "Garuda stops the step" + (most ? " after " + esc(most) + " of silence" : " if it stays silent") + "."), homeOpen(r, "Open"));
}

/* What needs the user from the sessions: {items, folds, count}. A row older than a day is in a
 * fold and not counted: it would keep "3 things need you" true for ever. */
function homeSessionNeeds(state, o) {
  var out = { items: [], folds: [], count: 0 };
  function add(rows, kind, make) {
    var pairs = rows.map(function (r) { return { row: r, item: make(r) }; }).filter(function (pair) { return pair.item; });
    var items = [];
    homeFoldOld(items, pairs, kind);
    items.forEach(function (item) { (/^fold:/.test(item.key) ? out.folds : out.items).push(item); });
    out.count += pairs.filter(function (pair) { return !(Date.now() - new Date(pair.row.updated_at).getTime() > HOME_FOLD_AGE_MS); }).length;
    var list = o.attention[kind];
    if (list && list.total > list.items.length) {
      out.folds.push(homeNeed("more:" + kind, "more", esc(homePlural(list.total - list.items.length, "more " + (HOME_FOLD_WORDS[kind] || kind))),
        "They are in Activity.", '<a class="btn" href="#/activity">Open the list</a>'));
    }
  }
  add(o.attention.paused.items.filter(function (r) { return r.pause.resume !== "automatic"; }), "paused", homePausedItem);
  o.running.items.map(homeQuietItem).forEach(function (item) { if (item) { out.items.push(item); out.count += 1; } });
  add(o.attention.crashed.items, "crashed", homeCrashedItem);
  // A session that waits for an approval is that approval's card; only one with none is a row.
  add(o.attention.waiting.items.filter(function (r) { return !r.approvals_live; }), "waiting", function (r) {
    return homeNeed("waiting:" + r.session_id, "waiting", homeSessionLink(r) + " is waiting",
      "No approval is pending for it. Last seen " + esc(fmt.when(r.updated_at)) + ".", homeOpen(r, "Open"));
  });
  return out;
}

function homeHarnessItem(h) {
  var name = homeHarnessName(h.id), command = h.card && h.card.login_command;
  var roles = homeList(h.roles) + (h.roles.length === 1 ? " uses it." : " use it.");
  if (!h.card || h.unavailable) {
    var reason = h.card ? h.card.unavailable_reason : null;
    return homeNeed("harness:" + h.id, "harness", '<a class="home-name" href="#/providers">' + esc(name) + "</a> " +
      (h.card ? "is not available" : "is not in the runtime catalog"), esc(homeCap(roles)) + (reason ? " " + esc(homeCap(reason)) + "." : ""),
      '<a class="btn" href="#/runtimes">' + (h.card ? "Set it up" : "See runtimes") + "</a>");
  }
  var from = esc(homeCap(roles)) + ' <span data-login="logged_out">' + esc(homeCap(h.reading.checkedAt ? "checked " + homeEpochWhen(h.reading.checkedAt) : "check time unknown")) + ".</span>";
  var busy = rtLoginBusy(), mine = busy && RT_LOGIN.session.runtime_id === h.id, action = "";
  if (command && canWrite()) {
    action = '<button type="button" class="btn" data-rt-login="' + esc(h.id) + '" data-action="login"' + (busy ? " disabled" : "") + ">" +
      (mine ? "Logging in…" : "Log in") + '<span class="visually-hidden"> to ' + esc(name) + "</span></button>";
  } else if (command) {
    from += " Log in from a terminal: " + homeCommand(command);
  } else {
    action = '<a class="btn" href="#/runtimes">How to log in</a>';
  }
  return homeNeed("harness:" + h.id, "harness", '<a class="home-name" href="#/providers">' + esc(name) + "</a> is logged out", from, action);
}

function homeSlowNeeds(state, harnesses) {
  var items = (harnesses || []).filter(function (h) { return h.unavailable || h.loggedOut; }).map(homeHarnessItem);
  if (state.setup) {
    // Harness errors are the rows above, from the same records.
    var errors = (state.setup.diagnostics || []).filter(function (d) {
      return d.level === "error" && String(d.code || "").indexOf("harness.") !== 0;
    });
    if (errors.length) {
      items.push(homeNeed("config", "config", "Your configuration has " + esc(homePlural(errors.length, "error")),
        esc(fmt.truncate(errors[0].message, 140)), '<a class="btn" href="#/setup">Open Setup</a>', ' data-code="' + esc(errors[0].code) + '"'));
    }
  }
  return items;
}

/* Every need, most pressing first: {items, count}. */
function homeNeeds(state, harnesses) {
  var o = state.overview, items = [], count = 0, folds = [], asked = homeApprovals(state);
  if (asked) {
    // An answered request stays listed until its run has read the answer: shown, not counted.
    var open = asked.filter(function (a) { return !state.answered[homeApprovalKey(a)]; });
    asked.filter(function (a) { return state.answered[homeApprovalKey(a)] || open.indexOf(a) < HOME_APPROVALS; })
      .forEach(function (a) { items.push(homeApprovalItem(state, a)); });
    count += open.length;
    if (open.length > HOME_APPROVALS) {
      items.push(homeNeed("approvals", "approvals", esc(homePlural(open.length - HOME_APPROVALS, "more approval")) + " waiting",
        "They are answered one by one.", '<a class="btn" href="#/inbox">Open Approvals</a>'));
    }
  } else if (o && state.inboxError && o.approvals.waiting) {
    items.push(homeNeed("approvals", "approvals", esc(homePlural(o.approvals.waiting, "approval")) + " waiting",
      "They could not be shown here.", '<a class="btn" href="#/inbox">Open Approvals</a>'));
    count += o.approvals.waiting;
  }
  var sessions = o ? homeSessionNeeds(state, o) : { items: [], folds: [], count: 0 }, slow = homeSlowNeeds(state, harnesses);
  // A pause first (the user can end it now), then logins and configuration, then what died.
  var rest = sessions.items.filter(function (i) { return /^paused:/.test(i.key); }).concat(slow,
    sessions.items.filter(function (i) { return !/^paused:/.test(i.key); }));
  count += sessions.count + slow.length;
  if (rest.length > HOME_NEEDS + 1) {
    var more = rest.splice(HOME_NEEDS);
    folds.push({ key: "fold:rest", html: '<li class="need home-row home-fold" data-key="fold:rest" data-kind="rest"><details class="home-fold-details" data-fold="rest"><summary>' +
      more.length + ' more</summary><ul class="needs home-fold-list">' + more.map(function (i) { return i.html; }).join("") + "</ul></details></li>" });
  }
  return { items: items.concat(rest, folds, sessions.folds), count: count };
}

/* --- working now: one strip per run ---------------------------------------------------------- */

/* A flow waits when every session at work in its step does. */
function homeWaits(r) {
  var kids = r.children || [];
  return listStateLabel(r) === "waiting" || (kids.length > 0 && kids.every(function (c) { return listStateLabel(c) === "waiting"; }));
}

function homeFlightState(r) {
  var label = homeWaits(r) && !r.pause ? "waiting" : listStateLabel(r), p = r.progress, step = p ? homeWords(p.step) : "";
  if (r.pause) return ["paused", "Paused, " + pauseResume(r.pause, r.session_id).text];
  if (label === "waiting") return ["waiting", [r].concat(r.children || []).some(function (x) { return x.approvals_live; }) ? "Waiting for your answer" : "Waiting"];
  if (label === "queued") return ["queued", r.queue && r.queue.position ? "Number " + r.queue.position + " in the queue" : "In the queue"];
  if (label !== "working") return ["unknown", homeWords(label || "unknown")];
  var tasks = homeStepsOf(r).reduce(function (n, s) { return n + (s.state === "running" ? s.tasks.filter(function (t) { return t === "running"; }).length : 0); }, 0);
  return ["running", !step ? "Working" : tasks > 1 ? step + " with " + tasks + " agents" : "Working on " + step + (p.attempt > 1 ? ", attempt " + p.attempt : "")];
}

/* A flow's steps for the strip, with the states of the agents working in the current one. */
function homeStepsOf(r) {
  var steps = (r.flow && r.flow.steps) || [], waiting = homeWaits(r);
  return steps.map(function (s) {
    var mine = (r.children || []).filter(function (c) { return c.flow_step && c.flow_step.step === s.id; });
    var tasks = s.tasks && s.tasks.length ? s.tasks : s.state === "running" && mine.length > 1
      ? mine.map(function (c) { return { working: "running", waiting: "waiting", queued: "queued" }[listStateLabel(c)] || "unknown"; }) : [];
    return { name: homeWords(s.id), state: s.state === "running" && waiting ? "waiting" : s.state, tasks: tasks };
  });
}

/* "Step 3 of 5, Build": the strip's words where it cannot be drawn. */
function homeStepText(r) {
  return r.progress ? "Step " + r.progress.index + " of " + r.progress.total + ", " + homeWords(r.progress.step) : "";
}

/* Who is at work: the sessions a running flow's step launched (linked by their recorded
 * `flow_step`, or the flow's live view naming them), each with its harness and model. A step
 * with an approval waiting on you says so, as Needs you and Sessions do, unless the flow's
 * own line says it already (`said`). */
function homeChildrenHtml(children, said) {
  if (!children || !children.length) return "";
  var shown = children.slice(0, 4);
  return '<ul class="home-children">' + shown.map(function (c) {
    var label = listStateLabel(c);
    return '<li class="home-child" data-session="' + esc(c.session_id) + '"><a href="#/sessions/' + encodeURIComponent(c.session_id) + '">' + esc(homeWho(c)) + "</a>" +
      (label === "working" || label === said ? "" : " " + homeState(label === "waiting" || label === "queued" ? label : "unknown", label)) + "</li>";
  }).join("") + (children.length > shown.length ? '<li class="home-child">and ' + (children.length - shown.length) + " more</li>" : "") + "</ul>";
}

function homeFlight(r, twice) {
  var word = homeFlightState(r), task = fmt.truncate(firstLine(r.task), 120), name = homeName(r), live = r.in_flight;
  var at = new Date(r.created_at).getTime(), clock = word[0] !== "queued" && word[0] !== "paused";
  var now = [];  // the live view's own facts; nothing when it has none
  if (live && !live.paused && live.running !== false) {
    if (typeof live.turns === "number") now.push("turn " + live.turns);
    if (live.last_activity_at) now.push("last activity " + fmt.when(live.last_activity_at));
  }
  return { key: (r.pause ? "paused:" : "run:") + r.session_id, html: '<li class="flight home-row" data-key="' + (r.pause ? "paused:" : "run:") + esc(r.session_id) + '" data-kind="' + (r.pause ? "paused" : "running") + '">' +
    '<div class="flight-what"><p class="flight-name">' + homeSessionLink(r) + (twice ? ' <code>' + esc(String(r.session_id).slice(0, 8)) + "</code>" : "") + "</p>" +
    '<p class="flight-task">' + esc(task && task !== name ? task : "") + "</p>" +
    '<p class="flight-state">' + homeState(word[0], word[1]) + "</p></div>" +
    '<div class="strip" data-keep></div>' +
    '<div class="flight-time">' + (!clock ? "<b></b>" : isNaN(at) ? "<b>unknown</b>elapsed"
      : '<b data-keep data-clock="up" data-at="' + at + '"></b>elapsed') + "</div>" +
    '<div class="flight-who">' + (r.kind === "flow" ? homeChildrenHtml(r.children, word[0]) : '<ul class="home-children"><li class="home-child">' + esc(homeWho(r)) + "</li></ul>") +
    (now.length ? '<span class="home-live">' + esc(homeCap(now.join(", "))) + "</span>" : "") + "</div></li>" };
}

/* The rows of Working now: what runs, then flows on a pause that ends by itself. */
function homeFlights(o) {
  var auto = o.attention.paused.items.filter(function (r) { return r.pause.resume === "automatic"; });
  return o.running.items.concat(auto);
}

/* Draw each strip at the width it has: its text is never scaled. */
function homeDrawStrips(state) {
  var shape = document.querySelector("#home-start .home-shape");
  if (shape && shape.clientWidth && typeof flowline === "function") {
    homeSet(shape, flowline([[{ name: "Plan" }], [{ name: "Build" }, { name: "Test" }], [{ name: "Review" }], [{ name: "Result" }]],
      shape.clientWidth, { label: "The shape of a flow: plan, build and test at the same time, review, result" }));
  }
  if (!state.overview || !el("home-running-list")) return;
  var rows = {};
  homeFlights(state.overview).forEach(function (r) { rows[(r.pause ? "paused:" : "run:") + r.session_id] = r; });
  el("home-running-list").querySelectorAll(".flight").forEach(function (node) {
    var r = rows[node.getAttribute("data-key")], strip = node.querySelector(".strip");
    if (!r || !strip || !strip.clientWidth || node.hasAttribute("data-gone")) return;
    var steps = homeStepsOf(r);
    var html = !steps.length ? "" : typeof flowline === "function"
      ? flowline(steps.map(function (s) { return [s]; }), strip.clientWidth) : '<p class="flight-step">' + esc(homeStepText(r)) + "</p>";
    homeSet(strip, html);
  });
}

/* --- today -------------------------------------------------------------------------------------- */

function homeUsd(value) { return value > 0 && value < 0.01 ? "under $0.01" : "$" + value.toFixed(2); }

function homeFact(label, value, note) {
  return "<div><dt>" + esc(label) + "</dt><dd" + (value === "unknown" ? " data-unknown" : "") + ">" + esc(value) + "</dd>" +
    (note ? '<dd class="fact-note">' + esc(note) + "</dd>" : "") + "</div>";
}

/* Which harnesses left a figure out. */
function homeMissing(rows, what) {
  var names = (rows || []).map(function (r) { return homeHarnessName(r.harness); });
  return names.length ? homeList(names) + " did not report " + what + ". " : "";
}

function homeFactsHtml(state) {
  var t = state.today;
  if (!t) {
    if (!state.todayError) return "";
    return '<dl class="facts">' + ["finished today", "tokens today", "cost today"].map(function (l) { return homeFact(l, "unknown"); }).join("") + "</dl>" +
      homeError("today's figures", state.todayError, "today");
  }
  var f = t.finished, tokens = t.tokens, cost = t.cost, said = t.reported_cost, notes = [];
  if (f.failed) notes.push(f.failed + " failed");
  if (f.other) notes.push(f.other + " stopped");
  var left = homeMissing(t.no_tokens, "tokens");
  // Nothing recorded is zero only when nothing ran that could have recorded something.
  var tokenText = tokens.total !== null ? fmt.tokens(tokens.total) : tokens.state === "none" && !left && !t.still_open ? "none" : "unknown";
  var tokenNote = (tokens.state === "partial" ? "At least: " + homePlural(tokens.unknown_calls, "call") + " recorded no count. " : "") + left;
  var metered = typeof cost.known_usd === "number" ? cost.known_usd : null, reported = typeof said.known_usd === "number" ? said.known_usd : null;
  var costLeft = homeMissing(t.no_cost, "a cost");
  var costText = metered !== null ? homeUsd(metered) : reported !== null ? homeUsd(reported)
    : cost.state === "none" && said.state === "none" && !costLeft && !t.still_open ? "none" : "unknown";
  // The harness's own estimate is never added to what Garuda metered (usage-and-limits.md).
  var costNote = (metered !== null && reported !== null ? "Metered. The harnesses report " + homeUsd(reported) + " more, by their own estimate. "
    : reported !== null ? "By the harnesses' own estimate. " : "") +
    (cost.unpriced_records && cost.state !== "none" ? homePlural(cost.unpriced_records, "call") + (cost.unpriced_records === 1 ? " has" : " have") + " no price. " : "") +
    (said.sessions_unknown && reported !== null && !costLeft ? homePlural(said.sessions_unknown, "report") + (said.sessions_unknown === 1 ? " is" : " are") + " incomplete. " : "") + costLeft;
  var zone = "", from = new Date(t.since * 1000);
  try { zone = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { /* the browser does not say */ }
  return '<dl class="facts">' + homeFact("finished today", f.total ? String(f.total) : "none", notes.join(", ")) +
    homeFact("tokens today", tokenText, tokenNote.trim()) + homeFact("cost today", costText, costNote.trim()) + "</dl>" +
    '<p class="home-day">Today began at ' + esc(from.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })) +
    (zone ? ", " + esc(zone.replace(/_/g, " ")) + " time" : ", your time") + ". " +
    (t.still_open ? "Tokens and cost of " + homePlural(t.still_open, "open run") + " come when " + (t.still_open === 1 ? "it ends. " : "they end. ") : "") +
    '<a href="#/usage">Usage</a></p>';
}

/* --- finished ------------------------------------------------------------------------------------ */

function homeEnded(iso) {
  var at = new Date(iso);
  if (isNaN(at.getTime())) return "time unknown";
  var day = homeDayStart();
  if (at >= day) return at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  day.setDate(day.getDate() - 1);
  return at >= day ? "Yesterday" : at.toLocaleDateString([], { month: "short", day: "numeric" });
}

function homeSpan(row) {
  var ms = new Date(row.updated_at) - new Date(row.created_at);
  if (!(ms > 0)) return "";
  return ms < 60000 ? Math.max(1, Math.round(ms / 1000)) + " s" : ms < 3600000 ? Math.round(ms / 60000) + " min"
    : ms < 86400000 ? (ms / 3600000).toFixed(1) + " h" : Math.round(ms / 86400000) + " days";
}

var HOME_OUTCOMES = { completed: "Done", failed: "Failed", cancelled: "Stopped", refused: "Refused" };

/* The check's own result beside the outcome: "done" never stands for "checked". */
function homeVerified(v) {
  v = v || {};
  var by = v.authority ? " by " + (v.authority === "user-config" ? "your checks" : v.authority) : "";
  if (v.status === "passed") return homeState("completed", "Verified" + by);
  if (v.status === "failed") return homeState("failed", "Verification failed" + (by ? "," + by : ""));
  return homeState("unknown", v.status === "unavailable" ? "Not verified" : "Verification " + (v.status || "unknown").replace(/_/g, " "));
}

function homeFinishedItem(r) {
  var outcome = (r.state && r.state.outcome) || "unknown", name = homeName(r), task = fmt.truncate(firstLine(r.task), 110);
  var known = Object.prototype.hasOwnProperty.call(HOME_OUTCOMES, outcome);
  return { key: "recent:" + r.session_id, html: '<li data-key="recent:' + esc(r.session_id) + '"><a class="row-item home-done" href="#/sessions/' + encodeURIComponent(r.session_id) + '">' +
    homeState(outcome === "refused" ? "failed" : outcome, known ? HOME_OUTCOMES[outcome] : "Outcome " + outcome, ' data-outcome="' + esc(outcome) + '"') +
    '<span class="row-name">' + esc(name) + '<span class="row-note">' + (task && task !== name ? esc(task) : esc(homeWho(r))) + "</span></span>" +
    '<span class="home-check">' + homeVerified(r.verification) + "</span>" +
    '<span class="row-end">' + "<span>" + esc(homeEnded(r.updated_at)) + "</span> <span>" + esc(homeSpan(r)) + "</span></span></a>" + resumeLinkHtml(r) + "</li>" };
}

/* --- get started: from a fresh install to a first run ---------------------------------------
 * Shown until a first session exists. Each step is ticked from what the reads say; a login
 * nobody checked is "not checked yet", never a guess. The commands are the quickstart's. */
var HOME_QUICKSTART = "https://darshan2104.github.io/Garuda-openagent/overview/quickstart/";
var HOME_LOGINS = { claude: "claude auth login", codex: "codex login" };
var HOME_FIRST_RUN = 'garuda run -t "Summarize this repository in three short bullet points."';

/* Whether a native model could run: "ready", "missing" (no credential for any), or "unknown". */
function homeNativeModel() {
  var native = STATE.config && STATE.config.native_models;
  if (!native) return "unknown";
  var states = [native.default].concat(native.aliases || []).map(function (m) { return (m && m.credential) || {}; });
  if (states.some(function (c) { return c.ready; })) return "ready";
  return states.every(function (c) { return c.state === "missing_key" || c.state === "subscription"; }) ? "missing" : "unknown";
}

/* Until a first session exists: one clear action, and the way from a terminal. */
function homeStartHtml(state) {
  var o = state.overview;
  if (!o || !state.setup || !state.providers || o.sessions_total || (o.unreadable_sessions || {}).count) return "";
  var roles = state.setup.roles || [];
  var used = homeHarnesses(state).map(function (h) { return h.id; });
  var cards = (state.providers.harnesses || []).filter(function (c) {
    return c.id !== "native" && c.available && (!roles.length || used.indexOf(c.id) >= 0);
  });
  var loggedIn = cards.filter(function (c) { return homeLoginReading(c).state === "authenticated"; })[0];
  var key = homeNativeModel() === "ready";
  var quickstart = '<a href="' + HOME_QUICKSTART + '" target="_blank" rel="noopener noreferrer">quickstart</a>';

  var known = cards.filter(function (c) { return HOME_LOGINS[c.id]; });
  var logins = known.map(function (c) { return homeCommand(HOME_LOGINS[c.id]); });
  var login = loggedIn ? esc(loggedIn.id) + " is logged in." : key ? "A model key is set for Garuda's own agent."
    : (logins.length ? logins.join(" or ") + " Already logged in? " + homeCommand("garuda doctor --runtime " + known[0].id) + " records it."
      : "Install Claude Code or Codex first: the " + quickstart + " has the commands.") +
      " A model API key works too (" + quickstart + ").";
  var broken = (state.setup.diagnostics || []).some(function (d) { return d.level === "error" && /^config\./.test(d.code || ""); });
  var init = roles.length ? homePlural(roles.length, "role") + " configured."
    : broken ? 'Your garuda.yaml has an error: <a href="#/setup">Setup</a> says what to fix.'
    : homeCommand("garuda init") + " It proposes them from the harnesses it finds." +
      (key && !loggedIn ? " Optional with a model key; flows need it." : "");
  var flows = STATE.health && STATE.health.capabilities && STATE.health.capabilities.starter_start;
  var run = homeCommand(HOME_FIRST_RUN) + " Run it in your project's folder" +
    (flows ? ', or start one from <a href="#/start">Start</a>.' : ".");
  function step(name, title, done, html) {
    return '<li data-step="' + name + '" data-done="' + done + '">' + homeState(done ? "completed" : "queued", done ? "Done" : "To do") +
      "<div><strong>" + title + "</strong><p>" + html + "</p></div></li>";
  }
  // Nothing to run with yet: connecting comes before starting, so the steps are open.
  var ready = !!(loggedIn || key) && (roles.length > 0 || key);
  return '<div class="blank">' + '<div class="home-shape" data-keep></div>' +
    "<p>" + (flows ? "Pick a flow, say what you want done, and watch the agents work here."
      : canWrite() ? "This dashboard cannot start a flow on this computer. Start one in a terminal and watch it work here."
      : "This dashboard is read-only. Start a run in a terminal and watch it work here.") + "</p>" +
    '<div class="blank-actions">' + (flows ? '<a class="btn btn-primary btn-large" href="#/start">Start your first flow</a>' : "") +
    (ready ? "" : '<a class="btn btn-large' + (flows ? " btn-quiet" : "") + '" href="#/setup">Connect a model first</a>') + "</div></div>" +
    '<details class="home-steps"' + (ready && flows ? "" : " open") + "><summary>From a terminal, in three steps</summary><ol>" +
    step("login", "Log in to a harness", !!(loggedIn || key), login) +
    step("init", "Set up your roles", roles.length > 0, init) +
    step("run", "Start a first run", false, run) + "</ol></details>";
}

/* --- the sentence and the page --------------------------------------------------------------------- */

function homeError(what, err, retry) {
  return '<div class="home-error" role="alert" data-home-error="' + esc(retry) + '">Garuda could not read ' + esc(what) + ": " +
    esc(err && err.message ? err.message : "no answer") +
    ' <button type="button" class="btn btn-small" data-home-retry="' + esc(retry) + '">Try again</button></div>';
}

/* "1 flow is working." and what else is in progress when nothing works. */
function homeWorkingText(o) {
  var working = { flow: 0, run: 0 }, waiting = 0, queued = 0;
  o.running.items.forEach(function (r) {
    var word = homeFlightState(r)[0];
    if (word === "running") working[r.kind === "flow" ? "flow" : "run"] += 1;
    else if (word === "waiting") waiting += 1;
    else if (word === "queued") queued += 1;
  });
  // The server lists 50 at most: beyond that only their number is known, not what each does.
  if (o.running.items.length >= 50) return "More than " + (o.running.items.length - 1) + " runs are in progress.";
  var parts = [["flow", working.flow], ["run", working.run]].filter(function (p) { return p[1]; })
    .map(function (p) { return homePlural(p[1], p[0]); });
  var total = working.flow + working.run;
  if (total) return homeList(parts) + (total === 1 ? " is" : " are") + " working.";
  if (waiting) return homePlural(waiting, "run") + (waiting === 1 ? " is" : " are") + " waiting.";
  if (queued) return homePlural(queued, "run") + (queued === 1 ? " is" : " are") + " in the queue.";
  var auto = homeFlights(o).length - o.running.items.length;
  if (auto) return homePlural(auto, "flow") + (auto === 1 ? " is" : " are") + " paused for now.";
  return "Nothing is working.";
}

function homeNeedText(count, checked) {
  if (count) return "<span>" + homePlural(count, "thing") + (count === 1 ? " needs" : " need") + " you.</span>";
  return '<span class="quiet">' + (checked === "all" ? "Nothing needs you." : checked === "pending" ? "Checking what needs you…"
    : "Not everything could be checked.") + "</span>";
}

/* Under the sentence: that the page is old, or what "nothing needs you" did not cover. */
function homeSubHtml(state, harnesses, checked) {
  var old = ["overview", "inbox", "today"].filter(function (key) { return state[key] && state[key + "Error"]; })[0];
  if (old) {
    return '<p class="lead-sub home-old" role="alert" data-home-error="' + old + '">This is how it was at ' + esc(new Date(state[old + "At"]).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })) +
      ". It could not be read again: " + esc(state[old + "Error"].message || "no answer") +
      ' <button type="button" class="btn btn-small" data-home-retry="all">Try again</button></p>';
  }
  if (checked === "all" && !state.setup.roles.length && homeNativeModel() === "missing" && state.overview.sessions_total) {
    return '<p class="lead-sub">There is no role and no model key, so nothing can run from here. <a href="#/setup">Open Setup</a></p>';
  }
  var unread = (harnesses || []).filter(function (h) { return !h.unavailable && h.reading.state !== "authenticated" && h.reading.state !== "logged_out"; });
  return unread.length ? '<p class="lead-sub" id="home-unchecked">The login of ' + esc(homeList(unread.map(function (h) { return homeHarnessName(h.id); }))) +
    (unread.length === 1 ? " was" : " were") + ' not confirmed. <a href="#/providers">Check</a></p>' : "";
}

function homeSkeletonHtml() {
  var y = 0, rows = [[52, 46, 12], [38, 46, 34], [60, 40, 0]];
  return '<span class="visually-hidden">Loading</span><svg class="bone" height="178" aria-hidden="true">' + rows.map(function (r) {
    var rect = '<rect x="0" y="' + y + '" width="' + r[0] + '%" height="' + r[1] + '" rx="10"/>';
    y += r[1] + r[2];
    return rect;
  }).join("") + "</svg>";
}

function homeRenderAll(state) {
  var root = el("home-root");
  if (!root || HOME !== state) return;
  homeAnchored(root, function () { homePaint(state, root); });
}

function homePaint(state, root) {
  var o = state.overview, harnesses = homeHarnesses(state);
  var start = homeStartHtml(state);
  var phase = !o && state.overviewError ? "error" : !o ? "loading" : start ? "first" : "ready";
  root.setAttribute("data-phase", phase);
  var busy = homeBusy(root) || homeSettling(state), left = false;

  // What needs the user.
  var needs = homeNeeds(state, harnesses), list = el("home-attention-list");
  if (start) {  // the first steps already say how to log in and set up
    needs.items = needs.items.filter(function (i) { return !/^harness:|^config$/.test(i.key); });
    needs.count = needs.items.length;
  }
  left = homePatchList(list, needs.items, busy, homeNeedGone) || left;
  if (!(busy && homeBusy(list))) homeApplyFolds(list);
  var pending = (!state.setup && !state.setupError) || (!state.providers && !state.providersError) || (!state.inbox && !state.inboxError);
  var failed = state.overviewError || state.inboxError || state.setupError || state.providersError;
  var checked = pending ? "pending" : failed ? "part" : "all";
  var status = "";
  if (!state.inbox && state.inboxError) status += homeError("the approvals", state.inboxError, "inbox");
  if (state.setupError) status += homeError("your configuration", state.setupError, "setup");
  if (state.providersError) status += homeError("the harnesses", state.providersError, "providers");
  if (o && o.approvals.expired) {
    status += '<p class="home-note">' + esc(homePlural(o.approvals.expired, "request")) + " ran out of time and will be denied.</p>";
  }
  homeSet(el("home-attention-status"), status);
  el("home-attention").hidden = !list.children.length && !status && !RT_LOGIN.session;

  // The sentence, or the shape of it, or that there is none.
  var lead = el("home-lead");
  if (phase === "loading") {
    lead.setAttribute("role", "status");
    homeSet(lead, homeSkeletonHtml());
  } else {
    lead.removeAttribute("role");
    homeSet(lead, phase === "error" ? '<span class="home-bad">Garuda could not read your runs.</span>'
      : phase === "first" ? "<span>Nothing has run yet.</span>" : "<span>" + esc(homeWorkingText(o)) + "</span>" + homeNeedText(needs.count, checked));
  }
  homeSet(el("home-sub"), phase === "error" ? '<div role="alert" data-home-error="overview"><p class="lead-sub">' + esc(homeCap(state.overviewError.message || "it gave no answer")) +
      '</p><p class="lead-sub">Work already started keeps going. This page tries again by itself.</p>' +
      '<div class="blank-actions"><button type="button" class="btn btn-primary btn-large" data-home-retry="all">Try again</button></div></div>'
    : phase === "ready" ? homeSubHtml(state, harnesses, checked) : "");
  if (state.needs !== null && needs.count > state.needs && phase === "ready") el("home-said").textContent = homePlural(needs.count, "thing") + (needs.count === 1 ? " needs you" : " need you");
  if (phase === "ready" && !pending) state.needs = needs.count;

  homeSet(el("home-facts"), phase === "ready" ? homeFactsHtml(state) : "");
  homeSet(el("home-unreadable"), unreadableNote(o));
  homeSet(el("home-start"), phase === "loading" ? '<svg class="bone" height="260" aria-hidden="true"><rect width="100%" height="122" rx="18"/><rect y="134" width="100%" height="122" rx="18"/></svg>' : start);

  // Working now.
  var flights = phase === "ready" ? homeFlights(o) : [], names = {};
  flights.forEach(function (r) { names[homeName(r)] = (names[homeName(r)] || 0) + 1; });
  left = homePatchList(el("home-running-list"), flights.slice(0, HOME_FLIGHTS).map(function (r) {
    return homeFlight(r, names[homeName(r)] > 1);
  }), busy, homeFlightGone) || left;
  el("home-running").hidden = !el("home-running-list").children.length;
  var hidden = phase === "ready" ? Math.max(0, o.running.total - o.running.items.length) + Math.max(0, flights.length - HOME_FLIGHTS) : 0;
  homeSet(el("home-running-status"), hidden ? '<p class="home-note">And ' + hidden + ' more. <a href="#/activity">All activity</a></p>' : "");

  // Finished. New rows go on top, so the list waits while the user is in it.
  var recent = el("home-recent-list"), done = phase === "ready" ? (o.finished || o.recent) : [];
  if (busy && homeBusy(recent)) left = true;
  else homePatchList(recent, done.slice(0, HOME_FINISHED).map(homeFinishedItem), false);
  el("home-recent").hidden = !recent.children.length;

  homeDrawStrips(state);
  state.deferred = left || homeSettling(state);
  if (!state.deferred) state.settled = {};
  homeTick(state);
}

/* --- clicks ---------------------------------------------------------------------------------------- */

function homeClicked(state, event) {
  var chat = event.target.closest("[data-open-chat]");
  if (chat) { event.preventDefault(); goToChat(chat.getAttribute("data-open-chat")); return; }
  var act = event.target.closest(".home-approval button[data-act]");
  if (act) { homeAnswer(state, act); return; }
  var login = event.target.closest("#home-attention-list button[data-rt-login]");
  if (login) {
    Promise.resolve(rtLoginStart(login)).then(function () {
      if (HOME !== state) return;
      homeRenderAll(state);
      rtReveal("rt-login-panel");
    });
    return;
  }
  var retry = event.target.closest("button[data-home-retry]");
  if (!retry) return;
  // The message is drawn again even if the next try fails the same way.
  ["home-attention-status", "home-sub", "home-facts"].forEach(function (id) { el(id).homeHtml = null; });
  retry.disabled = true;
  homeRetry(state);
}

/* The login ended (views_runtimes.js): read the harness state again; the row goes if it worked. */
function homeLoginFinished() { if (HOME) homeLoadSlow(HOME); }

/* A resume was admitted (views_flows.js): the flow moves to Working now on the next read. */
function homeResumed() { if (HOME) homeLoad(HOME, "/api/overview", "overview"); }
