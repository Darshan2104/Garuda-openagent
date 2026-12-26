/* Quick search: Cmd/Ctrl+K, or the Search button. A combobox over pages, flows and runs.
 *
 * Pages come from the navigation itself, so they always work, also when the dashboard cannot
 * be reached. Flows come from /api/flows and runs from /api/sessions, which searches every
 * session, not only recent ones. The three groups load and fail apart: a slow or failed one
 * says so in its own place, with "Try again" as a choice the arrow keys reach.
 *
 * Names here were written by agents, repositories and tasks: every row is built with
 * textContent, never with HTML. */

"use strict";

var FINDER_RUNS = 7;
var FINDER_FLOWS = 7;
var FINDER_WORKSPACES = 6;
var FINDER_DELAY_MS = 180;
var FINDER_IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || "");

// `seq` numbers the reads of a group: an answer to an older question is dropped.
var FINDER = {
  active: null, options: [], timer: null,
  flows: { rows: [], state: "idle", error: "", seq: 0 },
  runs: { rows: [], state: "idle", error: "", seq: 0 }
};

/* --- what can be found ------------------------------------------------------ */

function finderPages() {
  var pages = [];
  document.querySelectorAll(".place").forEach(function (place) {
    var id = place.getAttribute("data-place");
    var inside = Array.prototype.filter.call(document.querySelectorAll('.subnav[data-place="' + id + '"] .nav-link'),
      function (link) { return !link.hidden; });
    pages.push({ key: "place:" + id, name: navLabel(place), note: inside.map(navLabel).join(", "),
                 words: place.getAttribute("data-words") || "", href: place.getAttribute("href") });
    inside.forEach(function (link) {
      pages.push({ key: "page:" + link.getAttribute("data-nav"), name: navLabel(link), note: "in " + navLabel(place), inside: true,
                   words: link.getAttribute("data-words") || "", href: link.getAttribute("href") });
    });
  });
  pages.push({ key: "page:inbox", name: "Approvals", note: "", inside: true, words: "inbox allow deny waiting", href: "#/inbox" });
  return pages;
}

function finderFlow(row, workspace, several) {
  var own = row.source !== "packaged";
  return { key: "flow:" + workspace.index + ":" + row.name, name: String(row.name), words: String(row.description || ""), own: own,
           note: own && several ? "in " + fmt.tail(workspace.path, 28) : own ? "your flow" : "example flow",
           href: flowHref(row.name, workspace.index) };
}

/* The state words of the Sessions list as the drawn states (app.css `.state`). */
var FINDER_STATE = { working: "running", waiting: "waiting", queued: "queued", completed: "completed", failed: "failed",
                     crashed: "crashed", paused: "paused", cancelled: "cancelled", stopped: "cancelled" };

function finderRun(row) {
  var id = String(row.session_id);
  var task = String(row.task || "").split("\n")[0];
  var name = String(row.name || task || id.slice(0, 8));
  return { key: "run:" + id, name: name, words: task + " " + id, note: fmt.when(row.updated_at),
           sub: task && task !== name ? task : "", label: String(row.label || "unknown"),
           state: FINDER_STATE[row.label] || "unknown", href: "#/sessions/" + encodeURIComponent(id) };
}

/* 0 = no match; a name that starts with the text beats a word in it, then any part of it,
 * then the other words it is known by. Every typed word must appear. */
function finderScore(item, query) {
  if (!query) return 1;
  var name = item.name.toLowerCase(), all = name + " " + item.words.toLowerCase();
  if (!query.split(/\s+/).every(function (word) { return all.indexOf(word) !== -1; })) return 0;
  if (name.indexOf(query) === 0) return 4;
  if (name.split(/[^a-z0-9]+/).some(function (word) { return word.indexOf(query) === 0; })) return 3;
  return name.indexOf(query) !== -1 ? 2 : 1;
}

function finderMatches(items, query, limit) {
  return items.map(function (item, order) { return { item: item, order: order, score: finderScore(item, query) }; })
    .filter(function (m) { return m.score > 0; })
    .sort(function (a, b) { return b.score - a.score || a.order - b.order; })
    .slice(0, limit).map(function (m) { return m.item; });
}

function finderQuery() { return el("finder-input").value.trim().toLowerCase(); }

/* --- reading ------------------------------------------------------------------ */

/* Run `read` for one group and redraw; what is already listed stays while it loads. */
function finderLoad(group, read) {
  var seq = ++group.seq;
  group.state = "loading";
  drawFinder();
  return read().then(function (rows) {
    if (seq !== group.seq) return;
    group.rows = rows;
    group.state = "ready";
    drawFinder();
  }, function (err) {
    if (seq !== group.seq) return;
    if (err.status === 401) { el("finder").close(); return; }  // the page asks for the link
    group.state = "failed";
    group.error = apiErrorText(err);
    drawFinder();
  });
}

/* Every workspace's own flows and one copy of the packaged examples. One workspace that
 * cannot be read does not hide the others; the group fails only when none could be. */
function loadFinderFlows() {
  var spaces = ((STATE.config && STATE.config.workspaces) || []).slice(0, FINDER_WORKSPACES);
  if (!spaces.length) spaces = [{ index: 0, path: "" }];
  return finderLoad(FINDER.flows, function () {
    return Promise.all(spaces.map(function (space) {
      return api("/api/flows?workspace=" + encodeURIComponent(space.index), { keep: true })
        .then(function (data) { return { space: space, flows: (data && data.flows) || [] }; }, function (err) { return { error: err }; });
    })).then(function (answers) {
      var read = answers.filter(function (a) { return !a.error; });
      if (!read.length) throw answers[0].error;
      var own = [], packaged = [];
      read.forEach(function (a, i) {
        a.flows.forEach(function (row) {
          var item = finderFlow(row, a.space, spaces.length > 1);
          if (item.own) own.push(item); else if (i === 0) packaged.push(item);
        });
      });
      return own.concat(packaged);
    });
  });
}

function loadFinderRuns() {
  var query = finderQuery();
  return finderLoad(FINDER.runs, function () {
    return api("/api/sessions?limit=" + FINDER_RUNS + (query ? "&q=" + encodeURIComponent(query) : ""), { keep: true })
      .then(function (page) { return ((page && page.sessions) || []).map(finderRun); });
  });
}

/* --- drawing ------------------------------------------------------------------ */

function finderNode(tag, className, text) {
  var node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function finderOption(item) {
  var node = finderNode("li", "hit");
  node.id = "finder-hit-" + FINDER.options.length;
  node.setAttribute("role", "option");
  node.__item = item;
  var text = finderNode("span", "hit-text");
  text.appendChild(finderNode("span", "hit-name", item.name));
  if (item.sub) text.appendChild(finderNode("span", "hit-sub", item.sub));
  node.appendChild(text);
  var end = finderNode("span", "hit-end");
  if (item.state) {
    var state = finderNode("span", "state", item.label);
    state.setAttribute("data-state", item.state);
    end.appendChild(state);
  }
  if (item.note) end.appendChild(finderNode("span", "hit-note", item.note));
  node.appendChild(end);
  FINDER.options.push(node);
  return node;
}

function finderGroup(list, title, items, group, retry) {
  if (!items.length && (!group || group.state === "ready" || group.state === "idle")) return;
  var box = finderNode("li");
  box.setAttribute("role", "presentation");
  var inner = finderNode("ul", "hit-group");
  inner.setAttribute("role", "group");
  inner.setAttribute("aria-label", title);
  var head = finderNode("li", "hit-title", title);
  head.setAttribute("role", "presentation");
  inner.appendChild(head);
  items.forEach(function (item) { inner.appendChild(finderOption(item)); });
  if (group && group.state === "loading" && !items.length) {
    var wait = finderNode("li", "hit-wait", "Loading…");
    wait.setAttribute("role", "presentation");
    inner.appendChild(wait);
  }
  if (group && group.state === "failed") {
    inner.appendChild(finderOption({ key: "retry:" + title, name: "Try again", sub: "Could not load " + title.toLowerCase() + ". " + group.error, retry: retry }));
  }
  box.appendChild(inner);
  list.appendChild(box);
}

function drawFinder() {
  if (!el("finder").open) return;
  var query = finderQuery(), list = el("finder-hits"), top = list.scrollTop;
  list.textContent = "";
  FINDER.options = [];
  // With nothing typed, the five places are enough; the pages inside them appear as you type.
  finderGroup(list, "Pages", finderMatches(finderPages().filter(function (p) { return query || !p.inside; }), query, 6));
  finderGroup(list, "Flows", finderMatches(FINDER.flows.rows, query, query ? FINDER_FLOWS : 3), FINDER.flows, loadFinderFlows);
  finderGroup(list, query ? "Runs" : "Recent runs", FINDER.runs.state === "ready" ? FINDER.runs.rows
    // Still the rows of the last question: show the ones that also fit this one.
    : finderMatches(FINDER.runs.rows, query, FINDER_RUNS), FINDER.runs, loadFinderRuns);
  var loading = FINDER.flows.state === "loading" || FINDER.runs.state === "loading";
  var found = FINDER.options.filter(function (node) { return !node.__item.retry; }).length;
  if (!FINDER.options.length && !loading) {
    var none = finderNode("li", "hit-wait", "Nothing matches. Try a page, a flow name or part of a task.");
    none.setAttribute("role", "presentation");
    list.appendChild(none);
  }
  // A late answer must not move the choice: keep it by what it is, not by its position.
  var keep = FINDER.options.filter(function (node) { return node.__item.key === FINDER.active; })[0];
  chooseFinder(keep || FINDER.options[0] || null, false);
  list.scrollTop = top;
  var failed = FINDER.flows.state === "failed" || FINDER.runs.state === "failed";
  el("finder-status").textContent = (loading ? "Loading. " : "") + (failed ? "Part of the results could not be loaded. " : "") +
    (found === 1 ? "1 result" : found ? found + " results" : loading ? "" : "Nothing matches");
}

function chooseFinder(node, reveal) {
  FINDER.options.forEach(function (other) { other.setAttribute("aria-selected", String(other === node)); });
  FINDER.active = node ? node.__item.key : null;
  if (node) el("finder-input").setAttribute("aria-activedescendant", node.id);
  else el("finder-input").removeAttribute("aria-activedescendant");
  if (node && reveal) node.scrollIntoView({ block: "nearest" });
}

function moveFinder(step) {
  var count = FINDER.options.length;
  if (!count) return;
  var at = FINDER.options.findIndex(function (node) { return node.__item.key === FINDER.active; });
  chooseFinder(FINDER.options[(at + step + count) % count], true);
}

function openFinderHit(node) {
  if (!node) return;
  if (node.__item.retry) { node.__item.retry(); return; }
  el("finder").close();
  location.hash = node.__item.href;
}

/* --- opening and closing -------------------------------------------------------- */

function openFinder() {
  // Without a token there is nothing to search or to open.
  if (el("finder").open || el("token-panel")) return;
  toggleKeysHelp(false);
  if (el("approvals-sheet").open) el("approvals-sheet").close();
  el("finder-input").value = "";
  // Reset here, not on the dialog's `close` event: that one comes late, and closing and
  // reopening quickly would cancel the new search's reads.
  clearTimeout(FINDER.timer);
  FINDER.active = null;
  FINDER.runs.rows = [];
  el("finder").showModal();
  el("finder-input").focus();
  loadFinderFlows();
  loadFinderRuns();
}

function toggleFinder() {
  if (el("finder").open) el("finder").close(); else openFinder();
}

el("find-button").addEventListener("click", openFinder);
el("finder-close").addEventListener("click", function () { el("finder").close(); });
el("finder").addEventListener("click", function (event) {
  if (event.target === this) { this.close(); return; }
  openFinderHit(event.target.closest('[role="option"]'));
});
el("finder-hits").addEventListener("mousedown", function (event) { event.preventDefault(); });  // the field keeps the focus
el("finder-input").addEventListener("input", function () {
  FINDER.active = null;
  el("finder-hits").scrollTop = 0;
  clearTimeout(FINDER.timer);
  // The question changed: an answer to the last one must not land under this one.
  FINDER.runs.seq += 1;
  FINDER.runs.state = "loading";
  drawFinder();
  FINDER.timer = setTimeout(function () { if (el("finder").open) loadFinderRuns(); }, FINDER_DELAY_MS);
});
el("finder-input").addEventListener("keydown", function (event) {
  if (event.isComposing) return;  // Enter and the arrows belong to the input method
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    moveFinder(event.key === "ArrowDown" ? 1 : -1);
  } else if (event.key === "Enter") {
    event.preventDefault();
    openFinderHit(FINDER.options.filter(function (node) { return node.__item.key === FINDER.active; })[0]);
  }
});
onReconnect(function () {
  if (!el("finder").open) return;
  loadFinderFlows();
  loadFinderRuns();
});
["find-key", "keys-find"].forEach(function (id) { el(id).textContent = FINDER_IS_MAC ? "⌘K" : "Ctrl K"; });
