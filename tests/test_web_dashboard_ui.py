"""The dashboard's own wording and state logic, run in Node against the shipped scripts.

Each case is a bug a browser walk found on a populated dashboard: a failed chat turn that
showed nothing, a cause that contradicted the error printed above it, a read-only page
polling a refusal forever, "Run again" on a running flow, and the like. The scripts have no
modules, so each case loads them into one ``vm`` context with a small DOM stub and calls the
functions the pages call; the layout cases (the Sessions table at 1280 px, the Setup pill at
390 px) are in ``tests/browser/check_design.py``.
"""

import json
import re
import shutil
import subprocess

import pytest

from garuda.interfaces.web.http import STATIC_DIR

PRELUDE = r"""
const fs = require("fs"), vm = require("vm");
const nodes = {};
function stub(id) {
  const node = {id, innerHTML: "", textContent: "", value: "", hidden: false, disabled: false,
    listeners: {}, addEventListener(ev, fn) { this.listeners[ev] = fn; },
    querySelectorAll() { return []; }, querySelector() { return null; }, reset() {},
    setAttribute() {}, getAttribute() { return null; }, scrollIntoView() {},
    classList: {toggle() {}, remove() {}, contains() { return false; }}};
  node.parentElement = node;
  return node;
}
const document = {getElementById: id => nodes[id] || (nodes[id] = stub(id)),
                  querySelectorAll: () => [], addEventListener() {}};
const replaced = [];
const routes = {};
const requests = [];
const response = (status, payload) => ({ok: status < 400, status, statusText: "x",
  text: () => Promise.resolve(JSON.stringify(payload))});
const context = vm.createContext({
  sessionStorage: {getItem: () => null, setItem() {}}, localStorage: {getItem: () => null, setItem() {}},
  location: {hash: "", replace: h => replaced.push(h)}, document, setTimeout, clearTimeout,
  setInterval, clearInterval, console, URLSearchParams,
  fetch: path => { requests.push(path); const hit = Object.keys(routes).find(p => path.startsWith(p));
    if (!hit) return Promise.reject(new Error("unexpected request " + path));
    const [status, payload] = routes[hit]; return Promise.resolve(response(status, payload)); }});
for (const name of ["core.js", "views_sessions.js", "views_activity.js", "views_usage.js", "views_chat.js",
                    "views_runtimes.js", "views_scenarios.js", "views_flows.js", "views_home.js",
                    "views_orchestrate.js", "views_trajectory.js", "views_run.js"]) {
  vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), context);
}
// router.js boots the app when loaded; only its route-parameter reader is needed here.
const router = fs.readFileSync(process.argv[1] + "/router.js", "utf8");
vm.runInContext(router.match(/^function routeParams\(hash\) \{[\s\S]*?\n\}\n/m)[0] +
                "function reconnectInPlace() {}", context);
const out = {};
const tick = () => new Promise(resolve => setImmediate(resolve));
"""


def run_node(body: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the shipped dashboard scripts")
    script = (
        PRELUDE + "(async () => {\n" + body + "\nconsole.log(JSON.stringify(out));\n})()"
        ".catch(err => { console.error(err); process.exitCode = 1; });"
    )
    result = subprocess.run([node, "-e", script, str(STATIC_DIR)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


LITELLM = (
    "AuthenticationError: litellm.AuthenticationError: AuthenticationError: OpenrouterException - "
    '{"error":{"message":"Failed to authenticate request with Clerk","code":401}}'
)


def test_a_failed_model_call_is_shown_in_the_chat_and_ends_the_turn():
    out = run_node(
        r"""
const chat = context.newChatState("c1");
const event = (type, payload) => ({type, payload, timestamp: type});
context.ingestChatEvent(chat, event("user_message", {content: "Say hi"}));
context.ingestChatEvent(chat, event("model_call_failed", {turn: 1, outcome: "failed", stream_error: %s}));
// An auxiliary call failing (a summary) is not the turn failing.
context.ingestChatEvent(chat, event("model_call_failed", {outcome: "failed", accounting: "auxiliary",
  stream_error: "Timeout"}));
out.rows = chat.rows.map(r => [r.kind, r.text, r.error]);
out.html = chat.rows.map(context.chatRowHtml).join("");
out.failed = chat.turnFailed;
context.STATE.chat = chat;
chat.info = {session_id: "s", busy: false, turns: 1, permission_mode: "smart", workspace: "/w"};
context.renderChatInfo();
out.state = nodes["chat-state"].textContent;
// The next message starts a fresh turn.
context.ingestChatEvent(chat, event("user_message", {content: "again"}));
out.after = chat.turnFailed;
// A failure the log names only at its end is shown once; one already shown is not repeated.
const other = context.newChatState("c2");
context.ingestChatEvent(other, event("session_end", {success: false, reason: "spend_limit", error: "cap reached"}));
context.ingestChatEvent(chat, event("model_call_failed", {outcome: "failed", stream_error: "RateLimitError: slow down"}));
context.ingestChatEvent(chat, event("session_end", {success: false, reason: "model_error", error: "RateLimitError: slow down"}));
out.other = other.rows.map(r => [r.kind, r.text]);
out.tail = chat.rows.slice(-2).map(r => [r.kind, r.text]);
"""
        % json.dumps(LITELLM)
    )
    assert out["rows"][0][0] == "you"
    kind, text, error = out["rows"][1]
    assert (kind, error) == ("error", True) and len(out["rows"]) == 2
    assert text.startswith(
        "The model call failed: AuthenticationError: OpenrouterException - "
        "Failed to authenticate request with Clerk"
    )
    assert "litellm" not in text
    assert 'class="chat-row chat-error"' in out["html"] and 'class="out-err"' in out["html"]
    assert out["failed"] and "the last turn failed" in out["state"] and "working" not in out["state"]
    assert out["after"] is None
    assert out["other"] == [["error", "Stopped: spend_limit — cap reached"]]
    assert out["tail"][0][0] == "error" and out["tail"][1] == ["system", "turn ended · model_error"]


def test_a_failed_runs_recorded_error_is_its_cause_not_no_cause_recorded():
    out = run_node(
        r"""
const row = {session_id: "s", kind: "session", state: {process: "exited", work: "done", outcome: "failed"},
  final_message: "Model call failed: " + %s, failure_evidence: {original_cause: {status: "unavailable"},
  failure_observation: {status: "present", value: {success: false}}}, event_log: {native: true}};
out.cause = context.failureSentence(row).cause;
out.html = context.sessionResultHtml(row);
row.final_message = "I could not finish: the tests still fail.";
out.plain = context.failureSentence(row).cause;
delete row.final_message;
out.none = context.failureSentence(row).cause;
row.failure_evidence.failure_observation.value = {success: false, reason: "model_error", error: "APIError: boom"};
out.ended = context.failureSentence(row).cause;
"""
        % json.dumps(LITELLM)
    )
    assert out["cause"] == (
        "It failed: Model call failed: AuthenticationError: OpenrouterException - "
        "Failed to authenticate request with Clerk"
    )
    assert "no reason was recorded" not in out["html"] and "Failed to authenticate request" in out["html"]
    assert out["plain"] == "It failed; no cause was recorded beyond its final message."
    assert out["none"] == "It failed; no cause was recorded."
    assert out["ended"] == "It failed: APIError: boom"


def test_a_read_only_dashboard_stops_polling_an_operation_on_its_refusal_code():
    out = run_node(r"""
context.STATE.health = {mode: "read-only"};
routes["/api/scenario-operations/"] = [503, {error: {code: "read_only", message: "any wording at all"}}];
routes["/api/approvals"] = [503, {error: {code: "read_only", message: "any wording at all"}}];
const page = {row: {session_id: "s"}};
const panel = {id: "67b5d688-3a65-48f5-94d5-9fb21f1c9198", approvals: [], done: false,
               poller: {stopped: false, stop() { this.stopped = true; }}};
page.operation = panel;
context.STATE.sessionPage = page;
await context.pollSessionOperation(page, panel);
out.done = panel.done; out.stopped = panel.poller.stopped;
out.html = nodes["session-operation-host"].innerHTML;
// Any other 5xx is still transient: it keeps polling.
routes["/api/scenario-operations/"] = [503, {error: {code: "unavailable", message: "busy"}}];
const again = {id: panel.id, approvals: [], done: false, poller: {stopped: false, stop() { this.stopped = true; }}};
page.operation = again;
await context.pollSessionOperation(page, again);
out.transient = again.done || again.poller.stopped;
""")
    assert out["done"] and out["stopped"] and out["transient"] is False
    assert "read-only" in out["html"] and "does not show live operations" in out["html"]
    assert "any wording at all" not in out["html"]


def test_a_read_only_dashboard_asks_nothing_about_an_operation_link():
    """`#/sessions/<id>?operation=<uuid>` on a read-only dashboard: /api/health already
    said it is read-only, so neither the panel nor the app-level watcher sends a request
    that is bound to be refused (each was a 503 in the browser console)."""
    out = run_node(r"""
context.STATE.health = {mode: "read-only"};
routes["/api/scenario-operations/"] = [503, {error: {code: "read_only", message: "refused"}}];
routes["/api/approvals"] = [503, {error: {code: "read_only", message: "refused"}}];
const page = {row: {session_id: "s"}};
context.STATE.sessionPage = page;
context.startSessionOperation(page, "67b5d688-3a65-48f5-94d5-9fb21f1c9198");
for (let i = 0; i < 5; i++) await tick();
out.requests = requests.slice();
out.html = nodes["session-operation-host"].innerHTML;
out.watcher = !!vm.runInContext("OPERATION_WATCH.poller", context);
if (page.operation && page.operation.poller) page.operation.poller.stop();
const watcher = vm.runInContext("OPERATION_WATCH.poller", context);
if (watcher) watcher.stop();
""")
    assert out["requests"] == [] and out["watcher"] is False
    assert "read-only" in out["html"] and "does not show live operations" in out["html"]


def test_a_running_owned_flow_shows_its_operation_without_the_link_parameter():
    out = run_node(r"""
const row = {state: {work: "working"}, dashboard_operation: {start_operation_id: "a", resume_operation_id: null}};
context.STATE.health = {mode: "read-write"};
out.start = context.ownedOperationToWatch(row);
row.dashboard_operation.resume_operation_id = "b";
out.resume = context.ownedOperationToWatch(row);
out.finished = context.ownedOperationToWatch({state: {work: "done"}, dashboard_operation: row.dashboard_operation});
out.other = context.ownedOperationToWatch({state: {work: "working"}, dashboard_operation: null});
context.STATE.health = {mode: "read-only"};
out.readOnly = context.ownedOperationToWatch(row);
// The list says "waiting" while an approval waits, as the Overview does.
const listed = {session_id: "s", label: "working", state: {work: "working"}, approvals_live: 1, approvals_pending: 1,
                usage: "unknown", cost: "unknown"};
out.waiting = context.listStateLabel(listed);
out.working = context.listStateLabel(Object.assign({}, listed, {approvals_live: 0}));
""")
    assert (out["start"], out["resume"]) == ("a", "b")
    assert out["finished"] is None and out["other"] is None and out["readOnly"] is None
    assert out["waiting"] == "waiting" and out["working"] == "working"


def test_a_short_session_id_opens_its_session():
    """A prefix is looked up in the list first: no read of `/api/sessions/<prefix>` that is
    bound to 404 (a console error before the redirect); it is read only when the list names
    no other session, and its 404 then says no session starts with it."""
    out = run_node(r"""
const full = "2fe104a9-fb4b-4669-a91f-d1f770f3a24b";
routes["/api/sessions/2fe104a9"] = [404, {error: {code: "not_found", message: "No session '2fe104a9'."}}];
routes["/api/sessions?"] = [200, {sessions: [{session_id: full, name: "one"},
                                              {session_id: "aa" + full.slice(2), name: "mentions it"}]}];
context.location.hash = "#/sessions/2fe104a9?operation=x";
await context.sessionDetailView("2fe104a9");
for (let i = 0; i < 5; i++) await tick();
out.replaced = replaced;
out.prefixReads = requests.filter(p => p.startsWith("/api/sessions/"));
routes["/api/sessions?"] = [200, {sessions: [{session_id: full, name: "one"}, {session_id: "2fe104a9-0000", name: "two"}]}];
await context.sessionDetailView("2fe104a9");
for (let i = 0; i < 5; i++) await tick();
out.several = nodes.view.innerHTML;
routes["/api/sessions?"] = [200, {sessions: []}];
requests.length = 0;
await context.sessionDetailView("2fe104a9");
for (let i = 0; i < 5; i++) await tick();
out.none = nodes.view.innerHTML;
out.noneReads = requests.filter(p => p.startsWith("/api/sessions/"));
""")
    assert out["replaced"] == ["#/sessions/2fe104a9-fb4b-4669-a91f-d1f770f3a24b?operation=x"]
    assert out["prefixReads"] == []
    assert "Several sessions start with 2fe104a9" in out["several"]
    assert out["noneReads"] == ["/api/sessions/2fe104a9"]
    assert "No session starts with 2fe104a9" in out["none"]
    assert "No session &#39;2fe104a9&#39;." in out["none"]


def test_wording_runtime_once_allow_everywhere_run_again_only_when_finished():
    out = run_node(r"""
out.acp = context.runtimeModelText("claude", "acp:claude/haiku");
out.plain = context.runtimeModelText("claude", "claude/haiku");
out.native = context.runtimeModelText(null, "openrouter/deepseek/x");
out.bare = context.runtimeModelText("codex", "");
context.STATE.health = {mode: "read-write"};
out.inbox = context.approvalRowHtml({session_id: "s", approval_id: "a", digest: "d", action: "rm", family: "shell", ceiling: "smart"});
out.live = context.approvalRowHtml({source: "dashboard-operation", ask_id: "k", owner: "o", digest: "d", action: "rm",
                                    session_id: "s", operation_id: "o", timeout_seconds: 300, grace_seconds: 90});
out.chat = context.approvalCardHtml(context.newChatState("c"), {ask_id: "k", tool_name: "Bash", action: "ls"});
out.op = context.starterOperationHtml({operation_id: "o", status: "running"}, [{ask_id: "k", owner: "o", digest: "d", action: "ls"}], "session");
context.STATE.config = {workspaces: [{index: 0, path: "/w"}]};
const row = {starter_id: "run-flow", flow: {name: "tiny"}, workspace: "/w", session_id: "s", state: {work: "working"}};
out.running = context.flowRunAgainHtml(row);
row.state.work = "waiting"; out.waiting = context.flowRunAgainHtml(row);
row.state.work = "done"; out.done = context.flowRunAgainHtml(row);
""")
    assert out["acp"] == out["plain"] == "claude/haiku"
    assert out["native"] == "native/openrouter/deepseek/x" and out["bare"] == "codex"
    for html in (out["inbox"], out["live"], out["chat"], out["op"]):
        assert ">Allow</button>" in html and ">Deny</button>" in html and "Approve" not in html
    assert out["running"] == "" and out["waiting"] == ""
    assert 'id="flow-run-again"' in out["done"]


def test_error_cards_render_backticked_commands_as_code():
    out = run_node(r"""
out.card = context.starterErrorHtml({code: "config.missing", message: "Create one with `garuda init`. `<img src=x>`"});
out.diag = context.starterReadinessHtml({diagnostics: [{code: "c", message: "define coder with `garuda init`",
  fix: "Review `garuda config show` and rerun `garuda init`."}]});
""")
    assert "Create one with <code>garuda init</code>." in out["card"]
    assert "<code>&lt;img src=x&gt;</code>" in out["card"] and "<img" not in out["card"]
    assert "`" not in out["card"] and "`" not in out["diag"]
    assert "rerun <code>garuda init</code>." in out["diag"]


def test_the_role_field_suggests_the_configured_roles():
    out = run_node(r"""
routes["/api/scenarios?"] = [200, {workspace: "/w", starters: [{id: "run-with-role", title: "t",
  readiness: {bindings: {}}, launch: {kind: "run"}}]}];
routes["/api/scenarios/run-with-role"] = [200, {id: "run-with-role", title: "Run a task as a chosen role",
  launch: {kind: "run", role: "coder", options: []}, fields: {role: {type: "role", label: "Role"}},
  readiness: {status: "needs-setup", diagnostics: []}, example_inputs: {}}];
routes["/api/setup"] = [200, {roles: [{role: "hk"}, {role: "hk-review"}]}];
await context.startersView("run-with-role", "workspace=0");
out.html = nodes.view.innerHTML;
""")
    roles = re.search(r'<select data-field="role">(.*?)</select>', out["html"]).group(1)
    assert '<option value="">coder (default, not configured)</option>' in roles
    assert '<option value="hk">' in roles and '<option value="hk-review">' in roles


def test_the_role_field_hint_is_the_role_an_empty_field_runs():
    """The library names the role an empty Role field runs (`defaults.role` before the
    manifest's); the starter's own entry carries only the manifest's "coder"."""
    out = run_node(r"""
const entry = {id: "run-with-role", title: "Run a task as a chosen role",
  launch: {kind: "run", role: "coder", options: []}, fields: {role: {type: "role", label: "Role"}},
  readiness: {status: "ready", diagnostics: []}, example_inputs: {}};
routes["/api/scenarios/run-with-role"] = [200, entry];
routes["/api/setup"] = [200, {roles: [{role: "hk"}, {role: "coder"}]}];
routes["/api/scenarios?"] = [200, {workspace: "/w", starters: [{id: "run-with-role", title: "t",
  readiness: {bindings: {}}, launch: {kind: "run", role: "hk"}}]}];
await context.startersView("run-with-role", "workspace=0");
out.configured = nodes.view.innerHTML;
routes["/api/scenarios?"] = [200, {workspace: "/w", starters: [{id: "run-with-role", title: "t",
  readiness: {bindings: {}}, launch: {kind: "run", role: "coder"}}]}];
await context.startersView("run-with-role", "workspace=0");
out.manifest = nodes.view.innerHTML;
""")
    field = r'<select data-field="role"><option value="">([^<]*)</option>'
    assert re.search(field, out["configured"]).group(1) == "hk (default)"
    assert re.search(field, out["manifest"]).group(1) == "coder (default)"


def test_overview_running_steps_say_waiting_while_an_approval_waits():
    """A flow step waiting on an approval is "waiting" under Running now, as Needs attention
    and the Sessions list say it, not "working"."""
    out = run_node(r"""
const step = {session_id: "c1", label: "working", state: {work: "working"}, approvals_live: 1,
              flow_step: {step: "build", attempt: 1}};
out.waiting = context.homeChildrenHtml([step]);
out.working = context.homeChildrenHtml([Object.assign({}, step, {approvals_live: 0})]);
""")
    assert 'data-state="waiting">waiting</span>' in out["waiting"]
    assert 'data-session="c1"' in out["working"] and "waiting" not in out["working"]


def test_usage_median_line_reads_as_a_sentence():
    out = run_node(r"""
const s = {median: {tokens_per_native_call: 1200, native_call_duration_ms: 177}, measures: {tokens_state: "partial"}};
out.unknown = context.medianCallText(s);
s.measures.tokens_state = "known"; out.known = context.medianCallText(s);
s.median = {tokens_per_native_call: null, native_call_duration_ms: null}; out.none = context.medianCallText(s);
""")
    assert out["unknown"] == "tokens unknown (not every call recorded tokens), 177ms"
    assert out["known"] == "1.2k tokens, 177ms"
    assert out["none"] == "— tokens, —"


def test_static_rules_for_the_setup_pill_and_busy_buttons():
    css = (STATIC_DIR / "app.css").read_text()
    sessions = (STATIC_DIR / "views_sessions.js").read_text()
    # A pill listing missing roles wraps on a phone instead of widening the page.
    assert re.search(r"\.pill\.pill-wrap \{[^}]*white-space: normal", css)
    assert '<span class="pill failed pill-wrap">missing: ' in sessions
    # Buttons that change something say "working…" (the guide's word), Providers Refresh too.
    assert 'refreshing…", errorTarget' not in (STATIC_DIR / "views_runtimes.js").read_text()
    for script in STATIC_DIR.glob("*.js"):
        assert ">Approve<" not in script.read_text(), script.name


def test_a_provider_error_is_shortened_with_credentials_removed():
    out = run_node(r"""
out.lines = [
  "AuthenticationError: invalid key sk-live-abcdef0123456789 sent as Bearer abc.def.ghi",
  "APIConnectionError: https://user:hunter2@proxy.local/v1 refused; api_key=AKIA1234567890 token: tok_99",
  "first line\nsecond line with secret",
  "word ".repeat(100),
].map(text => context.shortErrorText(text, 120));
""")
    keyed, url, multi, long = out["lines"]
    assert "sk-live" not in keyed and "abc.def.ghi" not in keyed and "Bearer [redacted]" in keyed
    assert "hunter2" not in url and "AKIA1234567890" not in url and "tok_99" not in url
    assert multi == "first line"
    assert len(long) == 120 and long.endswith("…")


def test_a_fix_copies_its_command_and_prose_alone_has_no_copy_button():
    out = run_node(r"""
for (const [name, fix] of Object.entries({
  init: "Create one with `garuda init`.", ok: "Nothing to do.", setting: "Set `version: 1` in garuda.yaml.",
  prose: "Wait for the reset time.", two: "Merge it (`garuda sessions merge a`), or `ps -p 3`.",
  hostile: "Run `<img src=x> y`."})) out[name] = context.fixHtml(fix);
""")
    copied = {name: re.findall(r'data-copy="([^"]*)"', html) for name, html in out.items()}
    assert copied == {"init": ["garuda init"], "ok": [], "setting": [], "prose": [],
                      "two": ["garuda sessions merge a", "ps -p 3"], "hostile": []}
    assert out["ok"] == "" and "`" not in out["init"] and "<img" not in out["hostile"]


def test_a_crashed_session_never_reads_as_running():
    out = run_node(r"""
const row = (work, crashed) => ({session_id: "s", name: "n", label: crashed ? "crashed" : work, crashed,
  state: {work, process: "exited", outcome: null}, usage: "unknown", cost: "unknown",
  created_at: "2026-01-01T00:00:00Z"});
const page = r => context.sessionHeadHtml({row: r, stop: {phase: "idle"}}) + context.sessionOverviewHtml(r) +
  context.sessionResultHtml(r);
out.crashed = page(row("working", true)); out.working = page(row("working", false)); out.queued = page(row("queued", false));
""")
    assert "worker process is gone" in out["crashed"] and "It stopped without an outcome." in out["crashed"]
    for claim in ("Working for", "appears here when it finishes", ">updates by itself<"):
        assert claim not in out["crashed"] and claim in out["working"]
    assert "Waiting its turn" in out["queued"] and "It has not started" in out["queued"]
    assert "Working" not in out["queued"]


def test_metered_usage_is_shown_and_an_incomplete_sum_is_a_lower_bound():
    out = run_node(r"""
const m = (t, tu, c, cu) => context.meteredText({usage: "unknown", cost: "unknown",
  metered: {total_tokens: t, tokens_unknown_calls: tu, cost_usd: c, cost_unknown_calls: cu}});
out.none = context.meteredText({usage: "unknown", cost: "unknown"});
out.full = m(2100, 0, 0.5, 0); out.part = m(2100, 1, 0.5, 1); out.blank = m(0, 0, 0, 2);
""")
    assert out["none"] == out["blank"] == {"usage": "unknown", "cost": "unknown"}
    assert out["full"] == {"usage": "2.1k tokens", "cost": "$0.5000"}
    assert out["part"] == {"usage": "≥ 2.1k tokens", "cost": "≥ $0.5000"}


def test_get_started_ticks_what_is_done_and_goes_after_the_first_run():
    out = run_node(r"""
const card = (id, login, available) => ({id, available: available !== false, login: {state: login}});
const show = (sessions, roles, harnesses, ready) => {
  context.STATE.config = {native_models: {default: {credential: {ready, state: ready ? "ready" : "missing_key"}}, aliases: []}};
  return context.homeStartHtml({overview: {sessions_total: sessions}, providers: {harnesses},
    setup: {roles: roles.map(h => ({role: "r", harness: h})), diagnostics: []}});
};
out.fresh = show(0, [], [card("claude", "not_checked"), card("codex", "not_checked", false)], false);
out.none = show(0, [], [card("claude", "not_checked", false)], false);
out.ready = show(0, ["claude"], [card("claude", "authenticated")], false);
out.other = show(0, ["codex"], [card("claude", "authenticated"), card("codex", "logged_out")], false);
out.key = show(0, [], [], true);
out.later = show(3, [], [], false);
out.model = context.homeNativeModel();
""")

    def done(html):
        return dict(re.findall(r'data-step="(\w+)" data-done="(\w+)"', html))

    assert done(out["fresh"]) == {"login": "false", "init": "false", "run": "false"}
    copied = re.findall(r'data-copy="([^"]*)"', out["fresh"])
    assert copied[:3] == ["claude auth login", "garuda doctor --runtime claude", "garuda init"]
    assert copied[3].startswith("garuda run -t ")
    assert "Install Claude Code or Codex first" in out["none"] and "auth login" not in out["none"]
    assert done(out["ready"]) == {"login": "true", "init": "true", "run": "false"}
    # Logged in to a harness no role uses is not a login a run can use.
    assert done(out["other"])["login"] == "false" and "codex login" in out["other"]
    assert done(out["key"]) == {"login": "true", "init": "false", "run": "false"}
    assert out["later"] == "" and out["model"] == "missing"


def test_many_rows_of_one_kind_fold_after_the_newest_few():
    out = run_node(r"""
const rows = (n, hours) => Array.from({length: n}, (_, i) => ({row: {updated_at: new Date(Date.now() - hours * 3600e3).toISOString()},
  item: {key: "k" + hours + i, html: "<li>" + i + "</li>"}}));
const fold = list => { const items = []; context.homeFoldOld(items, list, "crashed");
  const last = items[items.length - 1].html.match(/<summary>(.*?)<\/summary>/);
  return [items.length, last && last[1]]; };
out.few = fold(rows(4, 1)); out.many = fold(rows(15, 1)); out.old = fold(rows(2, 48)); out.both = fold(rows(5, 1).concat(rows(2, 48)));
""")
    assert out == {"few": [4, None], "many": [4, "12 more crashed sessions"],
                   "old": [1, "2 crashed sessions older than a day"],
                   "both": [4, "4 more crashed sessions, 2 older than a day"]}


def test_a_denial_gets_the_reason_of_its_own_ask_or_none():
    """The same command is often asked twice; the reason must be that ask's, never a neighbour's."""
    out = run_node(r"""
const act = "bash({'command': 'rm'})", row = (id, reason) => ({id, name: "bash", reason: reason || "User denied: " + act});
const rec = (ask_id, tool_call_id, decided_by, summary, settled_at) =>
  ({ask_id, tool_call_id, action: act, approved: false, decided_by, summary, settled_at});
const label = (settled, ...rows) => { const chat = context.newChatState("c"); chat.settled = settled;
  return rows.map(([payload, at]) => context.denialText(chat, payload, at)); };
const stop = rec("a", "c1", "cancelled", "withdrawn", "1"), late = rec("b", "c2", "timeout", "nobody answered", "2"),
      you = rec("d", "c3", "you", "denied by you", "3");
out.byId = label([stop, late, you], [row("c3"), "4"], [row("c2"), "4"]);
out.stoppedOnly = label([stop], [row("c9"), "4"]);
out.otherId = label([late], [row("c9"), "4"]);
out.noId = label([rec("e", null, "you", "denied by you", "1")], [row("c9"), "4"]);
out.ambiguous = label([rec("e", null, "you", "denied by you", "1"), rec("f", null, "timeout", "nobody answered", "1")], [row("c9"), "4"]);
out.reusedId = label([rec("g", "call_0", "timeout", "nobody answered", "1"), rec("h", "call_0", "you", "denied by you", "3")],
                     [row("call_0"), "2"], [row("call_0"), "4"]);
out.policy = label([late], [row("c2", "Permission denied for bash"), "4"]);
""")
    assert out["byId"] == ["denied by you", "nobody answered"]
    for key in ("stoppedOnly", "otherId", "ambiguous"):
        assert "unknown" in out[key][0], (key, out[key])
    assert out["noId"] == ["denied by you"]
    assert out["reusedId"] == ["nobody answered", "denied by you"]
    assert out["policy"] == ["Permission denied for bash"]


def test_the_source_note_is_told_apart_from_the_users_message():
    from types import SimpleNamespace as Source

    from garuda.interfaces.web import grounding

    files = [Source(path="grounding/a (1).txt", bytes=5, origin=None, reader=None),
             Source(path="grounding/p.md", bytes=4096, origin="https://x.test/a", reader="read_file")]
    for sources in (files[:1], files):
        prompt = grounding.announce(sources) + "- my list\n\nI have added this file"
        out = run_node(f"out.split = context.splitAnnouncement({json.dumps(prompt)}); "
                       "out.plain = context.splitAnnouncement('I have added this file to your workspace.');")
        assert out["split"]["message"] == "- my list\n\nI have added this file"
        assert out["split"]["files"] == [source.path for source in sources]
        assert out["split"]["note"] == grounding.announce(sources).strip()
        assert out["plain"] is None


def test_reply_markdown_keeps_code_and_numbering():
    out = run_node(r"""
const md = context.chatMarkdown;
out.plain = md("a * b ** c, __init__ and 2**3**4\n  indented");
out.unclosed = md("```\na\n");
out.nested = md("3. x\n   ```sh\n   rm\n   ```\n4. y\n  - z\n\nafter");
out.year = md("shipped in\n2024. Then");
out.ticks = md("``a`b`` and ` alone");
const start = Date.now();
for (const evil of ["`a``", "**a", "[a](https://", "- ", "``` ", "* * "]) md(evil.repeat(20000));
out.ms = Date.now() - start;
out.limit = vm.runInContext("CHAT_MESSAGE_CHARS", context);
""")
    from garuda.interfaces.web.live import MAX_TASK_CHARS

    assert out["plain"] == "<p>a * b ** c, __init__ and 2**3**4\n  indented</p>"
    assert out["unclosed"] == '<pre class="chat-code"><code>a\n</code></pre>'
    assert out["nested"] == ('<ol start="3"><li><p>x</p><pre class="chat-code" data-lang="sh"><code>rm</code></pre></li>'
                             "<li><p>y</p><ul><li><p>z</p></li></ul></li></ol><p>after</p>")
    assert out["year"] == "<p>shipped in\n2024. Then</p>"
    assert out["ticks"] == "<p><code>a`b</code> and ` alone</p>"
    assert out["ms"] < 5000
    assert out["limit"] == MAX_TASK_CHARS


def test_an_approval_row_never_prints_a_ceiling_digest():
    out = run_node(r"""
const row = {session_id: "s", approval_id: "a", digest: "d", action: "rm", family: "shell", ceiling: "ab".repeat(32), task: "first"};
out.bare = context.approvalRowHtml(row);
out.chat = context.approvalRowHtml(Object.assign({chat: {chat_id: "c1", permission_mode: "smart", message: "now <b>"}}, row));
""")
    assert "abab" not in out["bare"] and "ceiling" not in out["bare"] and "first" in out["bare"]
    assert "permission smart" in out["chat"] and "message: now &lt;b&gt;" in out["chat"]
    assert 'data-open-chat="c1"' in out["chat"] and "first" not in out["chat"]


def test_an_agents_text_is_formatted_with_the_original_beside_it():
    out = run_node(r"""
const text = '<garuda-artifact type="summary">\n**Next** `a.html` [x](https://e.test)\n</garuda-artifact>';
out.linked = context.agentTextHtml(text);
out.plain = context.agentTextHtml(text, {noLinks: true, key: "k", label: "L"});
out.simple = context.agentTextHtml("just words\n\nand <b>more</b>");
out.fenced = context.withoutArtifactMarks('```\n<garuda-artifact type="x">\n```\n</garuda-artifact>');
""")
    for html in (out["linked"], out["plain"]):
        drawn, original = html.split('<pre class="text-original">')
        assert "<strong>Next</strong>" in drawn and "<code>a.html</code>" in drawn
        assert "garuda-artifact" not in drawn
        assert original.startswith("&lt;garuda-artifact type=") and "**Next**" in original
        assert "data-text-toggle" in original
    assert '<a href="https://e.test"' in out["linked"] and "<a " not in out["plain"]
    assert 'data-key="k"' in out["plain"] and 'role="region" aria-label="L"' in out["plain"]
    # Nothing to switch between, so no button; and never the agent's own tags.
    assert "data-text-toggle" not in out["simple"] and "<b>" not in out["simple"]
    assert out["fenced"] == '```\n<garuda-artifact type="x">\n```'


def test_files_an_orchestrate_step_applied_count_as_the_flows():
    out = run_node(r"""
const attempt = (status, paths) => ({applied: {status, paths}, rounds: [{tasks: [
  {status: "done", changed: ["a.py", "b.py"]}, {status: "failed", changed: ["no.py"]}]}]});
const of = (attempts) => context.runTaskFiles({flow: {orchestrate: [{step: "s", attempts}]}});
out.applied = of([attempt("refused", 9), attempt("applied", 3)]);
out.none = of([attempt("refused", 9)]);
out.plain = context.runTaskFiles({});
""")
    assert out["applied"] == {"names": ["a.py", "b.py"], "total": 3}
    assert out["none"] == out["plain"] == {"names": [], "total": 0}
