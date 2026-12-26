/* Approvals from any page: the count in the top bar and the sheet it opens.
 *
 * The sheet lists what the Approvals page (#/inbox, views_sessions.js) lists and answers it
 * the same way, bound to the digest it showed: answerInboxApproval() sends the answer, so
 * there is one answering path. Expired requests stay on the page only. While it is open the
 * sheet polls; cards are added and removed, never rebuilt, so nothing moves under a click. */

"use strict";

var APPROVALS_SHEET = { poller: null };

/* What can still be answered: this dashboard's own asks first (they expire with the
 * heartbeat), then the session files' requests. A step's file request for a live ask is the
 * same approval, listed and counted once. */
function openApprovals(payload) {
  var live = ((payload && payload.live) || []).map(function (a) { return Object.assign({ source: "dashboard-operation" }, a); });
  var covered = coveredApprovalKeys(live);
  return live.concat(((payload && payload.approvals) || []).filter(function (a) {
    return !a.expired && !covered[a.session_id + "\u0000" + a.approval_id];
  }));
}

/* `count` is null when the last check failed: then the button claims neither a number nor
 * "No approvals". */
function paintApprovalsButton(count) {
  var button = el("approvals-button"), number = el("nav-inbox-count");
  number.hidden = !count;
  number.textContent = count ? (count > 99 ? "99+" : String(count)) : "";
  el("approvals-word").textContent = count === null ? "Approvals" : !count ? "No approvals" : count === 1 ? "approval" : "approvals";
  button.toggleAttribute("data-waiting", !!count);
  button.title = count === null ? "Could not check for approvals"
    : count ? count + " waiting for your answer (a)" : "Nothing is waiting for your answer (a)";
}

function sheetNeedHtml(a) {
  var live = a.source === "dashboard-operation";
  var href = a.session_id ? "#/sessions/" + encodeURIComponent(a.session_id) +
    (live ? "?operation=" + encodeURIComponent(a.operation_id) : "") : "";
  var name = esc(a.name || (a.session_id ? String(a.session_id).slice(0, 8) : "A flow started here"));
  var task = a.chat && a.chat.message ? a.chat.message : a.task;
  var when = live ? "waiting " + fmt.duration(a.waiting_ms || 0)
    : typeof a.expires_at === "number" ? expiryText(a.expires_at) : "";
  return '<li class="need sheet-need" data-kind="approval" tabindex="-1" data-digest="' + esc(a.digest) + '"' +
    (live ? ' data-live="1" data-ask="' + esc(a.ask_id) + '" data-owner="' + esc(a.owner) + '"'
          : ' data-session="' + esc(a.session_id) + '" data-approval="' + esc(a.approval_id) + '"') + ">" +
    '<p class="need-title">Allow this?</p>' +
    '<p class="need-from">' + (href ? '<a href="' + href + '">' + name + "</a>" : name) + (when ? ", " + esc(when) : "") +
    (task ? "<br>" + esc(fmt.truncate(String(task).split("\n")[0], 120)) : "") + "</p>" +
    "<pre>" + esc(a.action) + "</pre>" +
    '<div class="need-actions">' + (canAnswer()
      ? '<button type="button" class="btn" data-act="allow">Allow</button><button type="button" class="btn" data-act="deny">Deny</button>'
      : "<span>This dashboard is read-only. Answer in the terminal.</span>") +
    '<span class="approval-result" aria-live="polite"></span></div></li>';
}

function setSheetNote(text) {
  var note = el("sheet-note");
  if (note.textContent !== text) note.textContent = text;
  note.hidden = !text;
}

function refreshApprovalsSheet() {
  var list = el("sheet-list");
  return api("/api/inbox", { keep: true }).then(function (payload) {
    if (!el("approvals-sheet").open) return;
    var items = openApprovals(payload);
    // Listing an ask here opens its run in this tab: the app-level watcher keeps it alive.
    items.forEach(function (a) { if (a.source === "dashboard-operation") watchOperation(a.owner); });
    var hadFocus = list.contains(document.activeElement);
    syncApprovalCards(list, items, sheetNeedHtml);
    if (hadFocus && !list.contains(document.activeElement)) el("sheet-title").focus();
    setSheetNote(items.length ? "" : "Nothing is waiting for you.");
    paintApprovalsButton(items.length);
  }).catch(function (err) {
    if (err.status === 401) { el("approvals-sheet").close(); return; }  // the page says so
    setSheetNote((list.children.length ? "Could not refresh. This is the last list. " : "Could not load approvals. ") + apiErrorText(err));
  });
}

function openApprovalsSheet() {
  var sheet = el("approvals-sheet");
  if (sheet.open) return;
  // On the Approvals page the same requests are already on screen.
  if (routeSection(location.hash) === "inbox") { view().focus(); return; }
  el("sheet-list").textContent = "";
  setSheetNote("Loading approvals…");
  sheet.showModal();
  el("sheet-title").focus();
  if (APPROVALS_SHEET.poller) APPROVALS_SHEET.poller.stop();
  APPROVALS_SHEET.poller = new Poller(refreshApprovalsSheet, INBOX_POLL_MS).start();
}

el("approvals-button").addEventListener("click", openApprovalsSheet);
el("sheet-close").addEventListener("click", function () { el("approvals-sheet").close(); });
el("approvals-sheet").addEventListener("close", function () {
  if (this.open) return;  // the event comes late: the sheet was opened again meanwhile
  if (APPROVALS_SHEET.poller) APPROVALS_SHEET.poller.stop();
  APPROVALS_SHEET.poller = null;
});
el("approvals-sheet").addEventListener("click", function (event) {
  if (event.target === this || event.target.closest("a[href]")) { this.close(); return; }
  var button = event.target.closest("button[data-act]");
  if (!button || button.disabled) return;
  var item = button.closest(".need");
  item.focus();  // the buttons are disabled next, which would drop the focus
  answerInboxApproval(item, button.getAttribute("data-act") === "allow");
});
