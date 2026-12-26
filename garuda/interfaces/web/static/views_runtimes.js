/* The runtimes view: harness picker, health, handoff, diff, and recovery.
 *
 * One-shot fetches over the pure routes (`/api/runtimes*`,
 * `/api/runs/<id>/{handoff,diff,recover}`) — no pollers here, so there is
 * nothing to leak across navigations. Mutating controls (prepare, recover)
 * render disabled unless the dashboard runs read-write; the server refuses
 * them too, and the disabled buttons say so rather than failing silently. */

"use strict";

function canWrite() {
  return !!(STATE.health && STATE.health.mode === "read-write");
}

function runtimesView() {
  render('<div class="loading">Loading runtimes…</div>');
  return loadRuntimes();
}

/* Read the board and draw it. What was typed on a board already on screen is kept. */
function loadRuntimes() {
  // Recent sessions only feed the session-id suggestions; failing to list them must not
  // keep the board from rendering.
  var sessions = api("/api/sessions?limit=50").then(function (p) { return (p && p.sessions) || []; },
                                                   function () { return []; });
  return Promise.all([api("/api/runtimes"), sessions])
    .then(function (both) {
      STATE.runtimes = both[0];
      STATE.rtSessions = both[1];
      STATE.rtDetail = null;
      renderRuntimes(both[0], null, null);
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      if (err.status === 401) { render(tokenRequiredPanel()); return; }
      render('<div class="notice err"><div class="notice-title">Could not load runtimes</div>' +
             '<div class="notice-body">' + esc(err.message) + "</div></div>");
    });
}

function rtPill(rt) {
  if (!rt.available) {
    // Health is the launched executable's (an adapter for claude/codex), not the login's.
    return '<span class="pill unknown">unavailable</span>' + (rt.unavailable_reason
      ? '<span class="stat-sub rt-unavailable-reason">' + esc(rt.unavailable_reason) + "</span>" : "");
  }
  return '<span class="pill success">available</span>';
}

var RT_INPUTS = ["rt-handoff-session", "rt-handoff-target", "rt-diff-session", "rt-recover-session"];

function renderRuntimes(runtimes, detail, detailId) {
  // Selecting a runtime re-renders the board; what was typed into the ops cards survives it.
  var typed = {};
  RT_INPUTS.forEach(function (id) {
    var node = el(id);
    if (node) typed[id] = {
      value: node.value, autofill: node.getAttribute("data-autofill"), dirty: node.getAttribute("data-dirty")
    };
  });
  var rows = runtimes.map(function (rt) {
    return "<tr" + (detailId === rt.runtime_id ? ' class="selected"' : "") + ">" +
      '<td><a href="#" data-rt="' + esc(rt.runtime_id) + '">' + esc(rt.runtime_id) + "</a></td>" +
      "<td>" + esc(rt.kind) + "</td>" +
      "<td>" + rtPill(rt) + "</td>" +
      "<td>" + esc(rt.version) + "</td>" +
      "<td>" + loginPill(rt.login_check) + rtLoginCell(rt) + "</td>" +
      "</tr>";
  }).join("");
  var detailHtml = '<p class="stat-sub" id="rt-detail">Click a runtime name for its executable, capabilities and auth guidance.</p>';
  if (detail) detailHtml = renderRtDetail(detail);
  render(
    '<div class="page-head"><h1>Runtimes</h1>' +
    '<span class="meta">' + runtimes.length + " harnesses</span>" +
    // Reading this page never runs a login check; renewing the record is the write-mode
    // Refresh the Providers page uses.
    (canWrite() ? '<button type="button" class="btn" id="rt-login-refresh">Refresh login checks</button>' +
                  '<span class="meta" id="rt-login-note"></span>' : "") + "</div>" +
    '<div class="table-wrap"><table class="table-stack" id="rt-table"><thead><tr>' +
    "<th>Runtime</th><th>Kind</th><th>Health</th><th>Version</th><th>Login</th>" +
    "</tr></thead><tbody>" + rows + "</tbody></table></div>" +
    '<div id="rt-login-panel">' + rtLoginPanelHtml() + "</div>" +
    detailHtml +
    renderRtOps() + rtDatalistsHtml(runtimes, STATE.rtSessions || [])
  );
  RT_INPUTS.forEach(function (id) {
    if (!typed[id]) return;
    var node = el(id), saved = typed[id];
    node.value = saved.value;
    if (saved.autofill !== null) node.setAttribute("data-autofill", saved.autofill);
    if (saved.dirty !== null) node.setAttribute("data-dirty", saved.dirty);
  });
  var target = el("rt-handoff-target");
  if (detailId && ((!target.value && !target.hasAttribute("data-dirty")) || target.getAttribute("data-autofill") === target.value)) {
    target.value = detailId;
    target.setAttribute("data-autofill", detailId);
  }
  target.addEventListener("input", function () { target.removeAttribute("data-autofill"); });
  var links = document.querySelectorAll("#rt-table a[data-rt]");
  for (var i = 0; i < links.length; i++) {
    links[i].addEventListener("click", function (ev) {
      ev.preventDefault();
      selectRuntime(ev.currentTarget.getAttribute("data-rt"));
    });
  }
  document.querySelectorAll("#rt-table button[data-rt-install]").forEach(function (button) {
    button.addEventListener("click", function () { selectRuntime(button.getAttribute("data-rt-install")); });
  });
  wireRtOps();
  wireRtLogin();
  var refresh = el("rt-login-refresh");
  if (refresh) refresh.addEventListener("click", function () {
    refresh.disabled = true;
    el("rt-login-note").textContent = "refreshing…";
    api("/api/providers/refresh", { method: "POST", body: {} })
      .then(function () { return loadRuntimes(); })
      .catch(function (err) { if (isSuperseded(err)) return; el("rt-login-note").textContent = err.message; refresh.disabled = false; });
  });
}

function rtDatalistsHtml(runtimes, sessions) {
  return '<datalist id="rt-runtime-ids">' + runtimes.map(function (rt) {
      return '<option value="' + esc(rt.runtime_id) + '">' + esc(rt.kind) + "</option>";
    }).join("") + "</datalist>" +
    '<datalist id="rt-session-ids">' + sessions.map(function (row) {
      return '<option value="' + esc(row.session_id) + '">' + esc((row.name || "") + " · " + (row.label || "")) + "</option>";
    }).join("") + "</datalist>";
}

function renderRtDetail(rt) {
  var caps = (rt.capabilities || []).join(", ") || "—";
  var warn = (rt.warnings || []).map(function (w) {
    return '<div class="notice-body">⚠ ' + esc(w) + "</div>";
  }).join("");
  var auth = (rt.auth_guidance || []).map(function (line) {
    return "<div>" + esc(line) + "</div>";
  }).join("");
  return '<div class="card" id="rt-detail"><h2>' + esc(rt.runtime_id) + "</h2>" +
    '<div class="meta">kind ' + esc(rt.kind) + " · version " + esc(rt.version) +
    "</div>" + (rt.login_check ? "<div class=\"meta\">" + loginPill(rt.login_check) + "</div>" : "") +
    (rt.executable ? '<div class="meta">executable <code>' + esc(rt.executable) + "</code></div>" : "") +
    '<div class="meta">capabilities: ' + esc(caps) + "</div>" +
    (auth ? '<div class="stack">' + auth + "</div>" : "") +
    warn + "</div>";
}

function selectRuntime(runtimeId) {
  api("/api/runtimes/" + encodeURIComponent(runtimeId))
    .then(function (detail) {
      STATE.rtDetail = detail;
      renderRuntimes(STATE.runtimes || [], detail, runtimeId);
      rtReveal("rt-detail");
    })
    .catch(function (err) {
      if (isSuperseded(err)) return;
      renderRuntimes(STATE.runtimes || [], null, null);
      var box = el("rt-select-error");
      if (box) {
        box.innerHTML = '<div class="notice err"><div class="notice-title">Could not inspect ' +
          esc(runtimeId) + '</div><div class="notice-body">' + esc(err.message) + "</div></div>";
      }
    });
}

/* The details and the login panel open below the table, off screen on a phone. */
function rtReveal(id) {
  var node = el(id);
  if (node && node.scrollIntoView) node.scrollIntoView({ block: "nearest" });
}

function renderRtOps() {
  var write = canWrite();
  var gate = write ? "" : '<div class="notice"><div class="notice-body">' +
    "Dashboard is read-only: prepare and recover actions are disabled.</div></div>";
  return '<div class="grid cols-4">' +
    '<div class="card"><h2>Handoff</h2>' +
    '<label>Session <input id="rt-handoff-session" list="rt-session-ids" autocomplete="off" placeholder="session id"></label>' +
    '<label>Target <input id="rt-handoff-target" list="rt-runtime-ids" autocomplete="off" placeholder="runtime id"></label>' +
    '<div class="row"><button type="button" class="btn" id="rt-handoff-preview">Preview</button>' +
    '<button type="button" class="btn btn-primary" id="rt-handoff-prepare"' +
    (write ? "" : " disabled") + ">Prepare</button></div>" +
    '<div id="rt-handoff-result"></div></div>' +
    '<div class="card"><h2>Diff</h2>' +
    '<label>Session <input id="rt-diff-session" list="rt-session-ids" autocomplete="off" placeholder="session id"></label>' +
    '<div class="row"><button type="button" class="btn" id="rt-diff-load">Load diff</button></div>' +
    '<div id="rt-diff-result"></div></div>' +
    '<div class="card"><h2>Recovery</h2>' +
    '<label>Session <input id="rt-recover-session" list="rt-session-ids" autocomplete="off" placeholder="session id"></label>' +
    '<div class="row"><button type="button" class="btn" id="rt-recover-classify">Classify</button>' +
    '<button type="button" class="btn btn-primary" id="rt-recover-run"' +
    (write ? "" : " disabled") + ">Recover</button></div>" +
    '<div id="rt-recover-result"></div></div>' +
    "</div>" + gate + '<div id="rt-select-error"></div>';
}

function rtResult(boxId, html) {
  var box = el(boxId);
  if (box) box.innerHTML = html;
}

function rtError(err) {
  return '<div class="notice err"><div class="notice-title">Request failed</div>' +
    '<div class="notice-body">' + esc(err.message) + "</div></div>";
}

function wireRtOps() {
  el("rt-handoff-preview").addEventListener("click", function () {
    var sid = el("rt-handoff-session").value.trim();
    var target = el("rt-handoff-target").value.trim();
    if (!sid || !target) {
      rtResult("rt-handoff-result", '<div class="notice err"><div class="notice-body">' +
        "Session and target are both required.</div></div>");
      return;
    }
    var submitted = submittedViewInputs(el("rt-handoff-target").closest(".card"));
    api("/api/runs/" + encodeURIComponent(sid) + "/handoff?to=" + encodeURIComponent(target))
      .then(function (preview) {
        submitted();
        rtResult("rt-handoff-result",
          '<div class="meta">source <strong>' + esc(preview.source_runtime) + "</strong> → target <strong>" +
          esc(preview.target_runtime) + "</strong></div>" +
          '<div class="meta">handoff state: ' + esc(preview.handoff_state) + "</div>" +
          '<div class="meta">requires confirm: ' + esc(String(preview.requires_confirm)) + "</div>");
      })
      .catch(function (err) { if (isSuperseded(err)) return; rtResult("rt-handoff-result", rtError(err)); });
  });
  el("rt-handoff-prepare").addEventListener("click", function () {
    var sid = el("rt-handoff-session").value.trim();
    var target = el("rt-handoff-target").value.trim();
    if (!sid || !target) {
      rtResult("rt-handoff-result", '<div class="notice err"><div class="notice-body">' +
        "Session and target are both required.</div></div>");
      return;
    }
    var submitted = submittedViewInputs(el("rt-handoff-target").closest(".card"));
    // One write per click: the guard disables the button until the POST settles.
    guardAction(this, function () {
      return api("/api/runs/" + encodeURIComponent(sid) + "/handoff",
                 { method: "POST", body: { target: target } })
        .then(function (prepared) {
          submitted();
          rtResult("rt-handoff-result",
            '<div class="meta">handoff state: <strong>' + esc(prepared.handoff_state) + "</strong></div>" +
            '<div class="meta">' + esc(prepared.handoff_file || "") + "</div>");
        });
    }, { errorTarget: "rt-handoff-result" });
  });
  el("rt-diff-load").addEventListener("click", function () {
    var sid = el("rt-diff-session").value.trim();
    if (!sid) {
      rtResult("rt-diff-result", '<div class="notice err"><div class="notice-body">' +
        "Session is required.</div></div>");
      return;
    }
    var submitted = submittedViewInputs(el("rt-diff-session").closest(".card"));
    api("/api/runs/" + encodeURIComponent(sid) + "/diff")
      .then(function (timeline) {
        submitted();
        if (!timeline.baseline_recorded) {
          rtResult("rt-diff-result", '<div class="meta">No baseline recorded for this session.</div>');
          return;
        }
        var rows = (timeline.files || []).map(function (f) {
          return "<tr><td>" + esc(f.path) + "</td><td>" + esc(f.kind) + "</td>" +
            "<td>" + (f.preexisting ? "pre-existing" : "session") + "</td></tr>";
        }).join("");
        rtResult("rt-diff-result",
          '<div class="meta">baseline <code>' + esc((timeline.baseline_commit || "").slice(0, 12)) +
          "</code></div>" +
          '<div class="table-wrap"><table class="table-stack"><thead><tr><th>Path</th><th>Kind</th><th>Whose</th>' +
          "</tr></thead><tbody>" + rows + "</tbody></table></div>");
      })
      .catch(function (err) { if (isSuperseded(err)) return; rtResult("rt-diff-result", rtError(err)); });
  });
  function recover(method, button) {
    var sid = el("rt-recover-session").value.trim();
    if (!sid) {
      rtResult("rt-recover-result", '<div class="notice err"><div class="notice-body">' +
        "Session is required.</div></div>");
      return;
    }
    var submitted = submittedViewInputs(el("rt-recover-session").closest(".card"));
    // Recover writes: it asks first, and a double-click sends one POST.
    guardAction(button, function () {
      return api("/api/runs/" + encodeURIComponent(sid) + "/recover", { method: method })
        .then(function (report) {
          if (report.error) {
            rtResult("rt-recover-result", rtError({ message: report.error }));
            return;
          }
          submitted();
          var notes = (report.notes || []).map(function (n) {
            return "<div>" + esc(n) + "</div>";
          }).join("");
          rtResult("rt-recover-result",
            '<div class="meta">state: <strong>' + esc(report.state) + "</strong></div>" +
            '<div class="meta">resume: ' + esc(report.resume_session_id) + "</div>" + notes);
        });
    }, {
      confirm: method === "POST" ? "Recover session " + sid + "? This writes its recovery state." : null,
      errorTarget: "rt-recover-result"
    });
  }
  el("rt-recover-classify").addEventListener("click", function () { recover("GET", this); });
  el("rt-recover-run").addEventListener("click", function () { recover("POST", this); });
}

/* --- runtime login ---------------------------------------------------------------------
 * "Log in" runs the harness's own documented login command (the manifest's, e.g. `claude
 * auth login`) under a terminal the dashboard server owns. This panel streams its redacted
 * output, shows a sign-in URL as a link and a device code with a Copy button, and takes a
 * line of input only when the command is asking for one. Polling the login is its
 * heartbeat: the server kills it when the page stops asking. Leaving the page or closing
 * the tab cancels it at once; the server also stops it after 10 minutes. A harness that
 * documents no login command shows its guidance instead of a button. */

var RT_LOGIN = { session: null, poller: null, painted: "" };

function rtLoginBusy() {
  return !!(RT_LOGIN.session && !RT_LOGIN.session.done);
}

function rtLoginCell(rt) {
  // The missing executable is the login command's own ("not found on PATH"): there is nothing
  // to log in with yet. With only the adapter missing the vendor's CLI may well be there.
  var reason = String(rt.unavailable_reason || "");
  var noCli = !rt.available && reason.indexOf("not found on PATH") === 0;
  var install = noCli || (!rt.available && reason.indexOf("adapter not found") === 0)
    ? '<button type="button" class="btn btn-small" data-rt-install="' + esc(rt.runtime_id) + '">How to install</button>' : "";
  if (noCli && rt.login_command) return '<span class="rt-login-actions">' + install + "</span>";
  if (rt.login_command) {
    var off = !canWrite() || rtLoginBusy();
    var title = canWrite() ? "" : ' title="Dashboard is read-only"';
    var html = '<span class="rt-login-actions">' + install + '<button type="button" class="btn btn-small" data-rt-login="' +
      esc(rt.runtime_id) + '" data-action="login"' + (off ? " disabled" : "") + title + ">Log in</button>";
    if (rt.logout_command) {
      html += '<button type="button" class="btn btn-small" data-rt-login="' + esc(rt.runtime_id) +
        '" data-action="logout"' + (off ? " disabled" : "") + title + ">Log out</button>";
    }
    return html + "</span>";
  }
  var instructions = rt.login && rt.login.instructions;
  return (install ? '<span class="rt-login-actions">' + install + "</span>" : "") +
    (instructions ? '<span class="stat-sub rt-login-guidance">' + codeText(instructions) + "</span>" : "");
}

/* `text` (already redacted by the server) with each http(s) URL as a link. */
function rtLinkify(text) {
  var out = "", last = 0, pattern = /https?:\/\/[^\s<>"'`]+/g, match;
  while ((match = pattern.exec(text)) !== null) {
    var url = match[0].replace(/[.,;:!?)\]}'"]+$/, "");
    out += esc(text.slice(last, match.index)) +
      '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(url) + "</a>";
    last = match.index + url.length;
    pattern.lastIndex = last;
  }
  return out + esc(text.slice(last));
}

function rtLoginStateHtml(s) {
  var labels = { running: "running", checking: "checking login", succeeded: "done", failed: "failed",
                 cancelled: "cancelled", timed_out: "timed out" };
  var cls = s.state === "succeeded" ? "success" : (s.state === "running" || s.state === "checking"
    ? "running" : (s.state === "failed" || s.state === "timed_out" ? "failed" : "unknown"));
  return '<span class="pill ' + cls + '" data-login-state="' + esc(s.state) + '">' + esc(labels[s.state] || s.state) + "</span>";
}

function rtLoginPanelHtml() {
  var s = RT_LOGIN.session;
  if (!s) return "";
  var verb = s.action === "logout" ? "Log out of " : "Log in to ";
  var html = '<div class="card" id="rt-login-card" data-login-id="' + esc(s.login_id) + '">' +
    "<h2>" + esc(verb + s.runtime_id) + " " + '<span id="rt-login-state">' + rtLoginStateHtml(s) + "</span></h2>" +
    '<div class="meta">runs <code>' + esc(s.command) + "</code> on this machine, the harness's own " +
    "command; Garuda never reads what it stores.</div>" +
    '<div id="rt-login-links"></div><div id="rt-login-codes"></div>' +
    '<pre class="rt-login-output" id="rt-login-output"></pre>' +
    '<div id="rt-login-result"></div>';
  if (!s.done) {
    html += '<div class="rt-login-input"><input id="rt-login-input" autocomplete="off" spellcheck="false" ' +
      'aria-label="Answer the login command" placeholder="Only when the command asks: paste a code, then Send" disabled>' +
      '<button type="button" class="btn" id="rt-login-send" disabled>Send</button>' +
      '<button type="button" class="btn btn-danger" id="rt-login-cancel">Cancel</button></div>';
  } else {
    html += '<div class="row"><button type="button" class="btn" id="rt-login-dismiss">Dismiss</button></div>';
  }
  return html + "</div>";
}

/* Update the panel's parts in place: repainting it would clear what the user is typing. */
function rtLoginPaint() {
  var s = RT_LOGIN.session, panel = el("rt-login-panel");
  if (!panel) return;
  var key = s ? s.login_id + ":" + s.done : "";
  if (RT_LOGIN.painted !== key || !!el("rt-login-card") !== !!s) {
    panel.innerHTML = rtLoginPanelHtml();
    RT_LOGIN.painted = key;
    rtLoginWirePanel();
  }
  if (!s) return;
  el("rt-login-state").innerHTML = rtLoginStateHtml(s);
  el("rt-login-links").innerHTML = (s.links || []).map(function (url) {
    return '<a class="rt-login-link" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' +
      "Open sign-in page: " + esc(url) + "</a>";
  }).join("");
  el("rt-login-codes").innerHTML = (s.codes || []).map(function (code) {
    return '<div class="rt-login-code"><span class="meta">code</span> <code class="rt-code-value">' + esc(code) +
      '</code><button type="button" class="btn btn-small" data-copy-code="' + esc(code) + '">Copy</button></div>';
  }).join("");
  var output = el("rt-login-output");
  if (output.getAttribute("data-version") !== String(s.version)) {
    output.innerHTML = rtLinkify(s.output || "");
    output.setAttribute("data-version", String(s.version));
    output.scrollTop = output.scrollHeight;
  }
  var input = el("rt-login-input");
  if (input) {
    input.disabled = !s.awaiting_input;
    el("rt-login-send").disabled = !s.awaiting_input;
  }
  var result = el("rt-login-result");
  if (s.done) {
    var check = s.login_check ? loginPill(s.login_check) : "";
    result.innerHTML = s.state === "succeeded"
      ? '<div class="notice"><div class="notice-body">' + check + " " + esc(s.command) + " finished.</div></div>"
      : '<div class="notice err"><div class="notice-title">' + esc(s.action === "logout" ? "Log out" : "Log in") +
        " did not complete</div><div class=\"notice-body\">" + esc(s.error || s.state) + " " + check + "</div></div>";
  }
  var codes = panel.querySelectorAll("[data-copy-code]");
  for (var i = 0; i < codes.length; i++) codes[i].addEventListener("click", rtLoginCopy);
}

function rtLoginCopy(ev) {
  var button = ev.currentTarget, code = button.getAttribute("data-copy-code");
  var done = function () { button.textContent = "Copied"; };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(code).then(done, function () { button.textContent = "Copy failed"; });
  }
}

function rtLoginWirePanel() {
  var cancel = el("rt-login-cancel");
  if (cancel) cancel.addEventListener("click", function () {
    var s = RT_LOGIN.session;
    if (!s) return;
    guardAction(cancel, function () {
      return api(rtLoginPath(s.runtime_id) + "/cancel", { method: "POST", body: { login_id: s.login_id } })
        .then(rtLoginUpdate, function (err) { toast(err.message); });
    }, { busy: "cancelling…" });
  });
  var send = el("rt-login-send"), input = el("rt-login-input");
  function submit() {
    var s = RT_LOGIN.session;
    if (!s || !input.value || send.disabled) return;
    var text = input.value;
    input.value = "";
    guardAction(send, function () {
      return api(rtLoginPath(s.runtime_id) + "/input", { method: "POST", body: { login_id: s.login_id, text: text } })
        .then(rtLoginUpdate, function (err) { toast(err.message); });
    }, { busy: "sending…" });
  }
  if (send) send.addEventListener("click", submit);
  if (input) input.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); submit(); } });
  var dismiss = el("rt-login-dismiss");
  if (dismiss) dismiss.addEventListener("click", function () {
    RT_LOGIN.session = null;
    rtLoginPaint();
  });
}

function rtLoginPath(runtimeId) {
  return "/api/runtimes/" + encodeURIComponent(runtimeId) + "/login";
}

function rtLoginUpdate(s) {
  if (!s || (RT_LOGIN.session && RT_LOGIN.session.login_id !== s.login_id)) return;
  var finished = s.done && !(RT_LOGIN.session && RT_LOGIN.session.done);
  RT_LOGIN.session = s;
  rtLoginPaint();
  if (finished) rtLoginFinished();
}

/* The command exited and the server re-ran the login check: re-read the rows. */
function rtLoginFinished() {
  if (RT_LOGIN.poller) { RT_LOGIN.poller.stop(); RT_LOGIN.poller = null; }
  // Started from Home: its own rows are read again, the Runtimes page is not on screen.
  if (!/^#\/runtimes(?:$|\?)/.test(location.hash || "")) { homeLoginFinished(); return; }
  api("/api/runtimes").then(function (rows) {
    STATE.runtimes = rows;
    var detail = STATE.rtDetail || null;
    renderRuntimes(rows, detail, detail ? detail.runtime_id : null);
  }, function (err) { if (!isSuperseded(err)) toast(err.message); });
}

function rtLoginPoll() {
  var s = RT_LOGIN.session;
  if (!s || s.done) return null;
  return api(rtLoginPath(s.runtime_id) + "?login_id=" + encodeURIComponent(s.login_id))
    .then(rtLoginUpdate, function (err) {
      if (isSuperseded(err)) return;
      if (err.status === 404) {
        RT_LOGIN.session = Object.assign({}, s, { done: true, state: "cancelled", error: err.message });
        rtLoginPaint();
        rtLoginFinished();
      }
    });
}

function rtLoginStart(button) {
  var runtimeId = button.getAttribute("data-rt-login"), action = button.getAttribute("data-action");
  var row = (STATE.runtimes || []).filter(function (rt) { return rt.runtime_id === runtimeId; })[0] || {};
  var confirmText = action === "logout"
    ? "Log out of " + runtimeId + "? This runs `" + row.logout_command + "`, which signs this machine out." : null;
  return guardAction(button, function () {
    return api(rtLoginPath(runtimeId), { method: "POST", body: { action: action } }).then(function (s) {
      RT_LOGIN.session = s;
      RT_LOGIN.painted = "";
      // Re-render the rows: every Log in / Log out button waits while this one runs.
      if (/^#\/runtimes(?:$|\?)/.test(location.hash || "")) {
        var detail = STATE.rtDetail || null;
        renderRuntimes(STATE.runtimes || [], detail, detail ? detail.runtime_id : null);
        rtReveal("rt-login-panel");
      }
      if (RT_LOGIN.poller) RT_LOGIN.poller.stop();
      // Keep polling in a hidden tab: the user is signing in on another one.
      RT_LOGIN.poller = new Poller(rtLoginPoll, 700, { keepAliveHidden: function () { return rtLoginBusy(); },
                                                        hiddenInterval: 5000 }).start();
    }, function (err) {
      if (isSuperseded(err)) return;
      toast(err.message);
    });
  }, { confirm: confirmText, busy: "starting…" });
}

function wireRtLogin() {
  var buttons = document.querySelectorAll("#rt-table [data-rt-login]");
  for (var i = 0; i < buttons.length; i++) {
    buttons[i].addEventListener("click", function (ev) { rtLoginStart(ev.currentTarget); });
  }
  RT_LOGIN.painted = "";
  rtLoginPaint();
}

/* Cancel a running login without waiting for an answer: the page is going away. */
function rtLoginAbandon() {
  var s = RT_LOGIN.session;
  if (RT_LOGIN.poller) { RT_LOGIN.poller.stop(); RT_LOGIN.poller = null; }
  if (!s || s.done) return;
  RT_LOGIN.session = null;
  try {
    fetch(rtLoginPath(s.runtime_id) + "/cancel", {
      method: "POST", keepalive: true,
      headers: { "X-Garuda-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({ login_id: s.login_id })
    }).catch(function () { /* the server's heartbeat timeout stops it anyway */ });
  } catch (e) { /* as above */ }
}

if (typeof window !== "undefined" && window.addEventListener) {
  window.addEventListener("hashchange", function () {
    if (!/^#\/runtimes(?:$|\?)/.test(location.hash || "")) rtLoginAbandon();
  });
  window.addEventListener("pagehide", rtLoginAbandon);
}

/* --- providers and limits (F.2) -------------------------------------------------------------
 * One card per harness and per API provider. Every limit value shows its source and when it
 * was observed; one without a proved source says "unknown". Observed use is "through Garuda
 * only". Refresh re-runs the documented status reads and never sends a prompt. */

function pct(value) {
  return value === null || value === undefined ? "unknown" : Math.round(value * 100) + "%";
}

function resetText(epoch) {
  return epoch ? new Date(epoch * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC" : "no reset time";
}

function useRowHtml(use) {
  return Object.keys(use.windows).map(function (name) {
    var w = use.windows[name];
    return "<tr><td>" + esc(name) + '</td><td class="num">' + esc(w.sessions) + '</td><td class="num">' + esc(w.native_calls) +
      '</td><td class="num">' + esc(w.acp_turns === 0 && w.acp_reports ? "not metered" : w.acp_turns) +
      '</td><td class="num">' + esc(w.total_tokens === null || w.total_tokens === undefined
        ? (w.tokens_unknown_records ? "unknown" : "—")
        : fmt.tokens(w.total_tokens) + (w.tokens_unknown_records ? " + " + w.tokens_unknown_records + " unrecorded" : "")) +
      '</td><td class="num">' + (w.cost_usd === null ? "unknown" : esc(fmt.cost(w.cost_usd))) +
      (w.cost_unknown_records && w.cost_usd !== null ? " known + " + esc(w.cost_unknown_records) + " unpriced" : "") + "</td></tr>";
  }).join("");
}

function limitsHtml(l) {
  if (l.status === "unknown") {
    return '<div class="limits" data-status="unknown"><span class="pill unknown">limits unknown</span> <span class="stat-sub">' +
           esc(l.reason || "") + "</span>" + notesHtml(l) + eventsHtml(l) + "</div>";
  }
  var windows = l.windows.map(function (w) {
    return "<li>" + esc(w.name) + (w.window_minutes ? " (" + esc(w.window_minutes) + " min)" : "") + ": " +
           esc(pct(w.used_fraction)) + " used · resets " + esc(resetText(w.resets_at)) + "</li>";
  }).join("");
  return '<div class="limits" data-status="' + esc(l.status) + '">' +
    '<span class="pill ' + (l.status === "known" ? "success" : "unknown") + '">' + esc(l.status) + "</span> " +
    '<span class="stat-sub">source ' + esc(l.source) + " · observed " + esc(ageText(l.age_seconds)) +
    (l.status === "stale" ? " (older than a minute: not used for fallback)" : "") + "</span>" +
    "<ul>" + windows + "</ul>" + notesHtml(l) + eventsHtml(l) + "</div>";
}

function notesHtml(l) {
  return (l.notes || []).map(function (n) { return '<div class="stat-sub limit-note">' + esc(n) + "</div>"; }).join("");
}

function eventsHtml(l) {
  return (l.events || []).map(function (e) {
    var text = e.state === "historical" ? "limit reached — no reset time was reported (history only)"
             : e.state === "active" ? "limit reached — resets " + resetText(e.reset_at)
             : "limit reached — reset " + resetText(e.reset_at) + " has passed";
    return '<div class="limit-event" data-state="' + esc(e.state) + '"><span class="pill ' +
           (e.state === "active" ? "failed" : "unknown") + '">' + esc(e.state) + "</span> " + esc(text) + "</div>";
  }).join("");
}

function providerCardHtml(card) {
  var head = '<h2>' + esc(card.id) + ' <span class="stat-sub">' +
    (card.kind === "harness" ? esc(card.runtime_kind) + " harness · " + esc(card.version || "version unknown")
                             : "API provider · " + esc(card.models.join(", "))) + "</span></h2>";
  var body = "";
  if (card.kind === "harness") {
    body += "<p>" + loginPill(card.login) + " " +
            (card.available ? '<span class="pill success">available</span>' : '<span class="pill unknown">unavailable</span>') + "</p>";
    body += limitsHtml(card.limits);
  } else {
    body += '<p class="stat-sub">' + esc(card.rate_limits.status) + " — " + esc(card.rate_limits.reason) + "</p>";
  }
  body += '<p class="stat-sub">Observed use (' + esc(card.observed_use.label) + ")</p>" +
    '<div class="table-wrap"><table class="table table-stack"><thead><tr><th>Window</th><th class="num">Sessions</th><th class="num">Native calls</th><th class="num">ACP turns</th><th class="num">Tokens</th><th class="num">Cost</th></tr></thead><tbody>' +
    useRowHtml(card.observed_use) + "</tbody></table></div>";
  return '<div class="card provider-card" data-provider="' + esc(card.id) + '" data-kind="' + esc(card.kind) + '">' + head + body + "</div>";
}

/* Garuda's own model loop: which configured models have a usable credential, read without
 * contacting anything (a key variable is set, or the alias names an `api_base`). The Chat
 * page offers the same rows, and a chat start refuses on the same rule. */
function nativeModelsHtml(native) {
  if (!native) return "";
  var rows = [];
  if (native.default) rows.push({ name: "default (" + native.default.source + ")", row: native.default });
  (native.aliases || []).forEach(function (row) { rows.push({ name: row.id, row: row }); });
  var body = rows.map(function (item) {
    var cred = item.row.credential || {};
    var pill = cred.ready === false ? "failed" : cred.state === "ready" ? "success" : "unknown";
    return '<tr data-native-model="' + esc(item.name) + '"><td>' + esc(item.name) + '</td><td class="mono">' +
      esc(item.row.model) + "</td><td>" + esc(item.row.endpoint || "provider API") + '</td><td><span class="pill ' +
      pill + '">' + esc(cred.state || "unknown") + '</span> <span class="stat-sub">' + esc(cred.detail || "") +
      "</span></td></tr>";
  }).join("");
  return '<div class="card" id="native-models"><h2>Native model loop <span class="stat-sub">' +
    "chat and native roles · credentials read from the environment, never sent</span></h2>" +
    (native.error ? '<div class="notice err"><div class="notice-body">' + esc(native.error) + "</div></div>" : "") +
    (body ? '<div class="table-wrap"><table class="table table-stack"><thead><tr><th>Model</th><th>Name</th>' +
            "<th>Endpoint</th><th>Credential</th></tr></thead><tbody>" + body + "</tbody></table></div>"
          : '<div class="empty">No models configured.</div>') + "</div>";
}

function providersView() {
  render('<div class="loading">Loading providers…</div>');
  return api("/api/providers").then(function (payload) {
    var cards = payload.harnesses.concat(payload.providers);
    render(
      '<div class="page-head"><h1>Providers and limits</h1>' +
      '<button type="button" class="btn" id="providers-refresh"' + (canWrite() ? "" : " disabled") + ">Refresh</button>" +
      '<span class="meta" id="providers-note">' + (canWrite() ? "" : "read-only dashboard: refresh is off") + "</span></div>" +
      '<div id="providers-error"></div>' +
      '<p class="stat-sub">Limits come only from sources Garuda has proved for the exact harness version; everything else reads unknown. ' +
      "Refresh re-runs the documented status reads and never sends a prompt.</p>" +
      nativeModelsHtml(payload.native_models) +
      '<div class="grid cols-2" id="provider-cards">' + (cards.length ? cards.map(providerCardHtml).join("") : '<div class="empty">No harnesses or providers yet.</div>') + "</div>"
    );
    el("providers-refresh").addEventListener("click", function () {
      var stillHere = viewGuard();
      guardAction(this, function () {
        // A write settles even after the user moved on; re-render only if they did not.
        return api("/api/providers/refresh", { method: "POST", body: {} })
          .then(function () { if (stillHere()) return providersView(); });
      }, { errorTarget: "providers-error" });  // "working…", as every button that changes something
    });
  }).catch(function (err) {
    if (isSuperseded(err)) return;
    if (err.status === 401) { render(tokenRequiredPanel()); return; }
    render('<div class="notice err"><div class="notice-title">Could not load providers</div>' +
           '<div class="notice-body">' + esc(err.message) + "</div></div>");
  });
}
