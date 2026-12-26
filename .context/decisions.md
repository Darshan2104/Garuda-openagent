# Durable decisions

## 2026-12-27 — One Activity list and one page per run (#1273)

Runs and Sessions showed the same store twice. `GET /api/activity` now gives one
list with one status word per run; old runs without an outcome and flow steps are
counted and left out until asked for, and a search looks through all of them. The
Runs table and charts stay as **Numbers** (`#/runs`). `#/sessions/<id>` and
`#/runs/<id>` open one page (`static/views_run.js`), on the summary or on every
turn, so every old link keeps its meaning. A failure is explained only from a
recorded code or text (`runWhy`); a code without words is shown as recorded, and
no reason is said to be no reason. While a run works the page has no verification
fact; from its end on, outcome and verification are always two.

## 2026-12-26 — Dashboard navigation: five places, one table in index.html (#1268)

The 11 tabs became five places (Home, Start, Activity, Usage, Connections), with
Approvals and search in the top bar. Every `#/...` route kept its page;
`#/start`, `#/activity` and `#/connections` are new and lead to the place's first
page until #1273 and #1274 build one page each. The markup in `index.html` is the
only list of places and pages. The number keys are now 1 to 5. Quick search reads
existing routes only (`/api/flows`, `/api/sessions?q=`) and builds rows with
`textContent`. The approvals sheet answers through the same code as the Approvals
page, and the button shows no number when it could not check.

## 2026-12-26 — Usage page: the lead figure is one that most sessions reported (#1272)

A token total is misleading when most sessions reported no tokens, so
`observability/usage_overview.py` scores tokens, metered cost and reported cost
by the share of sessions each is known for (partly known counts half). Tokens
lead from one half; below that, the cost that covers more sessions; with neither,
the number of sessions. Metered and reported cost stay two figures and are never
summed, although the mockup showed one sum. **Limits** on this page come only from recorded readings
(`interfaces/web/usage_limits.py`): the limit store, the status Claude Code sends
with its usage reports, limit stops and the last login check. Opening the page
runs no process, not even a version check; Refresh stays on Providers. A window
past its reset time loses its old percentage. **All-time figures** have their own
route, name the ledger's first date, and are summed once per process and
append-only file, then only from what was added. `Ledger.records` skips month
files outside the asked range. The API only gained fields.
**Cost before the range**: a harness cost is a running total, so a session resumed
after more than 31 days was counted in full. `observability/reported_baseline.py`
now finds each session's highest earlier figure in every month kept, parsing only
the costed snapshot lines and keeping each month's result in memory. If the month
a session began in has no ledger file, its first figure left adds nothing and the
sum is marked incomplete. This errs low on purpose: a session begun in a month
without any usage record, and first used in the next, reads the same way.

## 2026-12-26 — Dashboard redesign: the flow drawn as a wing (#1267, proposed)

The redesign (epic #1266) uses one drawing, a line that fans out into agents and
folds back, for the live picture, the Home strip, flow cards and empty pages.
Interaction moved from indigo to a dark petrol ink because every bright hue
already means a state; a solid colour block now only means "working". Models in
charts have their own `--series-*` colours, separate from states. The shared
rules and tokens are in `app.css`, the page blocks are divided by issue
(`docs/development/dashboard-design.md`, "Who owns what"), and existing pages
keep their components on the new tokens. The maintainer's approval of the mockup
is still open.

## 2026-12-26 — Home: actions in place, today in the reader's time zone, nothing moves under the hand (#1269)

Home answers approvals, resumes flows and starts logins with the functions of the
pages they come from; it sends no request of its own. Resume shows only when the
engine's `resume_check` says yes and this dashboard can start flows. A usage limit
that ends by itself is under Working now, since the user has nothing to do. Items
older than a day fold and are not counted, or the sentence would never be calm.
**Today** begins at the browser's midnight, sent as `since` to `GET /api/today`,
because the server may be in another time zone. A partial figure names what it
lacks; a harness's own cost estimate is never added to the metered cost. While
something is hovered or focused no item changes place. Harness health left Home:
problems are items there, the rest is on Providers.

## 2026-12-26 — The flow picture draws only what a flow recorded (#1270)

`GET /api/sessions/<id>/picture` (`interfaces/web/flow_picture.py`) is a pure read
for the flow page and Home. Usage records name a session, never a role, so the
role comes from the step session's own record; a receipt comes before it and the
plan after it. What none of them says is null, and "unknown" on the page.
**Two additions to the record.** A flow writes `flow_plan` at its start (step
kind, role, harness and configured model), because the configuration may change
before a later step runs; it is a plan, never evidence, and a resume keeps the
first one. A launch record is now also written for the sessions of parallel,
delegate and orchestrate steps, so their role and usage are known while they
run. Crash resume still refuses such a record: it has no supervisor identity.
**Cost.** Metered and harness-reported cost are never added, as in #1271: two
headline figures, two figures in a harness node, each with its own "at least". A
session with no cost makes the figure of its kind short; when its runtime is not
known, both. Earlier tries count for the role and
harness that ran them. A quota stop is drawn as paused, not failed.

## 2026-12-26 — Start page writes no settings (#1274)

Start adds no server route: it reads `/api/flows` and `/api/connections` and
starts through the existing preview and start requests, one click for both, with
one operation id per preview so a retry cannot start twice. Choosing a model per
role in the browser was left out. The user's `garuda.yaml` has comments and an
order the user cares about, PyYAML loses both, and Garuda has no editor that
changes one value in place; a rewrite of the whole file from a web page is not a
small, safe change. The page never offers `garuda init` over a file that only
fails to parse, because that command replaces the file.

## 2026-12-26 — Log in and log out of every harness from the dashboard (#1274)

The dashboard runs only commands a vendor documents and only from the manifest.
New: `codex login --device-auth` (Codex 0.171.0 `--help`), `opencode auth
login|logout` (OpenCode 2.3.2 `--help`), `omp auth-broker logout` (omp 19.8.14).
Goose (`goose configure`) and Pi (`/login`, `/logout` inside its app) document no
command a page can run, so their cards show the vendor's steps; Garuda never
deletes a credential file to sign someone out. A menu is answered by the name of
an option, checked on the screen before Enter; the browser never sends keys. A
question for an API key or a password is refused, whatever the page sends.
`login.status` is a second kind of login check, for OpenCode and Cursor: it runs
only on **Check now** and after a login or logout, and never stops a run, because
OpenCode works without an account and Cursor's check has not been tried on every
launch path. The check decides what an action did: a logout that exits 0 while
the check still says logged in is a failure. A logout while unfinished work uses
the harness is refused by the server until the request says `while_running`.
A vendor's search field in a menu can only be typed into, not erased: under
`TERM=dumb` Node ignores backspace.

## 2026-12-26 — Harness-reported cost is counted by what each report adds; Claude 0.110.1 turns are metered (#1271)

A captured Claude Code session (adapter 0.110.1, Haiku, two turns, then
`session/load` in a new process and two more;
`tests/fixtures/usage/claude-0.110.1-turns.json`) shows that `usage_update.cost`
is a running total of the harness session, also after the load, and that
`usage` in the `session/prompt` response is that turn's own: each rise in cost
equals the turn's tokens at one set of rates. The SDK documents the same.
**Cost**: `observability/reported_cost.py` counts, per harness session (adapter
and native id, any adapter version), only what a snapshot adds to the highest
earlier figure, credited to the Garuda session and time that reported it. Parts
therefore never add up to more than the harness reported. A figure that falls
adds nothing and marks the sum partial: it can be too low, never too high. A
zero from Claude is unknown (a crashed turn reports zero). `/api/usage` returns
it as `reported_cost`, never inside `measures.cost`; flow totals use the same
rule. A run whose last report has no cost keeps its last cost with
`cost_partial` (new optional snapshot field). **Tokens**: `PROVED` holds
`("claude", "0.110.1"): "per_turn"`. One `acp_usage_delta` per prompt, keyed by
the runtime's random segment id and turn number, since turn numbers restart after
a load. Input includes cache reads and writes, as native input does. All-zero
counts (a cancelled turn) and counts that do not add up are unknown. Counts cover
the main agent only; the harness's subagents are in its cost. Codex stays
unproved: only single turns are recorded. No user-set price per model: it would
need its own settings, rate rules and labels, so it is left for a later issue.

## 2026-12-06 — Owned parent-side refusals settle; a failed turn with a failed close quarantines

Extends the #963 entry below. **Owned flows** (`--check`, dashboard): a
refusal the parent raised after the attempt's intent wrote no receipt, so the
flow stopped with an unsettled intent (a checked flow then failed its evidence
coverage with `flow.verification_reconciliation_required`) and resume
quarantined it. `prepare_owned_step` now marks its refusals
`harness_closed: True` (nothing was started), and `execute_owned_role` raises
the post-closure `flow.authority_changed` with `RoleRefused.result`, the
attempt's failed `StepResult` with its bound closure. The engine settles the
first as a `stopped` receipt with the code, `stop.refused: true`,
`session_id`/`started_at` null and no closure or evidence boundary (coverage
skips its boundary, as it did for the confinement pre-start stop); the second
like a worker's own refusal (closure verified, evidence boundary published).
Each attempt keeps exactly one intent and one receipt. The codes
(`engine.PARENT_REFUSALS`: `flow.workspace_changed`,
`workspace.readonly_unenforced`, `flow.authority_changed`) are settled
refusals: never retried, and a checked flow keeps its resume checkpoint. Resume
is safe because it re-checks before any intent: `flow.workspace_changed`
refuses in `_validate_operation_workspace`/`_recorded_worktree` while the
admitted directory identity differs, and `flow.authority_changed` refuses
through the frozen check request's source identities (CLI, naming the file) or
the dashboard's authority digest, so resume keeps refusing until the user
restores the original, then runs a new attempt; `workspace.readonly_unenforced`
reruns once an image is configured (the pre-launch image check refuses
otherwise). A dashboard flow without checks keeps `owned_resume_check`'s rule
(only `RESUMABLE_CHECKED_STOPS`), as for #738 role refusals. An owned refusal
after the intent with neither proof is quarantined: a `quarantined` receipt
naming it, the lease heartbeat stopped, `flow.cleanup_unproved`.
**Unchecked flows**: `run_acp_task` sets `harness_closed` and `close_error` on
every failure it raises (not only `RoleRefused`). A mid-turn `AcpError` whose
`runtime.close()` raised (outside quota recovery, where that already raises
`CleanupUncertain`) becomes `engine.StepCleanupUnproved`: a `quarantined`
receipt with `session_id`, `failure` and `cleanup` messages, the stop
`flow.cleanup_unproved`, and resume's `flow.quarantined` names both. A failed
turn whose close returned keeps its failed receipt, also on a confined
(read-only Docker) step: a clean close is the same proof a successful step
settles on. `garuda run`, the SDK and the ACP server only gain the two
exception attributes.

## 2026-12-06 — Merge and editing-worker check containers carry the check labels

`worktrees._run_check` (the `garuda sessions merge` checker and, through
`check_snapshot_tree`, the editing-worker integration checker) now labels its
`garuda-check-*` containers with `acceptance.check_labels`, exactly as
`mode: docker` checks are. The session is the one whose recovery owns the
check: `sessions merge` uses the merged session; an editing-worker
integration uses the integrating parent session (`integrate(session_id=)`).
`garuda runtime recover --session S` already sweeps `garuda.check=S`
(`recovery.recover` with `release_dead_owner`, which runs for a completed
worktree run or flow session too), so a container a killed merge or parent
left is removed once its launching process is proved gone, with the same
liveness, host and name rules; no new recovery path was needed. A failed
merge check's outcome rides on `WorktreeError.check`, and its output tail is
redacted and bounded by `acceptance._tail` (2000 characters) before it is
stored or printed; `garuda sessions merge` prints the exit code (or the
timeout) and that tail under the error. The check command itself is
redacted the same way (`redact_text`) wherever it is echoed: the
`integration.check_failed` message, the outcome's `command` and the CLI.

## 2026-12-06 — Docker check containers are labelled for crash cleanup; flows ask for Docker at start

A `mode: docker` check container (`garuda-check-<hex>`, already `--rm`) now
carries `garuda.check=<session id>` (a flow's checks: the flow session) and
`garuda.check.pid`, `.identity` (start identity) and `.host` (a digest of
boot id, pid namespace and machine) of the Garuda process that launched it and
waits for its result. Killing that process mid-check used to leave the
container running until its command exited, with nothing able to tell it was
orphaned. `garuda runtime recover --session S` (and so the checked-flow crash
continuation, which runs the same recovery) lists the containers labelled
`garuda.check=S` and removes each one whose launching process is proved dead
by pid and start identity on this host; a live or unprovable process's
container, one labelled by another host (a shared daemon), and any container
not named `garuda-check-*` are kept. The owner labels, not the session label,
decide: a resumed flow reuses its session id but runs in a new process, so
only the dead process's containers go, never the check a live resume is
running. It is best effort with notes, not a refusal: the container mounts the
workspace read-only and its result has no reader, so a daemon that does not
answer must not strand the flow's lease. The integration checker's
`garuda-check-*` containers (`worktrees._run_check`) carry no labels and are
never swept.

A run or flow whose effective checks include a `mode: docker` check now asks
Docker for each image before anything starts: `garuda run`, `garuda flow run`
(with or without `--check`), `garuda flow resume` and the dashboard's owned
flow start and resume refuse with `verification.docker_unavailable` or
`verification.docker_image_missing` (exit 2) before any agent or step runs.
Before, every step ran (spending quota) and only the check phase found Docker
missing. Only checks with an acceptance authority count (an agent-suggested
check never runs). A flow whose check phase runs again (#772) launches no step,
so it is not asked at start; every check still asks when it runs, since
Docker can go away during a flow.

## 2026-12-06 — An unchecked flow step whose harness refuses to start settles with a receipt

`run_acp_task` raises a role refusal (`role.start_failed`, `role.adapter_mismatch`,
`role.options_unproven`, ...) after the flow journaled the attempt's intent. An
in-process (unchecked) flow wrote no receipt, so the flow stopped with an
unsettled intent and `garuda flow resume` quarantined the step as if the flow's
process had died mid-step. `run_acp_task` now marks the refusal
`harness_closed`: True when no runtime was built (refusals from the option
checks before the lease are marked explicitly) or `runtime.close()` returned,
which terminated and reaped the harness's whole process group (a failed start's
unproved cleanup keeps the process handle, so that close raises again); False
when close raised or the harness ran confined (its Docker container can outlive
the client). `flows.launch` returns a proved refusal as a failed `StepResult`
with `refusal`, exactly as an owned worker reports one (#738), so the receipt is
`stopped` with the refusal's code and `stop.refused: true`, it is never retried,
and a resume runs the step as a new attempt. An unproved refusal (or one from a
launcher that says nothing) after the intent is quarantined at once: a
`quarantined` receipt carrying `start_refusal`, written as `recover()` writes
one, and the stop `flow.cleanup_unproved` (flow `quarantined`); resume's
`flow.quarantined` names the start failure instead of a dead process. Checked
and dashboard-owned flows are unchanged: their owned worker already reports
the refusal with the step's proved closure, and parent-side refusals keep the
current stop. A refusal before the intent still writes nothing.

## 2026-12-06 — `--permission-mode` sets a role-less ACP run; `--mcp-config` refuses on ACP (#661)

A `garuda run` on an ACP harness with no role takes its permission from an
explicit `--permission-mode` (default `smart`), as cli.md documents and as the
OpenCode guide (`--runtime opencode --permission-mode auto`) requires. Before, the
flag reached `run_acp_task` only as a ceiling over the `smart` default, so it
could only lower the run. A role run is unchanged: the role's `permissions` stay
the authority and the flag may only lower them (`acp_permission(requested=)` is
ignored when a role exists). The dashboard and SDK ceilings are unchanged.

An ACP `garuda run` (foreground or `--bg` admission) with `--mcp-config` now
refuses before launch, as the SDK's `sdk.options_unsupported` does: Garuda does
not forward MCP servers to an external harness, so the explicit config and any
required server in it were dropped silently. A stdio MCP entry with no `command`
is malformed configuration (`mcp.config_invalid` when required, skipped when
optional) instead of failing at launch with `PermissionError: ''`.
`garuda runtime support --session` resolves a session name in the current
project (after an exact id, before a prefix), like `sessions show`.

## 2026-12-06 — A checked flow's resume refusal names what changed (#661)

The frozen check request keeps binding the exact bytes of every configuration
source its checks were resolved from (the verification design's source
identity; #768 kept the whole-request comparison), so any edit to the user
`garuda.yaml` while a checked flow is stopped still refuses its resume. The
saved resume request (`flow/verification-request.json`, still version 1) now
also records `binding`: the source paths and digests, check identities, ceiling
digest and limits. It authorizes nothing (the identity comparison decides); on a
mismatch it names what changed: the configuration file(s), the checks, the
ceiling or the limits, and says to restore it or start the flow again. The
pre-#768 clause ("resumes only from the directory it was started in") appears
only for a request saved without `binding`, i.e. before this change, where the
cause cannot be told apart. Requests without `binding` still resume as before.

## 2026-11-28 — Owned flows run step `retries`; parallel groups stay CLI-only

**Retries.** A dashboard-owned flow without checks (owned start and owned resume)
now runs step `retries` exactly as `garuda flow run` does (#810): only a launched,
settled attempt that stopped with a `RETRYABLE_STOPS` code runs again, the budget
is the step's total recorded attempts (a resume after exhaustion runs one more),
and refusals, settled role refusals, `flow.no_edits_changed`, interruptions,
liveness and quota stops never retry. The CLI's refusals are unchanged and shared:
`retries` on a parallel group, a reviewed step or a reviewed flow's terminal
reviewer refuses when the configuration loads (`config.invalid`, every caller),
and a checked flow refuses them with `flow.retries_unsupported`, now also at
preview (`garuda.scenarios.authority`, replacing `starter.retries_unsupported`)
and in `/api/flows` `start.reasons`. The engine still refuses them for checked
flows (their evidence coverage and resume checkpoint assume a stopped attempt
ends the run), owned run parents and queued runs (one attempt) and quota
recovery (`engine.retries_refused`).

Why it is safe without new machinery: `_run_with_retries` calls the same
`_run_step` per attempt, so each attempt has its own journal intent and receipt,
its own delegated lease capability (revoked after it), the start's approval
handler, its own owned worker and its own `_closed_step` proof (step id and
attempt bound). An unproved cleanup is `flow.cleanup_unproved` (or
`CleanupUncertain`), never retryable, so the flow quarantines. The authority
envelope and ceiling do not depend on retries; the plan digest contains the
flow definition, so a changed `retries` refuses a start (`starter.preview_changed`)
and a resume (`flow.resume_definition_changed`).

**Parallel groups: assessed, not implemented.** `_run_group` launches members
concurrently and in-process on a detached snapshot repository with
`capability=None`, no `require_owned`, no approval handler and no fallback
probe, and writes one intent and one receipt for the whole group. Owning them
would need: an owned worker per member bound to the snapshot (the closure's
`workspace_identity` is the operation's checkout, not the snapshot), a closure
proof per member and a group receipt that holds them all; all-or-nothing
capacity reservation for N concurrent workers (a `max_parallel: 1` harness would
otherwise deadlock or silently serialize); approval broker asks attributed per
member while N are parked at once; cancellation that proves every member closed
before the flow settles; and a journal/evidence shape for N concurrent attempts
(checked evidence counts boundaries sequentially and requires exactly two
journal entries per attempt). Guarantees at risk: per-attempt supervision
proof, capacity ceilings, evidence ordering and the two-entries-per-attempt
journal; review independence of members is unaffected. Estimate: several
hundred lines across the engine, owned role worker, flow evidence and capacity
plus a comparable test suite, so it is out of scope for a modest change. The
owned refusal (`starter.parallel_ownership_unavailable` at preview,
`flow.parallel_verification_unavailable` in the engine) now says why and that
`garuda flow run NAME` runs it.

## 2026-11-27 — A starter may select a configured flow by name (run-flow)

The browser (and `garuda starter run`) may now select any available configured
flow by name through one hidden catalog starter, `run-flow`
(`launch.select: configured`, one required `flow-name` field). This widens the
public starter boundary from five fixed targets to every flow `garuda flow list`
shows, so the selection is bounded:

- The request carries a name only. `validate_inputs` refuses anything but a
  garuda.yaml name (`starter.flow_invalid`) and `resolve_launch` resolves it
  against `packaged.available(resolved)` (`flow.unknown`); a definition is never
  accepted from the caller.
- A project flow is selectable, with informed disclosure rather than a gate.
  Configuration applies a project flow without trust everywhere (`garuda flow
  run`, and the packaged starters when a project overrides their flow), and
  `garuda config trust` grants nothing for a file that only defines flows, so a
  trust gate here could never open. Instead the digested plan carries
  `provenance.flow_origin` (`source`, the defining `file`, and `trusted` from
  `project_trust.is_trusted`), the pipeline repeats it, and readiness adds the
  non-blocking warning `flow.project_source`. The definition is in the preview
  digest, so an edited project file is refused at start (`starter.preview_changed`)
  before any intent is written.
- What already needs trust still does: untrusted project checks and native
  model ids stay withheld, so a run-flow of a project flow runs only the user's
  and explicitly requested checks. Role definitions and the permission ceiling
  stay the user's: a project may narrow a user role (permissions, write policy,
  fallbacks, consults), but a selected flow whose role's harness, model, agent,
  harness mode or effort the project chose (a project-only role, or one that
  changes the user's) is refused (`starter.project_role`, readiness). Without
  trust a project role could otherwise pick any registered harness and an ACP
  model. The packaged starters keep their existing behaviour for project roles.
- It uses the existing preview, start and status path unchanged: the same
  compile digest and authority digest revalidated at admission, the same
  operation id and duplicate protection, write-mode gating, the Linux-only owned
  start, and the `--max-permission` ceiling on every step role, parallel member,
  reviewer and fallback. No new route or launcher.
- Flow shapes the owned engine refuses after admission are refused at preview:
  `starter.retries_unsupported` and `starter.isolation_unsupported` in the
  authority (outside the digested envelope), the existing
  `starter.parallel_ownership_unavailable`, and `flow.long_run_unsupported` in
  readiness. They apply to every flow starter: packaged flows have none of these
  shapes, so the five starters' previews, digests, commands and refusals stay
  byte-identical for the packaged flows (pinned in `tests/test_starter_pins.py`);
  a configured override with one now refuses at preview instead of at start.
- `run-flow` is a checked flow starter like `build-review`
  (`CHECKED_FLOW_STARTERS`): its starts pass `checks` (explicit `options.checks`,
  else `()`), so its equivalent `garuda flow run NAME --task TASK --check …` runs
  the same checks and delivers the same step prompt.
- `garuda starter list` and the dashboard library still list five starters;
  `starter show` and `GET /api/scenarios/run-flow` answer `starter.unknown`.
  The preview adds a read-only `pipeline` (`garuda/scenarios/pipeline.py`) for
  `run-flow` only.

## 2026-11-26 — A review packet covers every attempt of the reviewed step (#814)

Each attempt of a reviewed step is a new session with a fresh baseline, and
`FlowRunner._review_packet` built the packet from the latest attempt's session
only, so on round 2 the reviewer saw just that round's files (`complete: true`)
while round 1's edits counted as preexisting dirt. The packet now compares the
current workspace with the baseline of the first session of the reviewed step's
first attempt. `_first_attempt` finds that attempt from the flow's receipts on
disk plus `done` (so stopped attempts and receipts loaded on resume count; an
attempt refused before launch is skipped) and `_first_session` names the
session whose baseline is the base: the receipt's `session_id` today, the first
entry should an attempt ever run several sessions. Round 1 keeps the recorded
session delta; later rounds use the new `changed_since_baseline`, which shares
`_review_delta` (the old checks of `review_diff_evidence`), and the same list
feeds the diff excerpts and `config_evidence`. A missing, uncaptured,
other-workspace or unattributable first baseline, a missing earlier receipt, or
a first attempt with no session (quarantined) makes the list and diff
`unknown`. The packet gains an `attempts` block (first, latest,
`baseline_session`); `candidate` stays the latest attempt, so the candidate
binding and resume approval check are unchanged. `PACKET_VERSION` is 2 because
`changed`/`diff` now mean the step's whole contribution; nothing reads the
version or recomputes a stored digest.

## 2026-11-26 — SDK ACP runs deny unattended approvals (#801)

`SoftwareAgent._run_acp` attached no approval path, so the harness's first
`session/request_permission` (e.g. an `execute` call) was never answered and
the run hung with its session `running`. It now passes the same broker-backed
handler a headless `garuda run --runtime` uses (`run_guard.broker_approval_handler`
with no answerer): every ask is parked, denied at once and audited as an
`approval:*` meta record. `acp_adapter_for_workspace` gained an
`approval_handler` pass-through for this. `SoftwareAgent` exposes no approval
callback (native runs have none either), so none is added; callers who want to
answer asks use `Conversation(approval_handler=...)`, which was already
deny-by-default. The session record, baseline, start, prompt, segment attach and
finish now sit in one `try`, so any exception, cancellation or
`asyncio.wait_for` timeout settles the session `failed`/`cancelled`. A process
killed by a signal still cannot settle itself; that stays the job of session
recovery.

## 2026-11-26 — SDK ACP runs refuse resume; unknown runtimes are typed (#804, #805)

`SoftwareAgent(runtime="claude").run(task, resume=...)` started a fresh harness
session and returned `success=True`, dropping `resume`, `resume_all_projects`
and `events`, while the docs said `resume="latest"` continues the newest
session. The SDK now refuses them on ACP with `OptionsUnsupportedOnRuntime`
(`sdk.options_unsupported`), through `refuse_unservable_options`, before the
harness starts. Resuming was not wired up: the CLI's ACP resume is spread over
`_plan_resume` (`interfaces/main.py`), `run_acp_task`'s `_resume_or_brief`
(`session/load` or a brief fallback) and the attachment brief, none of which the
SDK's `_run_acp` shares, so reusing it would not be a small change. The docs
now say resume is native-only in the SDK and point to `Conversation` (which has
no resume or events argument to drop) and `garuda run --resume`. An unknown
`runtime=` raised a bare `ValueError` from `SoftwareAgent` and `Conversation`;
`acp_adapter_for_workspace` now resolves the id first and raises
`UnknownRuntime` (`garuda/runtime/registry.py`, a `ValueError` so existing
handlers still match) with the CLI's `harness.unknown` code and the configured
runtime ids on `.known`, as `garuda doctor --runtime` reports them. The message
is unchanged. It is exported from `garuda.sdk`.

## 2026-11-26 — SDK refusals carry the CLI's agent and workspace codes (#798)

`AgentSpec.load("nonexist")` and `SoftwareAgent(agent="nonexist").run()` raised
a bare `FileNotFoundError`, and `SoftwareAgent(workspace="/nonexistent").run()`
surfaced a git `BaselineError`, where the CLI says `agent.not_found` and
`workspace.missing`. `garuda/agents/resolve.py` now raises `AgentNotFound`
(`FileNotFoundError`, `code = "agent.not_found"`) for an unknown name and from
`AgentSpec.from_file` for a missing file. `workspace_refusal` moved from
`garuda/interfaces/main.py` to `garuda/workspace/paths.py` (the SDK must not
import the CLI module; `main` re-exports it) beside `require_workspace`, which
raises `WorkspaceMissing` (`FileNotFoundError`) or `WorkspaceNotDirectory`
(`NotADirectoryError`), both `WorkspaceUnavailable` with the CLI's codes.
`SoftwareAgent.run` and `Conversation.run` check a local workspace first, as
`garuda run` does. The classes subclass the old built-in types so existing
`except FileNotFoundError` handlers keep working; following `sdk.*` errors, the
message carries no code prefix and the code is on `.code`. All are exported from
`garuda.sdk`.

## 2026-11-26 — A session list limit is an integer >= 1 everywhere (#792)

`garuda sessions --limit -1` sliced away the oldest session, `--limit 0` printed
"No saved sessions." while sessions existed, and JSON-RPC `sessions` did the same
and surfaced `int()`'s message for `"abc"`. `0` is refused, not read as "no
limit": no doc ever promised that meaning, and an unbounded list is already
spelled `limit=None` in code. One rule, `validate_session_limit` in
`garuda/core/sessions.py`, now guards `SessionStore.list_sessions` (raising
`SessionLimitError`, a `ValueError`), and every caller applies it before reading:
`garuda sessions --limit` and the eval dashboard's `--limit` use the argparse
type `session_limit_arg` (usage error, exit 2); RPC `sessions` answers
`-32602 Invalid params` for anything but a JSON integer >= 1 (strings such as
`"5"` are no longer coerced); `GET /api/sessions` answers 400 for `limit=0` as
it already did for a negative or malformed limit.

## 2026-11-26 — A plan-mode run returns its plan and never leaves plan mode (#771)

claude-agent-acp 0.110.1 ends planning with ExitPlanMode, sent as an
"Approve Plan" `session/request_permission` with `kind=switch_mode` and the
plan in `toolCall.rawInput.plan`. Every allow option switches the session to
an editing mode (`default`, `acceptEdits`, `auto`, `bypassPermissions`); the
adapter has no "plan done" answer. Its "No, keep planning" (`reject`) answers
`deny` with `interrupt: true` and the adapter ends the turn `cancelled`, still
in plan mode. `AcpRuntime` now answers any `switch_mode` request itself while
the agent reports mode `plan`: it selects the reject option (or answers
`cancelled` without one), never consults the approval handler (so no
`permissions` level or interactive answer can fail open), and records an
`approval_request` plus an `approval_settled` deny event. When the agent then
ends that turn `cancelled` and Garuda did not cancel it, the plan (the
request's `rawInput.plan`, else its text content, at most 200,000 chars) is fed
as the turn's message and the turn closes `completed` with a `plan_produced`
lifecycle event; the session stays open in plan mode. A later denial in the
same turn, or no plan text, keeps the old cancelled-turn handling. The
`plan-exit` fake-agent profile reproduces the adapter's request shape. Plan-mode
runs report `claude-sonnet-5-5` because Claude Code itself upgrades a Haiku
main model while planning ("haiku plan upgrade"); Garuda sets no model there.

## 2026-11-26 — A context fork names a non-native source (#770)

`prepare_context_fork`, shared by `garuda sessions fork-preview` and
`garuda run --fork`, reads the selected meta before the snapshot of
`messages.json`. A source whose last runtime segment is ACP (or, without
segments, whose model is `acp:<runtime>`), or a flow session, raises
`ForkSourceNotNative` (a `ValueError`) with `fork.source_not_native: ACP session
<id> (runtime <r>) has no message history to fork; context forks work on native
sessions only.` Before, the snapshot failed first on the absent `messages.json`
with the generic `record is missing, unreadable or symlinked`, which suggested a
corrupt store. Both entry points keep exit 2 and write nothing. A session
whose last runtime segment is native is unaffected.

## 2026-11-26 — A checked flow's check ceiling binds the flow workspace, not the cwd (#768)

`FlowExecutionService` builds the check `PermissionEngine` with
`workspace_root=` the flow workspace resolved to an absolute path
(`service._bound_root`), for CLI runs and resumes and for dashboard-owned
starts. Before, the engine defaulted to the process cwd, which is part of the
frozen request's `ceiling` (`snapshot_policy()["workspace_root"]`), so
`garuda flow resume` from another directory failed with
`flow.verification_reconciliation_required`. `_execute` also resolves the
workspace once, so configuration reads and frozen check sources use one
spelling. Resume still compares the whole saved request digest: changed
checks, sources, ceiling or workspace refuse. Requests saved before the fix
(ceiling = the start cwd) resume only when the current request equals the
saved one under a cwd-bound engine, i.e. from the directory the flow was
started in (a start from inside the workspace already matches); anywhere else
they refuse with a message naming that rule. The saved request format is
unchanged. Background admission records already resolve their roots; no other
frozen record took the cwd.

## 2026-11-26 — A flow session's `updated_at` follows its state (#763)

Every flow engine meta publication (`FlowRunner._publish`: running, verification,
stop, interruption, completion, and step-session `flow_step` marks) stamps
`updated_at`, and each step receipt advances the flow session's `updated_at`
(best effort: the receipt is already durable). `begin` set it once and the store
merge only defaults it, so a completed flow reported `updated_at == created_at`.
`created_at` never moves. `sessions list` and `latest` order by `updated_at`, so
a flow now ranks by its last activity, as a run session already did via
`finish()`.

## 2026-11-26 — A checked flow stopped in its check phase reruns its checks (#772)

Steps are never replayed past a durable check-phase intent, and that does not
change. The check phase, however, can now run again. `flow resume` on a CLI
checked flow recorded `interrupted` with a published phase that has no
uncertain check (`FlowService._rerun_request`) calls `FlowRunner.rerun_checks`.
That method re-proves the saved request and flow definition, that every step
attempt settled, the published phase (or one a crashed rerun already archived),
and that the phase is bound to the committed evidence manifest. It acquires a
new mutating lease and requires the current fingerprint to equal the old
phase's candidate. It then runs `_finalize_verification` with `supersedes=`
the old phase digest. The owned prepare (`_may_supersede`) refuses unless the
old phase's owner is another, provably dead process and no check of it is
uncertain. `FlowVerificationRecords.prepare` archives the old phase, and any
commit it never published, as `verification-{phase,commit}-<id>.superseded.json`
before it replaces `verification-phase.json`, so a crash leaves one phase,
never none. Only the new phase's receipts become the verdict. No interrupted
receipt is ever published as a result. We rerun instead of publishing the old
terminal receipts because a commit must be made by the phase owner, and a
cancelled check has no verdict to publish. `runtime recover` releases a lease
its owner quarantined only for the check phase
(`_settled_check_quarantine`: the flow is `quarantined` with no commit and no
unsettled step, the phase is published, no check is uncertain, and the
holder is the phase owner), via `reclaim_dead(settled_quarantine=True)` with
every other proof intact. It then records the flow `interrupted` with
`flow.check_phase_interrupted`. A `quarantined` or `running` flow in that state
refuses `flow resume` with `flow.recovery_required`. `AcceptanceRunner` now
reconciles on cancellation. A terminal receipt that was durable before the
cancel arrived (the field race: its acknowledgement was lost) is kept, and the
flow is no longer treated as launch-ambiguous and quarantined.

## 2026-11-26 — Flow recovery and background writes advance `updated_at` too (#776)

The #776 report (3-step unchecked flow, `updated_at == created_at`) came from
runs of a stale pre-#763 install: its step sessions lack the `acp_mode` and
`trace_detail` keys current main writes, and a 3-step flow run on current code
in the same home advanced `updated_at`. Fake-agent regressions now pin 1-step
and 3-step flows (checked and unchecked via the CLI, unchecked with typed
artifacts via `FlowRunner`), resume and recovery. The flow-session writes that
still bypassed `FlowRunner._publish` now stamp `updated_at` through
`engine.advanced`: `recover()`'s quarantine, background-parent adoption in
`_begin`, and the background worker's terminal and cancelled-before-dispatch
states. The store merge still only defaults `updated_at`; generic session
writes are unchanged.

## 2026-11-26 — A SIGTERM'd checked flow settles; a killed flow is recoverable (#760)

`flow run` and `flow resume` cancel the flow on SIGTERM as asyncio does on
SIGINT, so the engine's settlement runs instead of the process dying with the
lease and slot held. When an owned step is cancelled after activation and its
supervisor's ECHILD receipt (outcome `cancelled`) and any Docker confinement
closure are proved, `execute_owned_role` raises `StepInterrupted` (a
`CancelledError` carrying the bound closure). Only a checked CLI flow absorbs
it (`uncancel`): the attempt gets its evidence boundary and a `stopped`
receipt with `flow.interrupted`, which is in `RESUMABLE_CHECKED_STOPS`. The
flow then stops through the ordinary checkpointed path, so `flow resume` reruns
the step. `_closed_step` accepts `cancelled` only for that stop code. Every
other caller, and any unproved closure, keeps the plain cancellation
(`interrupted` or `quarantined`). `garuda runtime recover` on a flow parent no
longer classifies it as a native session (`RestartState.FLOW`; never a native
resume). Before it reclaims anything it requires every step session's recorded
worker to be proved dead, and every `owned-docker` record of the flow without
`closure.json` to have its containers proved absent by name (`docker` missing
or failing refuses). Then the #711 lineage proof runs as before. A flow left
`running` by a dead owner with nothing held is recorded `interrupted` with
`flow_stop.code: flow.owner_lost`. `flow resume` on a checked flow before its
check phase refuses `flow.recovery_required` (still `running`) or
`flow.interrupted_unsettled` (a launched attempt never settled) instead of
reporting corrupt check records. A step session's recovery refusal names its
flow.

## 2026-11-26 — A read-only flow step's prompt says it is read-only (#762)

A `no-edits` step, a role with `permissions: readonly` and every parallel
reviewer member get `[garuda] The overall task is:` + the task, then the step
line and `engine.read_only_instruction(outputs)`: "This step is read-only. Your
job in this step is to <job by output: notes/plan/review>, without editing
files...; Produce only your <outputs> artifact(s)." A task worded "Fix ..." no
longer invites a scout/planner/reviewer to patch; Codex ends its turn when such
an edit is denied, which failed `plan-only`. Writable steps' prompts and a
`launch_kind: run` parent's exact task are unchanged. Guidance only:
confinement, permission brokering and the no-edits check are unchanged. A
read-only step that fails after Garuda denied an `edit`/`delete`/`move` call
keeps `flow.step_failed`; its message adds "(the agent attempted to change
files in a read-only step)". The fake ACP agent's `edits-unless-read-only`
profile keys on the phrase `This step is read-only.`

## 2026-11-26 — "No findings" is a valid approval; an invalid review resumes (#761)

`review.FORMAT` now tells a reviewer to approve with nothing to report by leaving
`findings:` empty. Under `verdict: approve` only, the line parser also reads a
common "no findings" marker (`none`, `- none.`, `No findings`, `n/a`,
`findings: none`, `findings: []`, optionally followed by punctuation and a
remark) as no findings. It never weakens a real review: `verdict: changes`
still needs a real `- [severity]` finding, a "none" line beside findings is
refused, and prose such as `- None of the paths ...` is still not a finding.
`flow.review_invalid` joins `RESUMABLE_CHECKED_STOPS`: the reviewer's receipt
is settled (it ran; only its block did not parse) and the published
`flow_continuation` already names the reviewer as pending, so a resume runs the
reviewer again on the same frozen candidate, and the invalid review never
counts as a round. A checked flow stopped before its checks with any other code
has no resume checkpoint; `flow resume` now refuses it with
`flow.stop_not_resumable` naming that code, instead of reporting missing or
corrupt check records.

## 2026-11-25 — An ACP usage snapshot belongs to its Garuda session (#758)

A snapshot row's key digest now includes the Garuda `session_id` besides the
source (`<runtime>:<version>:<native session>`), figures and context. A session
that continues the agent's own session through `session/load` (once an adapter
is in `PROVEN_LOAD`) and reports the same figures as the session it resumed was
refused by the ledger as a duplicate, so its `Reported usage` was missing. An
exact replay within one session still writes nothing. Delta keys, cursors and
`report_id`-keyed snapshots stay per native source, so a cumulative counter is
never counted twice across Garuda sessions. Existing rows keep their old keys:
nothing is migrated, and `reported_usage` reads rows by `session_id` and segment,
never by key.

## 2026-11-25 — Trace polish: flow totals, zero approvals, reported adapter version (#755)

`sessions show FLOW` adds `step_reported_usage` (`flows.trajectory.steps_reported_usage`):
each step and member session counted once, its `reported_usage` read from one
ledger pass, the costs added. Reported only: never added to metered usage, never
a spend-cap input; `coverage: ledger_unreadable` rather than a guess.
`approval_summary` returns `{"requested": 0, ..., "all_denied": false}` when
there is no request but the session has an `acp_session` record (approvals are
tracked by the broker from the handshake on, #691), and `None` otherwise ("not
recorded": native runs, pre-#691 sessions, an ACP run that failed before its
handshake). A host ACP run's usage-ledger rows are keyed by the discovered
adapter version, or by the handshake's reported version when discovery has none
(`unknown`: a harness whose manifest has no `version_pattern`,
e.g. goose, cursor or pi, or a failed probe). Mode/option proofs and
`role.adapter.version` still use the discovered version: a reported version is
not proof for option support.

## 2026-11-25 — Review independence is a preflight before the first step (#753)

`FlowEngine._check_review_independence` runs `rv.check_independent` for every
required (`independent` not `false`) review a run will still execute, through
`_review_plans`, the same `_role_plan` resolution `_review_loop` launches with
(the loop keeps calling it, and the run-time check after fallback/consults is
unchanged). A fresh run calls it right after the confinement-image preflight,
before quota-recovery admission, the evidence baseline and any step; a resume
calls it before its step loop, skipping reviewed steps already completed unless
a continuation resumes them. What counts as independent is unchanged, and a
waived review is never preflighted. The message names roles explicitly:
`role "reviewer" would run as opencode, the same identity role "coder" runs,
falls back to or consults`.

## 2026-11-25 — A flow trajectory names what ran and carries its checks (#752)

An attempt's `model`/`adapter_version` come from the receipt's role plan when it
recorded them, else from the step session, never by changing receipts (they are
covered by checked-flow resume digests, #683/#696): `model_source` is `role`
(configured `model_id`), `agent` (the session's `reported_model`: the model the
ACP agent confirmed selecting, else the `model` option's current value it
offered at `session/new`) or `session` (a native step's model);
`adapter_version` is `role.adapter.version`, else the agent segment's
`reported_version`. `sessions show` keeps `model` (`acp:<harness>`) and adds
`reported_model` beside it. Ledger rows are not back-filled: `UsageReport.model`
stays "only when the adapter reported it", so an opencode snapshot still has no
model and the attempt's `model`/`model_source` answer the question instead.
The trajectory's `verification` (and one `check` export record per check, plain
`flow show` lines) is read by `verification_records.study`: phase, commitment
and receipts are read without the check store's lock and bound by digest to the
published references; nothing is reconciled or repaired, and a mismatch reads
as `coverage: unreadable` with no checks rather than a guessed result. Commands
are redacted; output tails are not exported.

## 2026-11-25 — A failed step's cause stays on the flow's stop (#749)

When a step fails (`flow.step_failed`, or `flow.quota_wait`), the engine reads
the step session's recorded `error_code`/`error_detail` (falling back to the
launcher's own reason) and keeps it, redacted again and bounded (code 120,
detail 500 characters), as `cause: {code, detail}` on the `FlowStopped`, the
step receipt's `stop`, and the flow's `flow_stop`. The message appends the
reason for owned-worker (checked) launches too, which previously reported only
`step X did not complete` because the worker's result carries no error.
`flow show` prints the cause on its own line and the code once; `flow show
--json` and `flow export` report `stop.cause` (`null` when unknown). Stop codes,
resumability and the worker result protocol are unchanged; parallel reviewer
members get the same cause.

## 2026-11-25 — Each ACP session records its study-trace level (#691)

A persisting ACP runtime writes the `observability.trace_detail` level its
events use (`metadata` or `commands`) into the session's meta as `trace_detail`
when its session starts or resumes, and a handoff target when it is bound to
the session; so every path that persists ACP events (CLI, background, flow
steps, SDK, handoffs) records it in one place, the adapter. The read model, `sessions
show` (text and `--json`) and the flow trajectory/export session records report
it; a missing or unknown value reads as `null` (text: `unknown (not
recorded)`), never a guessed level, so sessions from before this read as
unknown. A resumed session records the level of its latest run. The default,
the setting's source (user settings only) and what each event persists are
unchanged.

## 2026-11-25 — Flow trajectories: step timings, attempt identity and export (#726)

Every flow step receipt now records `started_at` (when its intent was
journaled), `finished_at` (when the receipt was built) and `duration_ms`
(monotonic); an attempt refused before launch has `started_at` and
`duration_ms` `null`. Parallel members keep their own role plan. The read
model's attempts report what ran from the receipt's role plan (`runtime`,
`runtime_kind`, `model`, `effort`, `permissions`, agent digest, adapter version,
fallback decision) instead of omitting it. `garuda flow show FLOW --json`
prints one trajectory object, and `garuda flow export FLOW --out FILE` writes
it as owner-only JSONL (`flow`, `journal`, each `attempt` then its session's
`event` records, `summary`), ordered by the journal's intents. Both are
read-only. The export copies only what the step session already persisted at
the user's `observability.trace_detail` level and never a native transcript;
recorded free text is redacted again on the way out. Garuda's metered usage
and the adapter-reported figure stay separate fields and are never summed.

## 2026-11-25 — Every ACP harness's reported mode is checked; unclassified modes need yolo (#732)

The #700 mode check applied only to `claude` and `codex`; every other harness
ran in its own mode unchecked. Now every ACP run has a required authority: the
level of the mode Garuda selects, else the run's own permission. Before the
first prompt the reported mode must need no more, on every harness, or the run
refuses with `role.mode_unenforced`; so do a missing mode, an unknown mode and
a harness with no mode table. OpenCode's modes are classified from a no-prompt
handshake of opencode 2.3.2 and its source: `build` runs tools by the user's
permission rules (by default without asking) and `plan` still runs shell by
those rules, so both need `auto`, and a `smart` OpenCode run refuses. Cursor,
Goose, oh-my-pi and Pi are not installed here and their modes are not
documented in the repo, so they stay unclassified. A `runtimes:` entry with its
own id is not classified by the `agentInfo` name it reports, which is the
agent's claim and not proven anywhere; replacing the shipped manifest of the
same id keeps the shipped table, and a trusted global entry may classify its
own adapter's modes (`modes: {mode: permission}`, recorded as `classified_by:
runtimes`). Garuda's own tables win over it, and a project cannot set it. Only `permissions: yolo`, the top of the scale,
accepts an unclassified or missing mode (recorded with `authority: null`):
nothing exceeds what the run asked for. `auto` does not, because an unknown mode
may approve everything; Garuda's own default for yolo stays a non-bypass mode
where it can select one. A confined readonly run accepts any mode on a harness
with no readonly mode, as the read-only mount is the write boundary
(`enforced_by: confinement`). `acp_mode.required` is now the authority, not a
mode name.

## 2026-11-25 — Dead-owner reclaim needs proof that a tmux session or container is gone (#730)

`garuda runtime recover` could release a killed run's lease while its tmux pane
or docker/remote container still wrote to the workspace: those processes run
under the tmux server or the Docker daemon, never carry the owner's lineage
token, and are not recorded as session children. Now `TmuxEnvironment`,
`DockerWorkspace` and `RemoteWorkspace` durably record the executor before
starting it (a write failure refuses the start) and forget it only after a
clean stop. `LeaseStore.reclaim_dead` refuses while any executor record for the
workspace is unreadable, of an unknown kind, or not proved gone by its recorded
tmux socket or docker endpoint, and the refusal gives the stop command. A
proved-gone record is removed during reclaim. Runs started before this change
left no record, so their executors stay outside the check.

## 2026-11-25 — An exited process no longer makes the descendant scan inconclusive (#731)

The dead-owner lineage scan (`ownership.surviving_descendants`) skips a
same-user process that has wholly exited: its `/proc/<pid>/stat` state is `Z`
or `X` and so is every thread under `/proc/<pid>/task`. Such a process runs no
code, and reading its `environ` raises `PermissionError`, which used to turn
the whole scan into "cannot be inspected" whenever any unreaped zombie with
younger ancestry existed (a just-killed orphan, the child of an unrelated
daemon), so `garuda runtime recover` refused spuriously. A zombie leader with
a running thread has not exited and is still checked. A process that vanishes
during the unreadable-process check is treated as exited. Everything else
stays fail closed: a live unreadable process with no older ancestry still
makes the scan inconclusive, and the refusal now names that pid instead of
blaming a missing `/proc` or owner identity.

## 2026-11-25 — A checked flow step refused before its prompt stops with its own code (#738)

An owned role worker (every step of a `--check` or dashboard-owned flow) now
reports a `RoleRefused` from its role pipeline, such as `role.start_failed`
(logged-out harness) or `role.model_unavailable`, as a typed result
`{"refusal": {"code", "message"}}` instead of crashing out of the worker. A
crash left no result, so the step lost its code and, before #723, was treated
as unproved cleanup (`flow.cleanup_unproved`, flow quarantined, lease and
harness slot kept forever). The parent accepts a refusal only as a failed
result with no output and a `role.`, `harness.` or `config.` code, bounded and
redacted. The attempt keeps the full closure and evidence-boundary proof of any
other failed step; only then is its receipt `stopped` with the role's code and
`stop.refused: true`, and a checked flow records its resume checkpoint, so
`flow resume` retries it under the original checks (#683). A refusal reported
after the worker asked to retain ownership is still `CleanupUncertain`, so
genuinely unproved cleanup still quarantines. Unchecked in-process flows are
unchanged.

## 2026-11-25 — A run on a logged-out harness refuses with `harness.logged_out` (#739, #668)

Since discovery reads a logged-out Codex as `unauthenticated` (#715),
initial selection refused an explicitly named runtime (`--runtime`, a role's
harness, `defaults.role`) with an untyped `SelectionError`, which reached the
user as a traceback (rc 1), and a `--bg` session ended `failed` with no
recorded error. Selection now raises `HarnessLoggedOut` (a `SelectionError`
subclass) for a named candidate whose auth is `unauthenticated` or
`expired`, and `role_execution.run_task` turns it into
`RoleRefused("harness.logged_out", ...)`: "role <r> runs on <h>, which is not
logged in." (or "runtime <h> is not logged in.") plus the manifest's login
instructions, exit 2, before any session or runtime exists. It never falls
back to native or `routing.fallback_runtime`; a role's own `fallback:` chain
is still walked first by `_apply_role`, unchanged. `garuda run --bg` runs the
same documented login check, fresh, at admission and refuses there; only the
documented logged-out answer refuses, an unknown or failed check does not. A
worker whose harness logged out after admission, or that meets any other
`RoleRefused`, settles its session `refused` with `error_code`,
`background_refusal` and `refusal_reason` (a session another path already
settled keeps its outcome). Any other `SelectionError` reaching
`run_task_guarded` is reported as `runtime.selection_refused` (exit 2)
instead of a traceback. Flow steps and dashboard starts launch through the
owned role path, which already refused with `role.start_failed`.

## 2026-11-25 — Sessions record what they ran as (#726)

Every session records its `workspace_kind` (an ACP run `local`, at session
start; a native run its kind). An ACP run records, right after the agent
starts and before any option is applied, its `agent_segment` (definition name
and digest, runtime, the adapter's reported name and version) and
`agent_digest`, and `acp_session.session_request`: the `session/new` or
`session/load` method, `cwd`, and MCP server names and count only; a server's
command, arguments and environment are never recorded. `sessions show` adds
`workspace_kind`, `adapter`, `acp_mode` and `initial_selection`. A start taken
from a role's own fallback chain is recorded in `initial_selection` as
`source: fallback` with `fallback_from` naming the primary harness, instead of
`explicit`. No trace level or default changes.

## 2026-11-25 — A killed role worker with a proved cleanup receipt releases its holdings (#723)

When an owned role worker (a flow step, or a dashboard `run-with-role` /
`ask-role` run) dies without reporting its result, but its Linux subreaper
supervisor still publishes a valid terminal receipt (outcome `exited`,
`linux-subreaper` cleanup with ECHILD), the step is a failed step
(`flow.step_failed`, "the role worker exited without a result"), not
unproved cleanup. The receipt proves the worker's whole process tree,
detached `setsid` children included, has been reaped, and the role's only
out-of-tree resource (owned Docker confinement) is closed by the parent as on
any exit, so nothing that could write remains. The parent therefore releases
the workspace lease and the step's capacity slot itself, while the dashboard
is still running, and nothing is left `quarantined: true` once it stops.
Quarantine is kept, as before, when the supervisor's receipt is missing or
invalid, when the outcome is not `exited`, when a result names another
session, when docker confinement close fails, and when the worker itself
asked to retain ownership (`quarantine` on its control channel, now recorded
as `RoleControl.quarantine_requested`) before dying. `garuda runtime recover`
is unchanged and still never releases a quarantined holding.

## 2026-11-25 — SDK refuses mode and mcp_config on ACP; routed --bg limits refused at admission (#724)

`SoftwareAgent` and `Conversation` on an ACP runtime raise
`OptionsUnsupportedOnRuntime` (`sdk.options_unsupported`) before the harness
starts for `mcp_config=` (MCP servers are not forwarded to external harnesses)
and for any `mode=` other than `None`, `standard` or `interactive`. The SDK
harness path secures only the default permission's harness mode (#700/#709);
the CLI's readonly ACP path needs confinement the SDK does not set up, so a
`readonly` request is refused rather than silently widened, and `eval`/
`rigorous` gates exist only in the native loop. `garuda run --bg` with no named
runtime or role, when it carries a limit ACP cannot enforce, now repeats the
foreground's deterministic selection (trusted routing, rules, default) at
admission (`setup.predict_routed_runtime`) and refuses with the foreground's
message and exit 2 if it selects ACP. Only when an enabled classifier would be
consulted is the route unknown at admission; the worker then refuses and settles
the session `refused` (`background_refusal: run.acp_limit_unenforceable`,
`refusal_reason`), not `failed`.

## 2026-11-25 — Remote ACP error text is redacted, failed tool output is not traced, disk quota is not a usage limit (#729, #727, #728)

The `data` cause copied from an agent's JSON-RPC error (#721) and the error's
`message` are passed through `redact_text` in `remote_error`, before they reach
the exception text, `detail` or any sink; a flow step additionally redacts the
`AcpError` text (remote cause or stderr tail) it stores as `StepResult.error`,
so step receipts and stop messages never carry the raw text. With
`observability.trace_detail: commands`, a failed tool result keeps only its
`status: failed`: its `content` is the tool's output, so no `error` excerpt is
persisted and "tool output is never kept" holds for failed calls too (this
narrows the #691 entry below). Free text such as `quota exceeded` types an
error `harness.limit_reached` only when it does not name an operating-system
quota (`disk quota`, `os error N`, `EDQUOT`, `errno`); Codex's structured
`codexErrorInfo: usageLimitExceeded` still always does. The SDK records an ACP
turn's adapter usage on a failed turn too, as the CLI does (#690).

## 2026-11-25 — Unparseable MCP configs, workspace start failures and failed ACP turns fail closed (#673, #671, #674)

An MCP config file that does not parse, or whose server container has the
wrong shape, raises `ConfigError` (`mcp.config_invalid`, exit 2 from `garuda
run`, `mcp list` and `mcp trust`) instead of loading no servers, since Garuda
cannot prove it declares no required server. A single non-mapping entry, which
cannot be required, is still skipped; an empty file still means no servers.
A docker, remote or tmux workspace that cannot start raises
`WorkspaceStartError` (a `RuntimeError`, message led by
`workspace.start_failed`); `garuda run` prints it, and a missing-workspace
baseline failure (`workspace.baseline_failed`), as one line with exit 2. Every
startup refusal now also settles the four-field session state to failed, so it
no longer reads as crashed, and the lease is released as before. Closing an ACP
runtime that never started no longer raises. The Garuda ACP server answers a
turn whose result is unsuccessful with an `error` update and a JSON-RPC error,
not `end_turn`; the native loop logs a failed model call as one bounded line
(stack at debug level).

## 2026-11-25 — Opt-in study traces, offered options, failure codes and denial counts (#691)

`observability.trace_detail` (user settings only; `metadata` default, or
`commands`) decides what an external run's persisted trail keeps. `metadata`
is unchanged. `commands` adds each tool call's title, command, up to five
named paths and harness-subagent parent call, and the message of a failed tool
call or error event, each redacted and bounded; tool output is never kept and
an unknown value keeps `metadata`. Every ACP session records the agent's
offered options and modes (`acp_session`) before applying any, and a failed
run's `error_code` and redacted `error_detail`. `sessions show` adds
`approval_summary`; `garuda run` warns when approvals were refused, without
changing its exit status (a completed turn stays completed).

## 2026-11-25 — External usage is recorded on every outcome and shown as adapter-reported (#690, #691)

An ACP run records its adapter's last usage report after the harness closes,
whatever the outcome, instead of only after a completed turn: a failed or
cancelled turn keeps the cost its adapter reported. A confined (readonly) run
is keyed by the adapter version the image's own handshake reported and marked
`confined: true` (a new optional ledger field on snapshots and deltas).
`sessions show` and `/api/runs/<id>` add `reported_usage`: the latest snapshot
per segment, summed across segments, labelled `adapter_reported`. It is display
evidence: the session's `usage`/`cost` stay `unknown`, nothing is summed into
ledger totals, and no spend cap counts it.

## 2026-11-25 — Claude Code adapter 0.110.1 role options; model fallbacks; config check (#695, #714)

The no-prompt capability capture proves model, effort and harness mode
selection on Claude Code adapter 0.110.1 (Haiku 5.5, efforts and `auto`), so
role option proofs cover Claude 0.110.1 and 0.85.0. Proofs stay per exact
version. Consult forwarding keeps its 0.85.0-only proof. A different adapter
binary is chosen by replacing the shipped manifest in trusted global
settings (`runtimes:`), not with a `harnesses.<id>.command` key: launch
commands stay in the one trusted place.

`role.model_unavailable` is now a pre-start fallback reason. For a chain entry
that names a model and is not the last, Garuda starts the adapter once
without a prompt and reads the models a new session offers. Only a proven
adapter's answer counts, and a probe that cannot tell is not a reason. An effort
or mode that the model does not offer still refuses. `garuda config check`
checks every role and fallback entry before a run; with `--probe` it sets the
options on a scratch session, so model-dependent efforts and modes are checked
against the installed adapter.

## 2026-11-25 — The ACP startup deadline is configurable per harness (#687)

`harnesses.<id>.handshake_timeout_sec` in the user `garuda.yaml` (an integer
from 5 to 600; default 30) bounds an ACP harness's startup calls: initialize,
session/new, session/load and role option sets. It is user-only; a project
file that sets it is refused as `config.project_widening`. Every launch path
that builds an ACP runtime through the manifest factory reads it. A user file
that cannot be read keeps the default, because the deadline bounds a wait and
authorizes nothing. A startup timeout now names its deadline and the setting
that raises it.

## 2026-11-25 — An ACP usage-limit error is typed `harness.limit_reached` (#684)

A JSON-RPC error from an ACP agent keeps a bounded, one-line copy of its
`data` message (Codex puts the real cause there behind a generic `-32603
Internal error`). A usage-limit cause, either Codex's `codexErrorInfo:
usageLimitExceeded` or the text saying the usage limit is reached, raises
`AcpUsageLimitError`. Its message leads with `harness.limit_reached` and the
harness's own words, including any reset time, and drops the generic
`Internal error` text. Causal evidence codes it `harness.limit_reached`. The
session's error event records that stable code, never the text. Quota
recovery's quota pattern accepts the typed code. Eligibility still needs a
closed Codex step, no permission or cancellation wording, and a proved
exhausted quota reading, so typing the error alone never dispatches work.

## 2026-11-25 — A logged-out status that exits non-zero is logged out; doctor checks fallbacks (#669, #680)

Runtime discovery (`runtime inspect`/`list`) now reads a login status command
that exits non-zero for its documented logged-out answer only, so a logged-out
Codex (`codex login status` prints `Not logged in`, exit 1) shows
`unauthenticated` instead of `unknown`. A failing command is never trusted for
a logged-in answer or a version. `garuda doctor` checks harnesses used only in
a role's `fallback:` chain; a missing or logged-out fallback-only harness is a
warning, since the role can still start but that fallback can never be taken.

## 2026-11-25 — SDK ACP runs refuse model and agent options; `--bg` refuses ACP limits at admission (#712)

An SDK run or conversation on an ACP runtime raises
`OptionsUnsupportedOnRuntime` (code `sdk.options_unsupported`) before the
harness starts when it was given `model`, `reasoning_model`,
`collection_model`, `model_binding` or a non-default `agent`: the harness runs
its own configured model and agent, so these were silently ignored. No role
option mapping is proven for the SDK, so nothing is mapped. `garuda run --bg`
whose role or `--runtime` resolves to an ACP runtime refuses `--max-turns`, an
invalid `--deadline-sec` and the run-tree spend caps at admission with the
foreground run's message and exit status 2; nothing is queued or spawned. A
background run whose runtime is only chosen later by routing is still refused
when its worker selects ACP.

## 2026-11-25 — A withdrawn terminal approval stops its stdin reader (#675)

On a POSIX terminal the approval prompt's reader thread waits in `select()`
for a complete line, or for a wake-up byte, before it calls `input()`. When the
prompt is withdrawn because the approval was answered from another terminal or
the dashboard, timed out or was cancelled, the reader stops without consuming
input, prints `approval withdrawn`, and no thread stays blocked in `input()`;
the run finishes and the process exits. Previously the orphan `input()` thread
kept `asyncio.run` and the interpreter exit waiting until the user pressed
Enter. A reader that has already taken a line, piped stdin and Windows keep the
previous behaviour: the next line is discarded and the prompt is reprinted.

## 2026-11-24 — Recipes are validated before any step runs (#682)

`garuda recipe run` validates the whole recipe before it prepares a workspace.
Recipes are strict like other Garuda configuration. Unknown top-level, parameter
and step keys refuse, as do an empty `steps` list, a step without `agent` or
`prompt` (`agent` has no default), and a `mode` outside the run modes. A
`{{placeholder}}` must name a declared parameter. A step agent must resolve
through the step resolver. The CLI refuses undeclared `--param` names. Every
refusal is a typed `recipe.*` error with exit 2. Library callers of
`run_recipe` keep undeclared parameters, but a missing required parameter
or an unfilled placeholder now refuses before the first step. `RecipeError`
is still a `ValueError`.

## 2026-11-24 — A proved-dead owner's lease and slot are reclaimable (#676, #703)

Owner death still never releases ownership by itself. `garuda runtime recover`
now releases a session's retained leases and ordinary capacity slots, including
flow-step slots `<flow>:<step>:<attempt>`. Each release needs four proofs: the
owner is confirmed dead by its pid and start identity, the record is unchanged
under its store lock, the owner did not quarantine it, and no live same-user
process carries the owner's `GARUDA_OWNER_LINEAGE` token. Recorded children of
the session and its flow steps are reaped first. A live or unknown owner is
never evicted. Quarantine is now persisted on the lease and slot, so it outlives
the owner. Without `/proc` the descendant scan cannot run and recovery refuses.
Plain `recover()` and acquisition keep their previous refusals. `doctor`
classifies leases by owner state and lists capacity slots.

## 2026-11-24 — Handoff, flow and agent-check references refuse typed (#698, #699, #670)

`garuda runtime handoff` hands off only natively owned sessions. The preview
and `--confirm` both refuse an externally owned source up front with
`runtime.handoff_external_source`. The refusal points to
`garuda run --resume S --as RUNTIME` and `garuda runtime reclaim`. Recovery's
ownership checks are unchanged. `flow show` and `flow resume` resolve a flow
reference like the session commands do (ID, unique prefix, name, or `latest`
limited to flow sessions). An unknown reference refuses with
`flow.session_not_found`, a non-flow session with `flow.not_a_flow`. A stopped
flow's recorded `flow_stop` code, step and message appear in `flow show` and
in the session flow projection. `garuda agent check` treats a qualified name
(`garuda/`, `user/`, `project/`) as an agent, as other agent commands do. A
missing agent or file is `agent.not_found`.

## 2026-11-24 — CLI storage, MCP and approval-id refusals are typed (#677, #672, #678, #704)

`garuda run` reports a strict-storage failure as `storage.unavailable` or
`storage.corrupt_record` (exit 2) instead of a traceback; storage still fails
closed and nothing is written. `garuda mcp list` reports a malformed required
entry as `mcp.config_invalid` (exit 2), the error `garuda run` already gives.
`garuda approvals answer` refuses an approval id that could leave the session's
approvals folder as `approval.invalid_id` (exit 2); the channel's id check is
unchanged. Approval evidence names each record kind's counter explicitly, so a
delivery record no longer makes `sessions show` or the dashboard session view
fail.

## 2026-11-24 — Live-log polls and duplicate starts tolerate their writers' windows (#667)

A background-task poll re-snapshots a running capture log when its timestamps
changed but its size has not grown yet: the kernel updates the timestamps of
an in-flight append before its size, so that state is not tampering. Growth
is still the only accepted change, any change once a completion receipt
exists still fails, and a log that never settles still reports
`capture_failed`. A launch-intent reader now waits, like a creator, for a
just-created intent directory to gain its lock, so a duplicate dashboard start
racing the first request's store creation is not refused with 503. A lock
that never appears still fails closed.

## 2026-11-24 — ACP runs fail closed on the harness mode the agent reports (#700, #694)

Every ACP run requires a harness mode, including runs with no role and SDK
conversations, which may do at most what `smart` allows. Garuda sets that mode
only on an adapter version where modes are proven. After `session/new` and
every set, and before the first prompt, the mode the agent reports must be no
broader than the required one. Otherwise the run refuses with
`role.mode_unenforced`. That covers no reported mode, a mode Garuda does not
know, and an unproven adapter whose own default is broader, such as Claude Code
adapter 0.110.1 starting in `auto`. An explicit `permissions: auto` role
therefore still runs on an unproven adapter that reports `auto`. Readonly
confinement is unchanged. The session records the confirmed mode and whether
Garuda or the agent chose it (`acp_mode`, role `effective_mode`). Role options
are set model first, and each later option is checked against what the agent
offers after the previous set. An unavailable model reports
`role.model_unavailable` with the offered list, and a mode a model does not
take names the model and the permissions that fit.

## 2026-11-24 — ACP runs enforce the deadline; SDK ACP runs refuse custom tools (#701, #702)

`garuda run --deadline-sec` on an ACP runtime counts wall-clock time from launch.
The prompt gets the time that remains. When that runs out, the adapter sends
`session/cancel` and then stops the harness process. The session is saved as
`failed` with `stop_reason: deadline` and `error_code: run.deadline_exceeded`.
The budget is saved under `limits.deadline_sec`. A deadline that is not a finite
number above 0 is refused there. `--max-turns` is refused on ACP runtimes,
like the spend caps: the harness's tool loop runs inside one Garuda turn.
The SDK refuses registered tools and `load_project_tools=True` on an ACP
runtime with `ToolsUnsupportedOnRuntime`, before launch; no MCP bridge
serves them to a harness. SDK ACP sessions save the harness as
`acp:<runtime>`, as the CLI does, and write the same usage-ledger snapshot.

## 2026-11-24 — Proven readonly ACP confinement permits inspection (#689)

After the Docker preflight or parent-owned confinement proof, readonly ACP
runs grant only one-time approvals for `execute`, `read`, `search` and
`fetch`. The broker denies write requests and every other tool kind, including
missing kinds, and records each kind, outcome and reason. The read-only
workspace bind mount is the boundary. The harness retains its selected mode,
and host readonly approval remains deny-all.

## 2026-11-23 — ACP role runs preserve their runtime authority (#668)

An ACP role selected for a standalone CLI run requires the local workspace
kind. Enforce this before dispatch because Garuda workspace flags cannot
confine an external harness. The role's pre-start chain may still supply a
native entry for a non-local workspace kind; with no such entry the run refuses.
An ACP startup failure ends the role run on the selected harness and surfaces
the startup error. The role's configured pre-start chain is its only fallback.

## 2026-11-23 — Explicit CLI agent selection binds to ACP roles (#679)

Explicit `--agent` and `--agent-file` use the role's agent projection for both
explicit and default ACP roles. Unsupported fields refuse before launch and
competing definitions refuse with `config.conflict`. The session role records
the effective definition digest. A definition's permission mode requires a
proven harness mode or read-only confinement. Background admission validates
the same projection and binds the selected definition digest through dispatch.
Older queue records stored `build` even when the caller omitted `--agent`.
Those ACP role launches require fresh admission. Native runs still default to
`build`.

## 2026-11-22 — Codex ACP 2.9.0 role options (#662)

The no-prompt capability capture proves model, effort and harness mode
selection on Codex ACP 2.9.0. Role option proofs cover 2.9.0 and 2.1.1.
Quota-bound recovery and consult forwarding retain their separate 2.1.1 proofs.

## 2026-11-19 — Project model trust follows runtime identity (#520)

Resolve role harness aliases through the static trusted registry before
classifying project model authority. Native aliases require the same hash-bound
model grant as native itself. An unresolved identity cannot exempt a model from
trust. Planning refuses to use a model admitted only for an external runtime
if the same reference now resolves to native. Trust preview runs no discovery
probes.

## 2026-11-19 — Held conversations own resumable checkpoints and final outcomes (#528)

SDK and dashboard conversations share ConversationRecord for message/working
state checkpoints and finalization. Publish a user turn before queued work can
start, checkpoint loop progress and settlement, and close from the actual last
result or cancellation. The held conversation emits one session span; inner
turns suppress their own session delimiters so recovery audit remains strict.
Workspace evidence failures persist failure, never a completed result.

## 2026-11-19 — Flow resume approvals bind individual candidates (#524)

Persist review approval per build step with the candidate session, attempt,
workspace version, reviewer receipt, policy and packet digest. Resume validates
that binding against completed receipts and approved history. A global latest
review status cannot approve another build; legacy unbound approval refuses.

## 2026-11-19 — Dashboard close settles work before releasing ownership (#521)

Chat close withdraws approval access and cancels/awaits its active job before
session or workspace teardown. The close task is shielded from HTTP request
cancellation and settles fully before cancellation propagates. Workspace
evidence and lease release therefore follow completed turn cleanup.

## 2026-11-19 — No-edits includes linked Git administrative state (#522)

Resolve alternate administrative/common directories through sanitized Git
queries. The bounded manifest checks their refs, HEAD, hooks and config, and
compares indexes by staged entries so Git stat-cache refreshes are harmless.
A malformed or unavailable Git pointer leaves attribution unknown and cannot
produce an unchanged result. This remains a guardrail, not confinement.

## 2026-11-19 — LSP result source reads require ordinary permission approval (#525)

A language-server location is a path reference, not permission to read its
source. Definition and reference rendering evaluates lsp permission for each
target through the shared approval path before excerpt reads or column
conversion. ASK without approval withholds the location.

## 2026-11-19 — Required MCP configuration fails closed before launch (#527)

Read required status before normalizing server fields. Malformed required
entries, including entries with ambiguous non-boolean required flags, refuse
toolkit startup. Invalid optional entries retain per-entry isolation.

## 2026-11-19 — Role write restrictions survive project overlays (#526)

User no-edits is a ceiling alongside permissions and grants. Project role
replacement cannot remove it, and flow step policy can only add a no-edits
restriction. CLI and flow launches use that effective restriction.

## 2026-11-19 — Output references stay inside validated schema nodes (#519)

A local output-schema reference may target only a node traversed as a schema
by the restricted compiler. JSON Pointer decoding matches runtime resolution.
Annotation and instance-data objects cannot become schemas through a reference,
so their unchecked keywords cannot trigger file or network retrieval.

## 2026-11-18 — Rigorous planning inherits run authority (#500)

Rigorous mode resolves the packaged `garuda/plan` profile directly. Its read-only
planner selects from the caller's admitted tool instances and keeps the caller's
effect ceiling. The planner
admits read-only effects, the built-in Bash tool under its inspection policy,
and the built-in terminal tool. Its delegated permission engine inherits the
run's policy and approval broker. Its tool context carries the caller's
per-tool limits.

## 2026-11-17 — Diagnose malformed global settings before harness probes (#497)

Doctor reads the same strict global settings loader as runtime catalog preparation
and reuses runtime section parsers, collecting errors across sections as
`settings.invalid` in text and JSON with exit 1. Missing settings remain valid.
Invalid settings withhold configuration-dependent harness probes; the settings
check constructs hook callbacks without executing them. Missing, empty and
comment-only files, and null configuration sections, retain built-in defaults.
Explicit non-null, non-mapping routing sections and zero/false/empty-sequence
global documents now refuse in the shared parsers rather than silently becoming
defaults. Null reminder sections also load as absent under strict validation.

## 2026-11-18 — ACP stdio output uses cancellable pipe writes (#507)

ACP stdio bounds queued output, with no timeout on queue backpressure while
stdin remains open. Reads continue during an ordered dispatch, retaining at
most the frame bound plus one read chunk so EOF is observed even when replies
are blocked. The cleanup deadline applies only after input EOF or teardown
begins; output queue waits, pending prompts and output drain share that one
deadline. It bounds output waits after EOF, not an in-flight ordered handler
such as session creation or runtime startup. Expiry during an output wait
cancels the writer and bypasses protocol error delivery on the stalled
channel. Nonblocking stdout writes let cancellation settle the readiness wait.
The connection owner observes the writer alongside its nonblocking input
read, so a terminal output failure starts session teardown without stdin EOF.

## 2026-11-17 — Bound inbound transport work and preserve log progress (#485, #486, #488, #489)

Inbound HTTP authenticates headers before body reads and refuses ambiguous
framing. JSON-RPC separates bounded, short-lived header admission from
authenticated request capacity; long runs have their own bounded slots so
control calls remain available. Untrusted header reads cannot reserve request
slots, and fresh connections can replace the oldest pending header read.

ACP retains bounded incomplete frames across reads and drains replies at EOF
until completion, writer failure or the cleanup deadline. Its package export
is lazy so module execution does not preload the entry point.

Dashboard tail and SSE share bounded scanning without changing persisted logs.
Oversized complete records advance at their newline and are counted in polling
and SSE skip notices. Torn records never advance the cursor; a finished
session ends its SSE stream when a poll delivers no records and makes no cursor
progress, including a torn final append. Internal CLI commands remain parseable
while public help and invalid-choice errors omit them.

Transport sizes, deadlines and response codes are documented in
[Architecture](../docs/ARCHITECTURE.md).

## 2026-11-17 — Local writes prefer atomic publication and retain newlines; glob propagates failures (#478, #481, #484)

LocalEnvironment validates UTF-8 before touching the destination, stages a sibling
file, flushes/fsyncs it and replaces the destination atomically. If staging
creation fails with EACCES, EPERM or EROFS for an existing writable regular file,
it instead truncates and writes the already-encoded bytes in place. This fallback
preserves edits in non-writable directories but can lose data on a mid-write I/O
error; encoding failures still leave the destination intact. Other staging or
replacement failures leave the destination intact and clean any staging file.
Existing mode bits and file-symlink referents are preserved; special files are
refused and existing destinations must still be writable. New files use the
normal umask. Replacement changes the inode (hard-link aliases retain old bytes);
ownership, ACLs and extended attributes are not copied. Directory write permission
is required for atomic replacement. Sibling files named `.garuda-write-<hex>.tmp`
are visible to watchers and Git during staging and may remain after SIGKILL.
Symlink resolution loops become ELOOP tool errors. Cancellation settles the write
thread before returning, without a rollback guarantee; concurrent writers and
directory-fsync crash durability are outside this contract. Docker and remote
environments share host upload staging
cleanup, including encoding and transfer failures; `docker cp` destination writes
retain their existing semantics. Write/edit/multi-edit return encoding and OS
write failures as tool errors.

Local full reads decode strict UTF-8 without newline translation, and bounded
page digests hash that same original content. CRLF, bare CR and mixed endings
round-trip through local edit/multi-edit. This supersedes the historical universal
newline and non-atomic-local-write descriptions in the #368 decision below;
version preconditions remain observations rather than a compare-and-write lock.
The accepted local-CRLF limitation is removed from BACKLOG.

Glob uses the grep fallback's portable file-descriptor status channel to retain
find, sort and refining-filter failures through pipelines. These utilities' own
stderr joins the status channel, so diagnostics fail closed as tool errors even
with a zero utility status or no matching paths. Unrelated login-shell startup
stderr does not fail a successful search.
No workspace interpreter or Bash pipefail dependency is introduced. Completeness
still depends on utility reporting: macOS find can silently ignore symlink cycles.

## 2026-11-17 — Correct delivered ownership and session documentation (#490)

The architecture and module references describe the existing `DockerRoleOwner`
boundary: owned readonly/no-edits ACP roles require a confinement image and
proved container removal before workspace/capacity release; ambiguous cleanup
retains quarantine. This corrects stale refusal wording, without changing runtime
authority or the earlier daemon-resource closure decision. The backlog no longer
lists native reclaim, SDK conversation session evidence or dashboard chat's
shared approval audit as missing. Recipe/eval/ordinary-subagent session-baseline
evidence remains open; per-child workspace observations do not close that gap.

## 2026-11-17 — Opt-in model-driven editing-worker fan-out tool (#471, #384)

Trusted Python callers may set `AgentConfig.editing_worker_fanout=True` alongside
an editing-worker service. The default is off; profiles, project settings, CLI,
dashboard and ACP cannot enable it. Shared `prepare_run` inserts the reserved
`fan_out_editing_workers` tool only with admitted `invoke_subagent`, a local
workspace, unrestricted effects, effective permission outside readonly, no
denial of `invoke_subagent` or `integrate_editing_worker`, no
explicit removal, a nonempty allowlist when configured and another depth level.
Caller-supplied tools with this name are removed before assembly. Children never
inherit it; workers retain their stateless built-in toolkit and no delegation.

`core/editing_fanout.py` validates the whole request, rechecks permissions and
local backends, and refuses an already exhausted shared SpendGate before launch
with `cause` (`tokens`, `dollars` or `cost_unknown`). Every task resolves
`evaluate_tool_call("invoke_subagent", ...)` before any launch; an ASK refusal
refuses the entire batch without charging launches.
`SpendGate.would_refuse(0)` recognizes tokens exactly at the cap without changing
reservation or refusal counters. This advisory precheck refuses at equality,
where a zero-token `admit` could still succeed; per-call `admit` remains authoritative.
`run_editing_workers` owns unchanged allowlist/depth/launch/deadline/capacity
bounds and concurrent settlement. Ordered versioned JSON receipts use existing
typed child delivery. Tiny live budgets refuse before launch; compact receipts
omit summaries and ancillary paths before generic shaping can clip them. The
delivery budget is the smaller of live output space and the buffer threshold.

Optional in-order integration calls only the existing checked service after
children settle. Each candidate first resolves
`evaluate_tool_call("integrate_editing_worker", ...)` with its ID and provenance
digest, preserving ASK/DENY through the installed session broker. Refusal maps to
`integration_refused` / `integration.permission_denied`; the existing service
still enforces the parent's effective path and acceptance permissions.
Entries omit the pre-integration receipt `state` after an integration attempt;
`outcome` and `integration.state` describe the result without a stale ready claim.
It stops on quarantine and maps integration outcomes, passing through the
service's `rebase` evidence for successful disjoint rebases and stale-base refusals.
Ordinary `ExceptionGroup` maps to `worker.batch_failed` after sibling quarantine;
cancellation and fatal base exceptions propagate. The shared root broker
serializes approval asks FIFO and attributes worker asks to their candidate
IDs; in-order integration asks retain the parent identity (#476). Disjoint
stale siblings can rebase through the existing integration service (#475).
CLI/dashboard service construction remains deferred. Permission checks are
guardrails, not a sandbox.
No speed, cost or quality measurement is added.

## 2026-11-17 — Run-tree approval asks are presented one at a time and attributed (#473)

The root session broker already receives descendant asks through delegated
permissions. Its attached answerer now presents FIFO in park order, with one
invocation active; settlement cancels that request's answerer, and queued asks
that settle are never presented. Expiry starts at park time, including time
queued. External file, inbox and native answer channels remain unserialized:
they already name an id and digest and retain first-answer-wins routing.
Duplicate active ids are rejected before constructing a request or taking
cleanup ownership, preserving the original prompt, provenance and answer path.
Each broker is confined to one event loop at a time; reuse across sequential
`asyncio.run` calls does not support overlapping loops or threads.

`core.approval_outcome.approval_requester(identity, engine)` supplies task-local
child session, agent, depth, kind and parent session provenance around native
child execution. Nested children restore the enclosing identity. Identity grants
no authority. Requester identity and effective ceiling fingerprint are bound
into request digests, file publication and outcome records; allows recheck both
root and requester ceilings, and a missing requester engine denies. Root asks
keep their existing digest fields, record keys and unlabelled prompt; presentation
timestamps are recorded only for attributed children. No remembered allow or
always-allow grant is introduced; identical sibling actions need separate answers.

`TerminalApprover` is single-loop only: all approval users of one stdin must
share the same event loop, as CLI run/chat do. It does not serialize concurrent
loops in different threads. Do not replace a loop with a withdrawn read still
outstanding: closing the loop cannot stop its input thread, which can consume
a later loop's input without a reprint. Within the shared loop it serializes
prompts across brokers and retains one shielded input reader with its prompt owner.
Worker queue labels show a presentation-time count of unanswered, unexpired
requests, including the current ask ("N waiting"). This snapshot is passed to
the answerer without changing the parked request returned by `pending()`.
Withdrawal prints a notice; that read's line is discarded even if it completed before the next
prompt, which is reprinted for a fresh answer. EOF records disconnected. The
remaining stale read can compete with chat's own `input()` or
`confirm_cross_project`'s bare input for a subsequent line;
that line is never applied to an approval. Dashboard live-chat card labels and
vendor fan-out remain follow-ups. This supersedes the historical approval policy
in the #384 entry below.

Native broker callbacks must cooperate with async cancellation. Cancelling an
await of `to_thread` does not stop its thread; only `TerminalApprover` retains
and drains such stale reads. Request-aware callbacks opt in with a callable
`ask_request(request)` method; ordinary string callbacks remain supported.
The unused `cli.stdin_approval` wrapper is removed; production entry points
and tests use `TerminalApprover(stream)` directly.

## 2026-11-17 — Rebase spelling checks include directory prefixes; lineage requires publication evidence (#470 review)

Rebase rejects newly ambiguous NFC/casefold spellings across every file and
directory prefix in the combined tree, including collisions with unchanged
parent paths. Identically spelled shared directories remain allowed. Existing
parent ambiguities cannot gain new spellings. Git metadata basenames are
excluded after NFC/casefold normalization too, including mixed-case ignore,
attributes and modules files.

This strengthens the disjointness claim below and replaces unconditional
post-apply lineage recording. After recording integration, a best-effort parent
snapshot must equal the checked tree before the service records a new lineage
edge. A mismatch or capture exception leaves the integration state unchanged
and adds no edge; subsequent stale siblings cannot attribute that publication.
Rebase receipt tree IDs describe the proved, checked candidate and destination
at validation time, not isolation from concurrent external writers. The
preimage equality proof follows from path disjointness; there is no separate
user-facing `preimage_changed` reason. These controls remain guardrails.

## 2026-11-17 — Stale editing siblings rebase only over this service's own disjoint integrations (#470)

This supersedes the whole-base refusal policy in the 2026-11-16 editing-worker
concurrency and measurement decisions. A ready stale candidate can rebase only
when parent HEAD, symbolic ref and staged index match admission and the current
tree is reachable from its base through successful integrations recorded by this
service instance in memory. Outside drift, restarts and terminal refusals cannot
be retried through this path. No-op integrations preserve existing lineage edges
instead of recording self-cycles.

Candidate and parent changes must be disjoint by exact spelling, NFC/casefold
and directory ancestry. Changes to `.gitignore`, `.gitattributes`, `.gitmodules`,
symlinks or gitlinks refuse. Each candidate preimage must remain byte- and
mode-identical. A scratch parent index rebuilds the combined tree; entry
substitution and patch/path equivalence must prove that exact tree. No merge or
same-file hunk resolution is attempted.

Parent write and acceptance permissions still apply. Confined checks run again
on the combined tree, then destination revalidation and apply use the snapshot
captured for this integration. A parent change during checks still refuses;
cancellation settles the checker and records uncertainty. Candidate provenance
and the worker repository remain unchanged by rebasing, preserving retirement's
original candidate-tree proof. Receipts and events carry successful rebase tree
IDs, paths and drift count; refusals retain `integration.stale_base` with a
`rebase.reason`. Local detached repositories and permission screening remain
guardrails, not a sandbox boundary.

## 2026-11-16 — Editing-worker fan-out is measured with a deterministic fixture (#384)

The development script `python scripts/measure_editing_fanout.py` measures four
disjoint and four overlapping scripted edits as sequential fresh-base N=1
batches and one N=4 batch. It records outcomes, wall time, shared SpendGate
settlement, integration wait and stale-base discarded work without constructing
a provider client.
Docker check dispatch and current-process start identity are fixture substitutes;
native child ownership, Git snapshots, permissions and integration stay real.
The harness lives outside the shipped package and must run in a dedicated
process. Never import it into a process doing real agent work: Docker dispatch,
process identity and lease/recovery/session/settings environment overrides are
process-wide. Runtime code is unchanged. The initial whole-parent-base rule
admitted four sequential integrations but only one sibling from a shared base.
The delivered disjoint-sibling rebase (#475) supersedes that rule and the fixture
now records rebased integrations as well as stale-base refusals.
The published numbers are deterministic contract evidence with scripted delays,
not latency or quality claims. Model-driven fan-out is now opt-in through trusted
Python configuration (#471); non-local backends remain open.
See `docs/evaluation/index.md` for results and measurement boundaries.

## 2026-11-16 — Spend gate is projected in session views (#363)

The shared read model projects only the persisted native run-tree spend checkpoint
and resume inheritance. CLI inspection and dashboard Sessions/Usage show selected
caps, scope, settled/reserved tokens and uncertainty counters without rebuilding
accounting or changing the existing usage/cost fields. Unknown cost remains
`unknown`; known settled dollars are a labelled lower bound, including when
outstanding reservations or contradictory counters or inheritance indicate
unknown cost. Legacy sessions
have no spend block (`null`); malformed snapshots are explicitly `unreadable`.
Older checkpoints retain the gate's compatibility rule: core spend totals are
required, while absent later counters default to zero. Present counters must
still be non-negative integers, excluding booleans.
The usage page keeps recent session snapshots separate from rolling ledger totals:
resumed trees overlap and cannot be summed. This projection neither admits calls
nor changes the gate's reported-spend dollar-stop semantics.

## 2026-11-16 — SDK-only opt-in labelled child live deltas (#389)

`subagent_deltas=True` requires an SDK `on_delta` consumer. The default remains
parent only: existing callers joining text deltas must not mix child output into
the parent answer. `AgentConfig.stream_subagent_deltas` enables forwarding on
constructed runners via `parent_delta_consumer`; supplied runners keep their
policy. Child config copies enable nested forwarding. Labels carry child session
id (editing-worker candidate id), resolved profile and depth. Existing labels
survive nesting; labelled discard applies only to that source. Concurrent workers
interleave by scheduling with per-source order preserved.

Three hazards require explicit opt-in and defensive UI filtering: SDK text
joiners would otherwise mix answers; dashboard child events live in sibling
stores, leaving the parent event cursor unchanged and allowing previews to merge;
terminal previews would survive between child calls and collide with child
approval prompts. Both UI consumers ignore labelled deltas before mutating state
or stopping a spinner. Consumers observe only; child context, messages and
separate event logs remain owned by the child. Raising consumers detach per call
through the existing forwarder and record errors in the child log.

Follow-ups: terminal child status line, dashboard child previews, and explicit
consult/collection child support. Terminal/dashboard previews are addressed by
the 2026-11-17 decision below.

## 2026-11-16 — Interrupted streams retain reported usage as a lower bound (#389)

Streaming cancellation carries accumulated usage and copied attempt provenance
on the original `CancelledError`; the last attempt is interrupted, never rejected.
Cancellation during fallback retains the failed stream's usage and appends an
unreported interrupted attempt. Cancellation still never replays a turn or
dispatches its fragments. The loop synchronously records `model_call_failed`
with `outcome: interrupted` and live coverage before existing spend settlement.

Interrupted usage is a lower bound: charge max(reported, estimate), retaining
known dollars while always counting unknown cost and interrupted provenance.
For #462, reported tokens are summed per attempt and missing-attempt estimates
are included before applying the reservation floor. This avoids double counting
the reservation or per-call unknown-cost and estimated-token counters, while
never reducing the existing per-attempt charge. Event and ledger usage remain
the reported values, separate from the gate's conservative estimate; interrupted
usage is recorded as a lower bound with unknown cost/completion fields in ledgers
and metrics.

Calls without reported stream usage or attempt provenance keep propagating
without a model-call event; the gate still charges their reservation estimate.
Auxiliary-call streaming is intentionally excluded; child-call streaming is
deferred until #464. Non-streaming cancellation behavior is unchanged.

## 2026-11-16 — Bounded concurrent editing workers with exclusive integration (#384)

`LocalEditingWorkers` accepts integer `max_concurrent` from 1 through 8, defaulting
to one. Run slots are reserved without an intervening await after authorization.
After recovery settles, only this instance's currently live candidate IDs with
`admitted`/`running` receipts are exempt from uncertainty checks. Uncertain
siblings, foreign service instances and exited runs with stale running receipts
remain blocking. Integration stays exclusive with runs and other integrations;
the stale-base check prevents a sibling from overwriting an integrated candidate.
The later disjoint-sibling rebase decision (#475) permits checked integration over
this service's own recorded lineage; overlapping edits still refuse.
With the default limit of one, a second run or integration during a live run
returns `worker.busy`, replacing the previous `worker.uncertain` once a running
receipt was published.
A sibling can remain exempt briefly during quarantine, after `stop_heartbeat`
and before `_record("uncertain")`; subsequent integration is blocked, so no
candidate reaches the parent through that window.

`SubagentRunner.run_editing_workers` preflights the whole batch, charges the shared
launch budget once per request and runs a TaskGroup with ordered results.
Exceptions propagate as BaseExceptionGroup and cancel siblings; cancellation or
crash quarantines each live child independently, retaining uncertain ownership.
Each worker retains its own capacity holder, lease identity and heartbeat. The
native ceiling is the configured value or the service limit, with the parent's
native slot counted. Capacity-full admission keeps the existing settled refusal.
The root SpendGate and DelegationBudget are shared unchanged.

Children inherit the parent's approval handler and relocated permissions;
screening workspace state is a context variable. Shared broker serialization and
worker attribution are now delivered (#476), and model-driven fan-out is opt-in
through trusted Python configuration (#471). Non-local backends remain open.
This supersedes earlier #384 concurrency deferrals without changing ordinary subagent/tool dispatch,
workspace guardrail claims or restart integration policy.

## 2026-11-16 — Failed attempts inside completed calls are charged (#363)

This extends the earlier whole-call failure policy to calls that report any
usage or complete successfully, including retries and stream fallback. Shared
accounting sums `usage_tokens()` per attempt, so a partial report without
`total_tokens` cannot disappear behind a later attempt's total.

A failed attempt with no numeric non-boolean token field or `cost_usd`, and
without `rejected: true`, adds the largest positive reported prompt size in
the call, otherwise the reservation estimate; a successful attempt without usage
is estimated the same way. Retries repeat the same request,
so measured input size is preferable to charging the full output reservation
again; zero would hide unknown spend. This is a lower bound: unreported output
generated by failed streams is not estimated. Reported usage and definite
rejection handling are unchanged, with no extra estimate for either.

The new `unreported_failed_attempts` counter counts these attempts and survives
checkpoints and resume inheritance. Each affected call increments
`estimated_token_calls` and `cost_unknown_calls` once, merging unknown cost
with partial pricing without marking the model unpriced solely for missing
attempt usage. A raised call with no tokens or cost keeps the existing
whole-call estimate or rejection branch and receives no per-attempt extras.

Under a dollar-only cap a retried transient failure now stops further calls;
use `--max-run-tokens` to bound continued work. Provider usage, attempt
provenance, event and ledger payloads remain reported values; only spend-gate
settlement changes. ACP spend and identifying pre-send refusals remain outside
this slice.

## 2026-11-16 — Compaction keeps fork-inherited provenance (#370)

This supersedes #461's residual statement that compaction summaries remain
unmarked and rely on the state-card notice. Summarizing and microcompact
condensers split inherited history from current inputs. Derived inherited
summaries carry stale source provenance and `derived_from: compaction_summary`;
multiple sources are sorted, and invalid markers retain unknown provenance.
The completion judge excludes these summaries and reports their count. A later
fork names its immediate source, accumulates earlier singular and plural source
IDs in sorted `source_session_ids`, and preserves `derived_from`; source notices
include every recorded source.

Keeping separate summaries preserves useful history without laundering it into
current evidence or unnecessarily marking current work stale. Microcompact's
running notes are separate for inherited and current segments. The inherited
summary call covers only messages the rebuild drops, excluding system, task
and recent-window messages. When those inputs are only previous inherited
summaries, carry the original objects forward without model calls. Histories
without inherited inputs retain their existing summary behavior, including the
current-summary header and attached archive pointer after an empty model response.
An empty current summary is omitted only when there are no current inputs.

Archive pointers attach to a newly created untagged USER summary, falling back
to insertion after the task, and report inherited counts and source sessions.
Remaining residual: agent-initiated `buffer_grep`/`buffer_slice` reads of archived
inherited text are fresh observations of historical text; the pointer warns,
but those tool results are not tagged in this slice. Provider payloads, source
bytes and digests are unchanged.

## 2026-11-16 — Cancelled and unknown-outcome calls are charged their estimate (#363)

This supersedes the 2026-11-06 spend policy's transport-error wording and
#457's exclusion of cancelled or failed calls without usage. Both main-loop
and auxiliary calls classify failures through shared model accounting. Reported
usage remains authoritative, including usage carried by an exception.

For a failed call with no tokens or cost, definite rejections
(`ContextOverflowError`, or integer non-boolean HTTP status 400–499 except 408)
release the reservation and increment only `failed_without_usage`, preserving
overflow recovery under a dollar-only cap. A retried call is a rejection only
if every failed attempt was a definite rejection; a stream that delivered content
before a 4xx is not a definite rejection; an earlier failed attempt
without an explicit rejection marker remains an unknown outcome.
Interruptions (a `BaseException` outside `Exception`, including cancellation
and KeyboardInterrupt) charge the
reservation's token estimate and increment `estimated_token_calls`,
`cost_unknown_calls` and `interrupted_calls`, matching crash recovery. Other
exceptions charge the same estimate with unknown cost and increment
`unknown_outcome_calls` instead of `interrupted_calls`. Unclassified failures
default to that conservative charge. Settlement still checkpoints; snapshots
and resume inheritance retain unknown-outcome provenance.

We cannot reliably identify calls that were never sent (cancellation while
waiting for a governor slot or connection refusal), so overcharging their
estimate is accepted. Unknown cost never becomes a priced zero. Under a
dollar-only cap, one unknown-outcome failure stops further calls; use
`--max-run-tokens` to bound continued work. Dollar caps remain reported-spend
stops, not prepaid maxima or exact billing. Failed attempts without usage inside
a call that later succeeds (stream fallback or retried 5xx) remain outside this
slice, as does ACP spend enforcement.

## 2026-11-16 — Capacity-refused editing admissions settle without quarantine (#384)

`LocalEditingWorkers` settles `CapacityUnavailable` as
`worker.capacity_unavailable` only after real capacity and lease store reads
prove no slot for the worker and no holder of its workspace, and `lexists`
confirms the workspace is absent. Acquisition precedes heartbeat, repository
creation and child execution, so this receipt records `ownership: never_acquired`,
settled cleanup and child settlement without stopping a heartbeat.

Unreadable proof, retained ownership, storage errors, lease conflicts and
rollback failures retain the existing quarantine path. The refusal marks
`repository_state: removed` with `retired_ns`; a later cleanup run prunes its
receipt directory before bounded inventory, while the `editing_worker` event
retains the audit record. Quarantine never carries removed state and pruning
skips uncertain receipts. Concurrent fan-out and non-local backends remain
deferred; this does not change capacity ceilings or descendant-cleanup proofs.

## 2026-11-16 — Fork-inherited history is not completion evidence (#370)

Retained fork messages carry stale provenance naming their immediate source, preserved through checkpoints and resume.
The completion judge excludes marked messages and reports their count and sources; current-environment command evidence is unchanged.
Source bytes/digests and provider payloads are unchanged. Compaction summaries remain unmarked; the state-card staleness notice remains their guard.

## 2026-11-16 — Spend checkpoints survive a crash (#363)

The root runner initializes the shared gate's session checkpoint after resume
inheritance and persists every reservation under the admission lock before
sending a request. A failed checkpoint write refuses admission with cause
`checkpoint` and rolls back the in-memory reservation; settlement write failures
warn and leave the prior durable reservation intact. Children retain the
asker's sink. The final segment snapshot remains in place.

Resume charges outstanding reservations at their token estimate, records
interrupted calls and unknown cost, and carries interrupted provenance through
later resumes. Unknown cost never becomes zero; dollar-only admission refuses
interrupted calls whose price cannot be established. This is estimated token
charging, not exact provider billing. Legacy missing snapshots retain the
existing unknown-prior-spend behavior; reconstructing them and charging
cancelled or failed calls without usage remain outside this slice.

## 2026-11-12 — Collection attempts inherit root spend admission (#363)

Collection workers inherit the active native run's spend gate when their child
config is assembled. The child binds its own event store with the same gate;
worker calls, auxiliaries and reasoning fallbacks therefore reserve and settle
against the parent remainder. The collection ledger remains an additional
job-level limit. Standalone collection without an active gate stays compatible.
This supersedes the #405 entry's collection-worker exclusion. With #555 and
#556, the coordinator tracks each attempt's own admissions, including refusals
caught by auxiliary callers. A worker result carrying `spend_limit` or a
refusal in that scope fails the job and skips further attempts. The failure
event records `spend_cause`, and the typed exception ends the parent run with
`spend_limit`. The shared gate still accounts for all callers across the tree.

## 2026-11-12 — Dashboard chat uses the native delta consumer (#389)

Dashboard chat attaches the shared loop consumer. Live state holds only a bounded
assistant text tail, anchored to the last persisted event. New events, discard,
or turn settlement invalidate it; the browser checks that anchor after tailing
to prevent a stale HTTP snapshot duplicating a completed response. Reasoning and
tool fragments are excluded. No transient deltas enter the append-only event log.

Turn admission, accepted chat stop or job-cancel requests, and owner-bound job
settlement clear the retained preview text and cursor. Both cancellation routes
clear matching chat state on the event loop before returning, while `busy` stays
set until settlement. Cancelling a job leaves other chats' previews alone. `busy`
alone never revives an earlier cancelled preview while a subsequent turn waits
for job capacity.

## 2026-11-12 — Context fork preview shares execution validation (#370)

`sessions fork-preview` resolves and binds the source through the bounded
no-follow reader, calls the existing fork preparation owner, and rechecks source
digests before returning metadata. It creates no session or admission and does
not return transcript text. Preview records admission and artifact inheritance
as not checked; it does not build resumed context or inherit artifacts. A later
execution can still refuse those steps after workspace/capacity admission and
must independently revalidate its source. Filesystem/process restoration remains
outside context rewind.

The preview uses the shared project/name selection owner in non-allocating mode:
names, prefixes and latest require an existing key; full IDs retain explicit
selection without one. Missing/malformed identity never creates a key or lock.
Fork preparation validates nested source shapes and the CLI reports typed
identity/record refusal without a traceback. Native launch allocation is unchanged.

Preview snapshot reads, including final digest revalidation, spend the same 8 MiB
allowance as metadata selection. The fork plan retains this read policy for its
recheck; authorized native execution retains complete-source reads. A missing
optional legacy file spends no source bytes. The shared session-list owner
refuses non-string saved timestamps before sorting, preserving missing legacy
timestamps as empty strings instead of inventing an order for malformed evidence.

## 2026-11-16 — Terminal chat attaches the shared live consumer (#389)

Native `garuda chat` passes the existing renderer's `model_delta_consumer` on a
TTY unless `--json` or `--no-stream` is selected. Its session-service lifecycle
and event drain remain the owners; chat does not route through the run runner
or add another renderer/observer. Non-TTY and opted-out chat keep ordinary output.
Dumb/unset terminals retain renderer-level preview suppression.

The thinking status stops before the preview starts and restarts after discard
or response assembly, covering tools and waits for the next model call while
supporting Rich versions that disallow nested Live displays. The thinking context
stops the status on exit. Like `run`, streaming chat skips auxiliary-accounting
`model_response` content (`accounting == "auxiliary"`); `--no-stream` chat still
prints it. Events drain before the preview is discarded
on every turn exit, including failure and cancellation. Reasoning and tool
argument fragments never enter the preview. Assembly, fallback, tool dispatch,
permissions and usage remain owned by the loop. Chat keeps its existing
model-response and final done-panel copies; removing that duplication is a
separate follow-up. Auxiliary/child calls and ACP/web streaming are outside this
slice.

## 2026-11-12 — Interrupted editing workers close environment services (#384)

The editing service closes its child environment on every exit from the child
run, retaining original interruption identity if cleanup fails unless cancellation
arrives during close, in which case cancellation takes precedence. Close tasks
are shielded and settled through repeated cancellation. All close failures
record a fixed `environment_close: failed` receipt/event marker without exception
details, including after normal returns, during cancellation, and when the
interrupt becomes a refusal. Cancellation retains any close-failure cause.
Closing environment-owned
services does not establish descendant settlement: uncertain repositories,
leases and capacity remain quarantined under the existing recovery owner.

## 2026-10-29 — Artifact completeness is one authorized read projection (#361)

- `core/artifact_read_model.py` defines the bounded version-1 descriptor for
  existing artifact owners. It separates source completeness from rendered-view
  omission and current availability/integrity, and labels size/digest provenance
  as recorded, observed or unknown.
- Buffer payloads keep their supported `.txt` paths and 14-day best-effort
  retention default. New descriptors live in sibling `buffer-records/`, so
  owner-confirmed pruning and unexplained loss stay visible. Legacy payloads are
  readable with unknown historical completeness/producer facts.
- Bash/backend clipping, background tails and capture publication failure pass
  an allowlisted descriptor through tool events, messages and resume. Context
  archives inherit upstream incompleteness. Typed child references bind the same
  descriptor while older version-1 references remain supported.
- Session CLI/API/dashboard and failure evidence consume the selected session's
  projection. A reference never grants session/project access. The projection
  does no repair, replay, process/provider/Git probe or workspace read.
  A validated accepted-child publication failure adapts to a bounded unavailable
  capture attempt with unknown payload size/digest and its original producer.
  Live delivery and persisted inspection use the same adapter, including legacy
  envelopes without capture metadata. Stable envelope-derived evidence identity
  supports deduplication and event-only inheritance, never payload retrieval.
  The runner snapshots validated child envelopes before post-tool hooks in each
  delivery path. Hooks may change bounded summary rendering, never the original
  accepted output, delivery, schema or producer identity; canonical envelope
  changes refuse delivery. Absent byte-owner captures cannot become hook-minted
  authoritative captures. Flow detail and consult discovery share bounded,
  selected-session receipt loading and nested shape validation. Invalid receipts
  skip locally, retaining valid siblings and independent buffers/causes with
  explicit unknown receipt coverage. Journal evidence remains a separate field,
  and receipt coverage does not attest integrity, approval or verification.
  Native resume resolves through the retained no-follow metadata reader before
  choosing its workspace or acquiring its lease. Existing project/name owners
  keep full-id, name, prefix and latest semantics; scoped selection rechecks
  selected metadata identity/project and refuses exhausted metadata allowances.
  The selected source reader also supplies workspace selection, so a second raw
  lookup cannot replace the authorized source. Startup refusal closes that scope.
  Native resume retains the selected source/store directory binding from selection
  through recovery, replay, discovery and copying. Recovery reads metadata, events
  and checkpoints through that retained reader; signals and metadata mutations
  keep their existing owners. Cancellation settles the off-loop recovery worker
  before closing source descriptors or releasing its workspace lease.
  The byte owner receives that binding
  through its source-directory protocol instead of reopening a source path.
  Changed regular directories refuse before replacement payload reads, including
  after discovery; issuing descriptor scopes close on success or startup refusal.
- Flow descriptors are additive. `flows/artifacts.py` remains the byte owner and
  continues to refuse forged, symlinked, missing and workspace-stale inputs.
- Metadata and failed reads borrow the caller's no-follow source allowance. The
  bounded reader retains the initial store/session directory identities, including
  across cached metadata calls. Projection holds no-follow directory descriptors
  through discovery, reads and final binding validation; changed regular directory
  bindings refuse before replacement bytes are read. Descriptor scopes close on
  success and failure. The reserved final failure-metadata check spends its
  allowance through that same authorized reader.
  The failure reader reserves its final metadata revalidation from that same ceiling
  before optional reads, using the initially observed size plus the bounded
  growth-detection chunk. Artifact exhaustion cannot discard retained causes;
  changed or grown metadata still refuses, and source budgets do not expand.
  The verified-payload ceiling is shared across owners; exhausted evidence stays
  unverified, and incomplete omission counts are labelled lower bounds.
  Public descriptor metadata withholds unsafe identities independently of payload
  redaction. Descriptor validation precedes payload replacement, preserving prior
  captures on refusal. Long provider keys retain lookup via canonical aliases.
  Flow inputs and granted read views share the byte owner's integrity validator.
  Output shaping owns exact Unicode view-omission counts. Later archives carry
  irreversible inline view loss as source loss. Persisted child handoffs are
  validated before their retained buffer descriptors are rechecked. Verification
  attempts, including failed reads, share the payload ceiling; uninspected records
  contribute unknown coverage rather than invented artifact counts. Cached tool
  delivery retains only validated capture metadata and rebinds inline digests to
  its delivered text. Malformed owner records and clipped staging enumeration
  remain explicit uncertainty. Strict record readers bound JSON nesting before
  downstream metadata validation. Archive pointers retain their descriptors on
  both summary and drop-only paths, preserving capture loss across later
  compaction and owner-record loss. Nullable version-1 descriptor fields remain
  required keys; rejected persisted contracts produce unknown coverage. Supplied
  invalid capture facts remain unknown through compaction rather than becoming
  complete. Persisted contract failures are isolated per record, retaining valid
  sibling evidence after malformed child records or JSONL lines. Existing-buffer
  pruning validates descriptor identity against the current owner and pointer.
  Required event payload containers stay distinct from absent optional metadata.
  Flow omissions count only identities admitted by the shared reference reader,
  including when projection slots are already full. Persisted inline availability
  is revalidated against its retained content; failed attempts remain unavailable,
  and transcript metadata cannot attest another storage owner's payloads. Summary,
  inline, buffer and flow verification borrow one aggregate payload allowance.
  Resume reconciliation preserves a copied owner sidecar's confirmed pruning
  against older transcript availability. Exact sibling reconciliation after clipped
  discovery does the same before applying verification limits; compatibility checks
  still reject conflicting commitments. Unconfirmed loss cannot acquire pruning.
  Exhausted verification does not erase owner-confirmed retention pruning;
  unconfirmed missing payloads do not acquire that pruning claim.
  Validated legacy version-1 typed child references are adapted through the shared
  child owner even without a nested descriptor. Their recorded size/digest and
  parent/producer binding survive inspection and authorized inheritance; missing
  capture/omission/redaction/retention facts stay unknown. The read adapter never
  rehashes changed bytes into replacement historical commitments.
  Inline child-envelope validation reserves serialized bytes through its existing
  owner before hashing; rejected digests and duplicate message/event checks spend
  that same allowance before buffer/flow verification receives the remainder.
  Compaction publication failures retain failed/unavailable capture metadata on
  surviving messages; disabled-owner pruning preserves valid capture facts and
  explicit uncertainty for legacy output. Discarded inline bytes retain their
  source commitments but become unavailable with unknown integrity and cumulative
  view loss, rather than being mistaken for corruption of retained bytes.
  Valid inline/failed capture owners take precedence over buffer-looking output.
  Exact character frames and receipt-error bypasses publish inline capture facts
  before returning their unchanged delivery. Sequential and parallel delivery
  snapshot exact frame/error content, status and contracts before hooks, refusing
  changed offsets, hashes or bytes and checking the live output ceiling afterward.
  Hook-computed replacement hashes cannot establish delivery authority.
  This ensures owner-aware collection grants
  cannot treat embedded buffer-looking text as legacy reference authority.
  The shared timed-delivery path annotates previously unannotated error results
  before hooks and persistence, including synthesized lookup/argument/exception
  feedback. It keeps those errors inline and bounded, with unknown earlier
  capture/loss facts instead of minting legacy buffer authority from their text.
  Screening refusals and native parse feedback share that error-message owner;
  they receive the same inline contract before entering the context. Permission
  decisions and before-hook refusals remain with their existing enforcers.
  Unknown buffer bindings downgrade availability and rendered retrieval claims,
  while validated historical completeness and omission counts survive. These
  facts grant no authority to another session or payload.
  Flow adaptation requires a mapping with a list of distinct nonempty step IDs;
  invalid declarations leave flow coverage unknown while independently collected
  artifacts and retained failure causes remain available to their readers.
  The shared flow view and artifact adapter use that same declaration validator;
  declaration coverage makes no receipt-verification claim. Invalid summary
  runtime identities are withheld with local field coverage instead of discarding
  independent owners. Unsafe record paths have a typed refusal distinct from
  missing legacy records; buffer reads and inspection cannot turn that refusal
  into uncommitted legacy payload access, including with retained metadata.
  Directory enumeration never authorizes a legacy downgrade: every candidate
  payload's exact sibling sidecar is checked through the same bounded reader.
  Unknown check coverage grants no payload access; discovered records retain
  their commitments, and skipped verification preserves confirmed pruning facts.
  Reconciliation precedes dictionary replacement and inheritance acceptance.
  Compatible unknown fields do not erase known producer, size or digest
  commitments. Retained-record deduplication and buffer adaptation carry those
  commitments forward; only authorized resume writes merged commitments into
  a compatible destination sidecar, leaving the source unchanged. Read-side
  projection never repairs a sidecar or rehashes changed bytes into commitments.
  Conflicting retained/stored known identity, producer or byte commitments cannot
  become a newly verified reference; inspection preserves the retained facts with
  failed integrity and migration refuses conflicting present sidecars.
  Pruning leaves buffer retention explicitly unverified even for matching ids;
  payload checks remain with inspection/retrieval owners. Missing inheritance on
  a resumed source is shared-reader uncertainty, so later resumes retain the gap
  and require commitments for every migrated payload before prompting.
  Canonical payload stems select exact sibling records, whose original references
  are validated against the payload name; raw-id hashing is never repeated.
  Background capture owns a pipe-draining monitor and atomically published EOF
  receipt. Task polling requires that receipt plus process-group settlement before
  claiming complete capture or removing its writer state. Missing/invalid receipts
  and unknown settlement remain incomplete; this is not process confinement.
  Background receipts bind the log's identity, size, timestamps and digest.
  Bounded polling reads one stable no-follow regular-file snapshot and refuses
  replaced/unsafe logs before retiring writer state. Both launch paths create
  private logs and publish receipts through held directory descriptors.
  Buffer publication validates both storage directories before replacing either
  member; backups, rollback and migration copies remain anchored to the same
  no-follow descriptors and recheck path bindings before claiming availability.
  A rollback that cannot restore an original retains its backup instead of
  deleting the last copy; that capture attempt still fails without availability.
  Brief handoff rendering and collection grants share selected-storage,
  capture-owner-aware reference discovery. Known inline/failed/foreign facts and
  malformed child contracts cannot grant literal buffer-looking text; legacy
  unknown bindings retain their compatibility path. Collection's scoped view
  still checks current owner availability before access.
  Background launch acknowledgements bind the original opened directory/file
  identities in both local and portable paths. Every poll validates those bindings
  before exposing bytes, independent of completion receipts; unbound task records
  never infer authority from the current filesystem occupant. Rejected or null
  capture descriptors cannot fall back to text-derived grants. Legacy text
  compatibility requires absence of a capture contract.
  Typed child pruning delegates prose removal to the existing bounded handoff
  renderer and retains its canonical envelope; resume's original canonical and
  parent/producer/nonce/digest gates are not relaxed to accept replacement stubs.
  Sequential and parallel hooks compare against independent capture snapshots;
  arbitrary rendering changes make additional view loss unknown. Invalid supplied
  source facts are distinct from absent optional facts and cannot publish complete
  capture claims.

- Native resume is the authorized migration boundary. After source resolution
  and native recovery, `session_artifact_resume.py` delegates byte/record copies
  to the existing buffer owner and metadata publication to SessionStore. Storage
  identities rebind to the new session; producer lineage, recorded size/digests
  and failed/pruned facts do not improve. A bounded `artifact-inheritance.json`
  preserves event-only capture facts without replaying tool events or deriving
  read authority from its source id. Inline facts without retained text remain
  unavailable. Typed referenced child handoffs rebind the authorized parent's
  storage while preserving producer, nonce, digest and canonical JSON gates.
  Migration rejects malformed records and symlinked inputs, and never rewrites
  the original session. The read projection does not perform this migration.

## 2026-10-28 — Failure evidence is a bounded read projection (#360)

- ACP and native execution failures retain an allowlisted causal envelope at
  their existing owners. Remote JSON-RPC errors remain catch-compatible with
  protocol errors but carry their remote code separately; malformed framing,
  permission denial, confirmed quota refusal, invalid review and cleanup
  uncertainty keep distinct codes and phases.
- `core/failure_evidence.py` is the shared CLI, JSON-RPC and dashboard reader.
  It uses descriptor-bound session reads, validates linked flow children and
  project identity, labels absent/clipped/withheld fields, and never fills
  missing historical payloads from counts or current configuration.
- Diagnostic preview and export are read-only and grant no launch, replay,
  provider, Git, process or workspace authority. Explicit capture binds a
  selected category set to the preview digest and publishes only an expiring,
  owner-private sanitized snapshot. Raw transcripts, reasoning, credentials,
  protocol frames and arbitrary configuration values are outside the schema.
- The read budget is shared across linked sessions and all selected sources.
  Capture serializes revalidation/retention/publication under a directory lock
  and uses verified no-follow descriptors rather than reopening session paths.
  Failed ACP cleanup retains process ownership until actual exit is proved.
- Diagnostic selection also bounds `latest`/prefix resolution. Exported session
  references and source labels are redacted; captures retain an opaque session
  reference digest so redaction does not weaken their binding.
- Confirmation commits the store/session directory reference, selected categories
  and exact preview JSON together. Causal identity fields preserve their original
  withholding/clipping states rather than converting bounded text into exact IDs.
- Sparse native failed outcomes are observations, not synthesized explanations.
  Runtime and workspace references retain per-field coverage. Reasoning-marked
  support subtrees are withheld in full, and JSON reads reject numeric overflow.
  Capture bounds directory enumeration and reconciles abandoned private staging
  files under its existing lock before publishing another snapshot.
- The shared permission response owner retains effective denials for SDK and
  handler callers alike. Response ID types are validated before pending lookup,
  so Python boolean/float key aliases cannot become reported remote errors.
  Execution references preserve the writer's clipping/withholding provenance.

## 2026-10-21 — Shell parsing uncertainty uses approval without weakening refusals

Smart command and operand screening checks both original text and a form with
backslash-newline continuations joined. Original text retains literal quoted
operands and declared policy matches; joined text exposes split executable names,
flags and paths. Incomplete tokenization requires approval even with an allow
prefix. Completed tokens and individual lines still detect root removal before
approval, including commands surrounding heredocs. This remains a conservative
guardrail rather than a shell parser or confinement boundary.

Read-only screening refuses tree's recursive HTML output as a write operation.
Stateless local execution settles readers even when signalling fails and keeps
the original cancellation, with any cleanup failure retained as its cause.

## 2026-10-21 — Admission, result validity and cleanup have separate decisions

- Read-only command screening checks complete argument forms, environment
  overrides and executable selection. A command's working directory is also
  subject to path rules and is quoted literally in persistent shells. Stateless
  local cancellation retains launch ownership through process-group and pipe cleanup.
- Required reviewer independence is checked after fallback selection and before
  prompting, then checked again using the completed receipt and consult records.
  Missing launch identity remains a refusal, including for native reviewers.
- Configuration drift rejects an owned role's result. A complete bound result
  and proved descendant closure still release capacity after separately owned
  container cleanup. Missing result or closure evidence retains quarantine.
- Flows with no effective checks do not construct a bounded check request.
  Invalid or oversized actual check requests receive a typed flow refusal.
- Root `config/` is local private server state and is excluded from Git. This
  does not change the tracked Python configuration package under `garuda/config/`.

## 2026-10-21 — Review identities and source lifetimes follow actual execution

- Required review independence uses the terminal attempt's recorded role plan,
  including its selected fallback. Missing reviewer identity refuses approval;
  an explicit waiver still records the actual independence decision.
- Starter compilation retains all parsed source facts for validation under the
  parent lease before the first step, and separately retains configuration
  facts for role preparation, closure and acceptance authority. Editable task
  files may change during execution and be consumed by later steps. A file
  used as configuration remains immutable even when named as a task source.

## 2026-10-17 — Background starters belong to their detached queue worker (#337)

- V2 intents bind the reserved parent UUID to the existing queue's canonical
  scope, harness and launch digest before enqueue. Strict session metadata and
  a bounded private launch capsule retain the same operation binding. Only the
  first request dispatches; duplicates, lost responses and restarted servers
  read evidence without recompiling, enqueueing or spawning.
- The v2 intent stays `launch-authorized`: it records authorization, while the
  worker/session/queue/closure records project progress independently of server
  liveness. Missing/conflicting evidence remains uncertain. Queue release in
  progress is not a terminal outcome or a replay grant.
- The worker waits without a workspace lease, validates the saved plan/sources,
  and adopts only its retained live queue ticket. A single-use queue loan lends
  its activated capacity to the genuine issued role child. The queue owner
  releases after child closure and parent workspace release; ambiguous cleanup
  retains ownership. Other-harness fallbacks take separate capacity.
- Background children use the existing durable approval channel and broker;
  requests survive dashboard shutdown and retain their ceiling, expiry, nonce,
  audit and delivery checks. Existing Stop verifies the actual worker identity.
  Queued cancellation records successful removal before dispatch.
- This supersedes the intermediate open-status notes below. Linux Google Chrome
  checks now exercise native role approvals/asks, ACP worktree/background starts
  and duplicate projection through the real forms.

## 2026-10-17 — Dashboard fallback decisions own their probes (#337)

- Compilation captures every fallback candidate and its profile source facts.
  Admission checks every effective permission and confinement requirement,
  rather than granting the selected candidate wider authority later.
- A Linux-owned probe worker bounds version/login output and limit replies,
  preserves documented skip reasons, and closes detached probe descendants
  before publishing selection. The role child consumes that discovered runtime
  without a second probe. Image-only readonly availability/auth remain unknown
  until owned confinement; host absence never proves an image CLI is missing.
- The parent records probe intent, actual cleanup and decision before prompting;
  cancellation records closure without a prompt. Admitted source facts remain
  bound through role preparation, so changes during a probe cannot grant a run.

## 2026-10-17 — Owned readonly ACP includes daemon resource closure (#337)

- The role parent owns both confinement preflight and execution containers.
  Private resource intents precede daemon creation; nonce labels and exact IDs
  distinguish owned resources from foreign collisions. Supervised Docker CLI
  calls verify absence independently of child process closure. Closure records
  publish before lease/capacity release; missing or changed records, unavailable
  APIs and unproved removal retain quarantine. Reading these records never
  authorizes restart, replay or foreign cleanup.
- The role worker attaches to an already-created container through the parent's
  pinned Docker executable. Read-only source mounts, non-root execution and
  bounded scratch remain required. No host harness or vendor credentials are
  substituted. Dashboard readiness accepts image-only runtimes; CLI-only
  no-edits behavior remains with its existing owner.

## 2026-10-17 — Dashboard run workspace and read-only lifetime ownership (#337)

- Run parents select worktree/auto isolation before leasing through the shared
  workspace service. Original source authority and selected execution identity
  are distinct; frozen native setup reads the previewed source, then executes
  in the selected checkout. Parent and child retain worktree metadata, with
  cleanup owned by the parent. Selection settles on cancellation before any
  never-admitted worktree is discarded; admitted or ambiguous trees remain.
- Unchecked native ask-role takes an issued read-only parent lease. Child
  control validates the actual readonly prepared configuration and issuance.
  Lifetime snapshots do not authorize acceptance: checked asks and acceptance
  snapshots retain their mutating-only contract. No-edits invalidation still
  withholds answers when concurrent edits change the checkout.
- Background, owned fallback probes, read-only ACP container lifetimes and the
  live Chrome role-start check remain open under #337.

## 2026-10-16 — Dashboard run-kind starts are one owned role-run parent (#316)

- `run-with-role` and `ask-role` browser starts reuse the #315 gateway, intent,
  digest and shutdown rules. `RoleRunService.run_prepared` executes one owned
  parent with exactly one plain role step through the flow engine's parent path,
  so lease, strict publication, source revalidation, no-edits withholding,
  candidate-bound checks and quarantine have one owner. The child receives the
  exact previewed task through the owned native/ACP role executor; the CLI
  `run_task` stack, its terminal approval prompts and `LiveChat` are not used.
- `run_authority` admits only the session-name option. Worktree/auto isolation,
  background, fallback roles, read-only/no-edits ACP and permissions above the
  dashboard ceiling refuse before an intent exists. The parent's mutating lease
  makes dashboard ask-role stricter than the CLI's read-only lease.
- The parent is a flow-engine session (`kind: flow`, `launch_kind: run`, policy
  `owned-flow`); the role child is linked by `flow_step`. Results use the
  existing flow read model.

## 2026-10-16 — Browser flow starts have one durable Linux owner (#315)

- A write-mode Linux dashboard creates one loop-owned flow gateway. Preview adds
  a descriptive server-authority envelope bound to the workspace identity,
  server epoch, operator permission ceiling, exact role/runtime scope, process
  closure and approval capabilities. The browser returns only its digest; the
  protected request and freshly derived server policy remain the authority.
- Start requires a canonical UUIDv4 and exact preview/authority digests. One
  private launch intent is durable before dispatch. Identical retries project
  that operation; changed bindings refuse, and restart or ambiguous interruption
  reconciles existing evidence without replay. An authorized operation becomes
  terminal `refused` only on a known pre-launch refusal (lease conflict,
  capacity, flow stop) with its reserved parent absent; cancellation and unknown
  failures stay `uncertain`. HTTP connection and tab lifetime
  do not own the work. Shutdown stops admission and drains gateway tasks before
  the shared approval/live-run owner closes.
- The gateway recompiles inputs, configuration, selected files and plan artifacts
  before admission. The flow service revalidates those exact captured bytes plus
  admitted roles, runtime catalog, workspace, permission ceiling, owner epoch and
  operation binding under the retained flow lease before its first child. The
  strict `owned-flow` publication policy binds parent, children and terminal
  metadata to that operation.
- Flow-kind starts reuse the existing engine, owned native/ACP role service,
  approval broker, verification phase and session read model. The intent is not a
  queue or progress store. Read-only dashboards, unsupported hosts, parallel
  flows, permission escalation, ACP readonly/no-edits and run-kind starters fail
  closed; run-kind browser starts remain #316. Process ownership is a lifecycle
  boundary, not OS confinement.

## 2026-10-15 — Flow operation identity is durable but not launch authority (#315)

- A private, descriptor-bound launch-intent record uses a canonical UUIDv4,
  immutable request/plan/authority digests, a reserved parent ID and an original
  process owner. Cross-process prepare is idempotent only for the same identity;
  changed identity and stale/illegal transitions refuse. Strict owner-only,
  bounded reads and fsynced publication preserve corruption and ambiguity.
- The intent store does not itself launch, reconcile, approve, or prove cleanup.
  It is not yet wired to an HTTP gateway, so Start remains unavailable.

## 2026-10-14 — New flow admission precedes parent publication (#315 prerequisite)

- The flow engine acquires its own workspace lease before creating a new parent
  session. An occupied workspace creates no parent session, and an existing
  session directory, even without metadata, refuses a new run rather than being
  reused. Resume keeps its separate quarantine check before lease acquisition.
- This does not enable browser Start or prove durable operation identity,
  frozen authority, descendant closure, or the #315 acceptance gate.

## 2026-10-12 — Protected flow metadata shares one strict publication owner (#313)

- Opt-in protected sessions use the existing `meta.json.lock` for every shared
  metadata writer. Missing or replaced locks, policy records or metadata refuse
  publication; no strict operation falls back to unlocked legacy writes.
- A private policy registry outside the per-session directory retains protected
  identity when local markers disappear. An immutable initialization record
  prevents missing metadata from authorizing a second initial publication.
  A durable metadata head binds published bytes and inode; incomplete ordered
  publication requires reconciliation instead of silently rebuilding metadata.
- These records provide cooperative local integrity, not signatures against an
  actor controlling the entire store. Legacy sessions retain their existing
  writer behavior. #313 still owns verified-flow lifecycle wiring, immutable
  verification commitments and public check enablement.

## 2026-10-12 — Owned roles retain parent authority through physical closure (#330)

- Verified execution uses the shared Linux subreaper around the existing native
  and ACP facades. The parent retains its issued mutating capability and child
  capacity until ECHILD; a worker's release request is logical only. Capabilities
  bind their issuing parent epoch and cannot revive after reacquisition.
- Private control requires the actual launched worker PID/start identity and a
  per-operation nonce. JSON snapshots carry resolved values, never a copied lease
  grant, executable object serialization, or vendor OAuth credentials. Parent
  and child/step/attempt/process linkage accompany closure evidence.
- Preparation captures source digests at actual parser reads, including absent
  inputs, project memory and selected skills. Owned checks validate the original
  sources before activation and after closure. The capacity ceiling is resolved
  with that preparation and cannot be reread as a wider policy during activation.
- Shared Setup separates configuration planning from client/tool activation;
  the combined API and live SDK client identity remain compatible. Owned workers
  initially refuse live SDK objects, executable project tools and enabled nested
  collection profiles. ACP read-only/no-edits execution also refuses before
  launch until Docker container lifetime ownership is supported. Unsupported
  hosts and insufficient parent admission fail
  closed. Existing unverified flows remain the default; #313 owns public flow
  checks, cumulative evidence, durable phase admission and strict publication.

## 2026-10-12 — Async acceptance has an owned Linux subtree boundary (#312)

- The internal runner accepts frozen authorized checks and a parent-owned
  candidate/evidence context. It neither acquires a replacement lease nor
  publishes a flow pass. #313 owns complete flow evidence and final publication.
- Prepare a dedicated Linux subreaper, publish bound launch authorization, then
  deliver one command. Bounded output and actual reaping to `ECHILD` precede an
  immutable receipt. pidfds constrain signals to retained identities; missing
  terminal evidence means uncertainty, including supervisor death.
- Fixed Git, source, lease and storage helpers use the same owned process
  boundary so cancellation cannot abandon an untracked writer. Receipt loss or
  ambiguous publication quarantines the original parent; reconciliation never
  launches or signals. Private phase-scoped records bind workspace identity,
  issued lease, authority, effective policy, candidate and evidence digests.
- Linux is the initial supported backend. macOS and Docker checks are unavailable
  through this new API. Existing synchronous acceptance behavior is preserved.
  Process ownership and permission screening are not confinement.

## 2026-10-07 — Starter launch reuses execution owners (#308)

- Start recompiles structured inputs/current sources and configuration before
  admission, compares the approved preview digest, and persists starter metadata
  through authoritative session/flow owners. Shared role setup dispatches native
  and ACP work; background, capacity, worktree, no-edits and acceptance lifecycle
  remain with existing owners. External coding agents remain behind ACP.
- Result reads project bounded selected-session evidence without Git, process,
  model or network probes. Historical artifact validation does not certify the
  current workspace. Partial or unreadable evidence remains unknown; stored
  summaries may be clipped, full plans are not clipped, and withheld output
  remains withheld. Next actions are suggestions requiring explicit invocation.
- Record effective flow review policy before steps begin so user-authored
  waivers remain visible on early failure. Review is distinct from verification;
  P1a flows have no acceptance-check phase. The CLI registers the example command;
  example materialization belongs to the release follow-up (#309).

## 2026-10-07 — Plan handoff preserves approved source scope (#307)

- Full-plan sharing is explicit and same-project in v1, independent of existing
  cross-project brief grants. Select a sequential producer by flow, step and
  attempt, validate its authoritative receipt/journal/child linkage and load
  exactly one plan through the existing typed artifact owner.
- Recorded starter inputs, delivered task and accumulated approved scope carry
  digests. Preserve all prior task fields in a separate escaped source envelope,
  even when new feedback supplies different constraints. Missing legacy inputs
  require explicitly supplied constraints; neither a result read nor a preview
  starts work or grants authority.
- Deliver the full redacted plan, never a reference alone or a shortened body.
  The complete escaped task must fit the approved compiler budget. Recompile
  source/recorded-input digests at execution; #308 owns starter launch invocation
  and persistence of `LaunchPlan.launch_metadata()` on authoritative sessions.

## 2026-10-07 — Starter readiness is configured preflight (#306)

- Library/preview use the pure static Setup configuration projection and the
  compiler's exact resolved context, never full Setup discovery, fallback
  selection, login probes, inference or admission. Actual version/login/offered
  options remain unprobed; cached login conclusions are explicitly historical.
- Reviewer readiness calls the existing review predicate. Primary identities
  are canonical; fallback/consult aliases retain the documented engine gap
  until #310. Exact model-ID semantics, including harness defaults, are unchanged.
- Required collisions need setup. Effective user-authored waivers retain their
  policy and **review not independent** label; a flow without review says
  **no review**. Starters never author a waiver or automatically start a remedy.
- Build and check compiles an explicit choice to the existing coder role-run
  and acceptance-check owner, preserving original approved task constraints.
  Flow verification remains unavailable in P1a; no flow-check argument is added.

## 2026-10-07 — Starter compilation is a read-only data boundary (#305)

- Starter definitions, briefs and example inputs are installed package data,
  with a strict schema separate from `garuda.yaml`; projects customize the
  existing flows and roles, not executable starter definitions.
- The compiler produces bounded labelled task data and an equivalent existing
  command. It never allocates a session/queue row, discovers a runtime, calls a
  model/network, or grants tool/model/network/consult authority. Text fields are
  redacted and escaped; required text is refused rather than silently trimmed.
- File sources name contained repository files and record digests; they are not
  document extraction. Session sources retain the existing user authorization,
  redaction and brief budget. Read-only tag resolution uses an existing project
  key and does not allocate/repair identity or probe Git. Preview treats inherited
  check evidence as not current; the launch owner must recompile/revalidate.
- The public product noun is Starters; internal modules remain `scenarios`.
  This change ships the compiler boundary only, not the starter CLI/dashboard,
  reviewer readiness or plan-artifact/flow-check extensions.

## 2026-10-05 — Setup exposes all existing prompt section metrics (#268)

- Dashboard section metadata includes the static inspector's existing UTF-8
  byte, Unicode character and estimated-token counts; the existing Setup table
  labels all three metrics. The estimator remains `chars/4`. No prompt body is
  added and no second prompt/estimator implementation is introduced.
- Unicode source fixtures and the actual Chrome DOM distinguish bytes from
  characters. This repairs the section-size gap cited in #266; #173's segment
  attribution and complete parent acceptance remain separate work.

## 2026-10-05 — Agent HTTP diagnostics exclude source snippets (#266)

- Setup agent resolution/prompt-inspection errors and the outer inspection
  fallback project a fixed source-free message and registry-validated agent or
  memory code. Legacy warnings use a fixed source-free message. Arbitrary
  exception text/codes and warning source snippets never enter this projection.
- Authorized local list/check/show retain detailed errors and warnings. Secret
  pattern redaction is insufficient for ordinary instruction/memory text.
- Production HTTP regression coverage owns this boundary, replacing the weaker
  private setup-helper exception-message assertion. #173 remains open for
  character counts, per-segment attribution and complete browser acceptance.

## 2026-10-05 — Recovery inspection retains unproved descendant ownership (#264)

- Global/session recovery-facing lease inspections include every retained ordinary
  holder. Parent death and expiry provide no complete descendant-cleanup receipt.
  Inspections remain read-only; historical records and the `now` argument remain
  compatible. Session filtering selects identity, not parent liveness.
- Runtime recovery refuses before session changes; project-key recovery refuses
  before staging/publishing a replacement key. Doctor reports retained stale
  ownership. Refusal no longer recommends waiting out the TTL.
- Explicit issuing-owner release remains supported. This conservative admission
  policy adds no cleanup override or OS confinement. Complete supervised cleanup
  and recovery receipts remain #157/#167 work.

## 2026-10-05 — Borrowed capabilities revalidate issued parent authority (#262)

- `LeaseStore.validate_issued` uses the same complete retained owner/binding
  check as heartbeat/release under the store lock, without renewing or minting
  a lease. It validates existing authority, not unowned inspection.
- Shared guard delegation, capability guard creation and cached borrowed
  acquisition/start/race validate the current parent binding. Revocation and
  quarantine still refuse; ordinary release, missing/disagreeing records,
  unknown owner identity and fork inheritance cannot grant new borrowed work.
- Legitimate borrowing preserves parent lease bytes and releases child capacity
  normally. These checks happen before capability creation/use; already-running
  descendant supervision and cleanup/recovery receipts remain #157/#167 work.
  Ordinary matched capacity-release coordinator authority is unchanged. No
  physical confinement is claimed.

## 2026-10-05 — Lease expiry and parent death do not prove cleanup (#260)

- Ordinary lease records contain no complete descendant-cleanup receipt.
  Acquisition retains them even after parent death and TTL expiry; an expired
  mutating holder continues to block new mutation. Read-only registration
  preserves prior owner bindings instead of erasing expired records.
- Issuing-owner release remains the ordinary removal path. Historical v1/v2
  reads and `stolen_from` fields remain compatible, but new acquisition performs
  no automatic stale takeover. Existing parent-death takeover policies are
  superseded by this retention rule.
- Persisted descendant supervision, inspection-based recovery admission and
  cleanup/recovery receipts remain #157/#167 work. Retention adds no physical
  confinement or proof that arbitrary descendants have stopped.

## 2026-10-05 — Quarantine retains workspace and runtime capacity (#258)

- `WorkspaceLeaseGuard.stop_heartbeat` latches quarantine before stopping
  renewal. Quarantined workspace/capacity ownership survives later `release`
  and finalizer calls; acquisition and delegation through that guard refuse.
- A borrowed child's quarantine also latches the parent and retains the child's
  reservation. Parent quarantine retains borrowed reservations when children
  close, even after capability revocation and in either cleanup order.
- Ordinary completion after reaping still releases normally. There is no guard
  override without supervised cleanup receipts. Parent-death workspace expiry,
  persistent descendant supervision and recovery admission remain #157/#167
  work; this process-local lifecycle guardrail adds no OS confinement.

## 2026-10-05 — Workspace lease mutation needs the issuing owner (#256)

- Acquisition proves the current creator's PID, start identity, process group
  and nonempty epoch before publication. An existing session id refuses
  reacquisition; the owner renews its lease or explicitly delegates it.
- Only the successful issuing LeaseStore instance in the issuing process keeps
  mutation authority, after durable publication. Heartbeat/release compare the
  full retained owner, workspace and mode to exactly one source holder; copied
  epochs, new instances, fork inheritance, tampered bindings and duplicate
  holders refuse without writing. Inspection never creates authority.
- Callers retain the issuing instance for renewal/release. Explicit owner
  release followed by new acquisition retains stale-epoch protection. No new
  recovery/cleanup receipt API is invented here; descendant cleanup and
  quarantine release remain separate #157/#167 work.

## 2026-10-05 — Bind background roles before queue admission (#216)

- Shared agent setup resolves effective garuda.yaml roles and trusted runtime
  references before background session/queue/worker creation. A default role
  becomes an explicit role in the private launch arguments together with its
  original harness reference, preserving role permissions and the alias for downstream capability resolution.
- Admission hashes the serialized launch arguments and effective garuda.yaml
  configuration; workers recompute the binding before identity publication or
  selection. A refusal can retire a still-waiting admission after proving the
  launched worker's identity and matching the original receipt. A changed
  role or alias never selects a new lane for existing work. A pending claim or
  an unprovable launch leaves the queue untouched.
  This is a pre-selection configuration check, not a snapshot of all referenced
  runtime/agent/MCP files or protection against later concurrent configuration edits.
- Dynamic role fallback is refused for background admission until its selected
  runtime decision can be persisted and reused. No probes or model calls occur
  during this static preparation; foreground fallback behavior is unchanged.

## 2026-10-05 — Parent death cannot reclaim ordinary capacity (#216)

- Ordinary reservations can authorize dispatch but version 2 records contain
  no descendant cleanup receipt. Both ordinary callers and queue selection
  retain those reservations after owner death instead of deleting them during
  admission. A matching dead/unknown owner record also cannot grant an ordinary
  activation retry. Parent liveness, TTL and an apparently empty process group
  do not prove that a runtime in another group has stopped.
- Explicit matched release remains a trusted coordinator cleanup assertion.
  This change adds no automatic recovery or fabricated reap evidence; a proved
  recovery/cleanup receipt protocol remains session-kernel and D.2 work.
  Refused admissions preserve capacity bytes and holder identity. Tests use a
  real parent that exits while its separately grouped child continues writing.

## 2026-10-05 — Revoked queue adoption cannot grant dispatch (#216)

- Direct dispatch requires the complete committed process-local ticket as well
  as the claiming instance's retained owner. A release attempt revokes adoption
  before publishing intent; failed publication cannot resurrect activation from
  an old claimant handle, including a release made through another store instance
  or a workspace refusal.
- Ordinary capacity activation rechecks the complete adopted ticket under its
  file lock and again after activation publication, before returning launch
  authority. A ticket captured before release cannot grant authority after
  revocation, including revocation while publication is in flight. A published
  activation with revoked authority retains its protected slot; ambiguity is
  quarantined instead of replayed. The adoption mutex is never held over I/O.

## 2026-10-05 — Background admissions resolve canonical runtime capacity (#216)

- Background launch resolves an explicit runtime reference through the existing
  shared trusted runtime catalog before creating a session, queue record or
  worker. The queue uses the canonical runtime id and its user/harness lane;
  launch arguments retain the original reference for downstream capability
  resolution instead of being rewritten to the canonical id. This resolution runs no discovery probes.
- Before worker identity publication or selection, the worker checks that its
  current reference resolves to the admitted lane, its session matches, and
  serialized launch arguments and the launch receipt match the queued digest.
  Retargeted aliases and changed argument/receipt records refuse without
  rewriting the admission or reserving capacity. Removed admissions start no
  work. This receipt covers serialized arguments; freezing every resolved
  configuration file and proving descendant cleanup remain separate work.

## 2026-10-05 — Dispatch-ready queue bindings name their FIFO scope (#216)

- A fully bound queued session must use the scope formed from its declared user
  and harness. A different label cannot create a second FIFO lane for the same
  user/harness pair. Enqueue checks before storage initialization; ticket creation
  checks again before selection, so preexisting mismatched waiting records cannot
  bypass the admission check. Refusal preserves the source and does not reserve
  capacity or infer replacement bindings.
- Incomplete low-level allocations remain nonactivatable; this check does not
  invent missing session/configuration evidence. The default user remains the
  local uid, and `scope_for()` constructs its corresponding scope. Synthetic
  user scopes must supply their matching user explicitly.

## 2026-10-05 — Journal queue selection separately from activation (#216)

- Queue version 3 records intent before protected shared-capacity reservation
  (capacity version 2), publishes the claim and commits selection before granting
  process-local activation authority. These are ordered durable publications
  across separate files, not one atomic transaction. Release removes the claim
  durably before returning its slot. A durable capacity release fence blocks
  launch threads that captured adoption before invalidation and retains prior
  activation history; ordinary capacity callers cannot release
  or reclaim queue slots, even for confirmed-dead owners.
- Only the successful claiming process with real birth/group identity and full
  frozen bindings may activate. Background workers persist activation before
  invoking the runner, including unlimited harnesses. Recovery never launches:
  dead pre-activation transactions reconcile; activated or ambiguous dispatch
  stays quarantined because worker death alone does not prove descendant cleanup.
  Full launch supervision and cleanup receipts remain D.2 lifecycle work.
- Workspace-refused claims return in original durable sequence, regardless of
  callback completion order. Pending transactions remain visible in pure reads
  and cannot be rebound before recovery. Adoption invalidation matches the full
  ticket under a process-local lock; finishing an old release cannot clear a
  replacement queue's activation authority. Forks clear inherited adoption.
- Empty legacy queues and fully bound, ordered version 2 waiters preserve exact
  private `.v1`/`.v2` archives before upgrade. Version 1 work and version 2 claims
  refuse missing binding/activation evidence. Nonempty capacity version 1 records
  refuse mutation without reservation origin evidence; empty ones archive before
  upgrade. Ambiguous backups remain intact. All publications use owned locked
  directory descriptors; process-death tests do not prove hardware power-loss behavior.

## 2026-10-04 — Legacy queues cannot invent admission bindings (#216)

- Version 1 work stays readable for diagnosis but every mutation refuses: it
  lacks user/session/configuration binding evidence, even for dead owners.
- Only a fully validated empty legacy queue migrates. Its exact source bytes
  are backed up and file/directory-fsynced before v2 publication through the
  locked directory descriptor. Existing backups must be private regular files
  matching the source; partial, unrelated, symlinked and nonregular artifacts
  refuse and remain available. Legacy capacity never widens a shared ceiling.
- Process-interruption tests cover flush/publication boundaries and exact
  retry. They prove process recovery, not hardware power-loss behavior. The
  queue/capacity crash journal remains a separate requirement in issue #216.

## 2026-10-04 — Queue inspection does not initialize or migrate storage (#216)

- Queue construction, `entries()` and `snapshot()` are pure reads. Missing
  roots stay missing; existing permissions, document bytes and inventory stay
  unchanged. Both APIs read the atomic document without taking a writer lock.
- Historical documents are projected in memory for diagnosis. Mutations keep
  their locked private-storage initialization and migration behavior; safe
  legacy migration and the queue/capacity crash journal remain open work.

## 2026-10-04 — Queue mutation requires the complete claimant identity (#216)

- Heartbeat, release and workspace requeue match pid, process start identity,
  process group and epoch against the persisted claim. An implicit mutation
  uses only the instance's retained successful claimant in the same process;
  a new instance or fork cannot derive authority from a shared record.
- Workspace refusal/exception returns only the original owner's slot. If
  another owner replaced the claim, its queue and capacity records stay intact.
- The queue/capacity crash journal, legacy migration and inspection gates in
  #216 remain outstanding.

## 2026-10-04 — Queue enqueue retries preserve the admitted binding (#216)

- Within one queue store, an item id binds one scope, user, harness, session and
  frozen configuration digest, whether waiting or claimed. Exact retries of
  current-version records are read-only and preserve FIFO sequence; conflicts
  refuse under the queue lock. Already duplicated records refuse retries and remain available
  for diagnosis. Cancellation and release retain their existing behavior.
- This repair does not satisfy the outstanding queue/capacity crash journal,
  safe legacy migration, ownership or inspection gates in #216.

## 2026-08-31 — external coding agents are runtimes, not models

Garuda will directly orchestrate ACP-compatible coding agents rather than place one agent loop behind Garuda's `Model` protocol. This prevents conflicting ownership of tools, permissions, retries, context, and session restoration.

## 2026-08-31 — use an ACP-first integration strategy

The first subscription lane uses user-installed, authenticated official CLIs or ACP adapters for Claude Code, Codex, Cursor, OpenCode, Pi, Goose, and compatible agents. Direct transports are later work and require documented, supported public vendor APIs.

## 2026-08-31 — context uses committed durable files and generated handoffs

Architecture, decisions, discoveries, and conventions are committed. Current task and handoff state are generated per session, gitignored, and retained in the Garuda session store. One mutating session owns one workspace; parallel mutation uses separate worktrees.

## 2026-09-16 — dual-model delegation and routing boundaries

- Reasoning and collection are model roles inside `NativeGarudaRuntime`; external harnesses remain `AgentRuntime` implementations, never `Model` transports.
- Collection is controller-requested via explicit delegation, not per-turn automatic routing.
- Initial harness routing may use an optional classifier fallback; mid-run switching is explicit and transactional only.
- Project configuration cannot authorize providers, endpoints, executables, credential sources, or looser ceilings.
- Unknown cost is recorded as unknown, never zero; release claims use total-trajectory paired comparisons.

## 2026-09-29 — paired-trial reports are offline session evidence

- `garuda eval dual-model report` reads only completed native session records;
  it never launches a model, reads provider credentials, or copies raw event
  payloads into its report.
- A report requires an exact representative task assignment, one baseline and
  candidate session per task, and pinned model/price/prompt provenance. Missing
  candidate-call attribution fails release gates rather than being inferred as
  acceptable.
- Existing reports are preserved unless overwrite is explicit. Gate failure is
  recorded in the report; automation opts into a failing exit with
  `--require-passing-gates`.

## 2026-09-22 — stack base scope (#83) and Ubuntu reaping

- PR #83 is accepted explicitly as a kitchen-sink stack base, not as a
  P0.3-only change. Vs `main` it carries ~89 files / ~16k lines (docs-contract
  plus dual-model routing, web dashboard, trajectory/observability, model
  bindings, and core churn) because the stack was cut from an unpublished
  worktree. Reviewers must not sign off on "docs contract" while landing a
  dashboard; the per-PR gates (#84-#118 incremental diffs) remain the review
  units, and a future split cherry-picking only `scripts/check_docs.py`,
  `tests/test_docs_contract.py`, and the docs-contract CI job onto `main`
  stays open as follow-up.
- Ubuntu pinned remains the landing gate. Failures in
  `test_killing_a_task_reaps_its_children_not_just_the_launcher` and
  `test_background_process_is_swept_before_verification` were zombies awaiting
  init reaping (SIGKILLed but listed by `pgrep -f` and `os.kill(pid, 0)`),
  not live leaks. Sweep probes and the `_alive` kernel check now exclude STAT Z.

## 2026-09-17 — AgentRuntime protocol v0.1 (P0.4)

- `garuda/runtime/` owns the generic harness contract: `AgentRuntime` Protocol, `RuntimeCapabilities`, `LifecycleState` with explicit allowed transitions, `RuntimeInfo`, typed `AgentRuntimeError` failures, and the normalized `RuntimeEvent` vocabulary (session/turn correlation, `kind` discriminant).
- The generic contract imports no vendor or ACP types; `RuntimeKind.ACP` is a label. ACP subprocess code belongs behind this boundary, never inside it.
- `FakeRuntime` is the deterministic test double with scripted scenarios; `run_conformance_suite` in `tests/test_runtime_conformance.py` is the lifecycle suite every future adapter must pass.
- Only global configuration authorizes a harness executable; project references name a registered id and may narrow capabilities but never define commands, widen capabilities, or carry secrets. One registry instance per job, never process-global.
- Unified sessions version the meta document (v1): legacy sessions resume unchanged and migrate in memory; the migrated form publishes via the atomic locked meta write, unknown future versions fail actionably, and event cursors never regress.
- `run_agent_task` is a facade over `NativeGarudaRuntime`: all entry points run through the boundary with identical execution (same agent call, same teardown); the bridge owns session/unified records, lifecycle, normalized events, and parked approvals only.
- Runtime switches are transactions: acknowledgement requires the source frozen at the boundary (never merely idle), so two mutating owners cannot exist; pre-ack failure or cancellation returns to exactly one resumable owner with a typed event per move. `execute_handoff` runs the full flow against real runtimes with the session store recording prepared/acknowledged/failed.
- Recovery classifies from persisted records only: resumable sources resume, prepared switches roll back first, identity-matched orphans are reaped and verified dead, ambiguous terminals refuse, and no exit code ever becomes a success claim. It runs on resume only, after the resuming run's lease; indeterminate liveness, identity, or owner state is non-recoverable without operator action.
- Policy routing is deterministic and logged: pins win or fail loudly (including budget and mutation gates), unknown/non-finite costs never read free, duplicates refuse, and the decision/rationale persists on the unified session before the runtime starts.
- Generated context files are versioned Markdown+frontmatter (v1): required task/source_runtime, bounded lists, unknown fields round-trip, unknown versions rejected. Raw transcripts, reasoning, and secrets never belong in them.
- `ContextPackManager` is the sole writer of generated context files: deterministic compile from card/session/git evidence, atomic publish, any other target refused, briefs budgeted with provenance intact. `RunState` syncs at checkpoint and after compaction; resume restores the persisted card first so pack facts survive compaction and restart.
- Pack writes scrub secrets automatically (flagged, never silent) with best-effort pattern redaction over every string/key including nested unknown fields and full PEM blocks, rebuilt from the scrubbed map; oversize bodies, escaping paths, or reasoning markers block. Redaction transforms in-memory pack text only and cannot reach durable docs.
- The ACP v1 wire subset is owned, not vendored: newline-delimited JSON-RPC with numeric protocol version 1, required session workspace/MCP parameters, structured prompt blocks, `sessionUpdate`-keyed updates, permission as an agent-to-client request answered exactly once (never widened to `allow_always`; unadvertised client methods refused), one subprocess per agent in its own process group, minimal child environment with explicit extras, stderr as diagnostics only, and close() that always reaps.
- Execution authority assigns exactly one owner per tool family; strict policies fail closed when the agent cannot honor them, and the map snapshots into session capability records. It records negotiated intent from agent-declared extension fields; it is not an enforcement boundary.
- ACP normalization is per-session and stateful: causal order beats arrival order, partials emit once with no duplicate final, turn completion reopens on new_turn while cancellation/failure terminate, and raw records stay redacted diagnostics.
- One generic AcpRuntime carries every adapter through the shared conformance suite against the fake test server; version mismatches fail at handshake, and cross-process resume stays out until the wire grows the methods for it.
- Approvals flow through one broker: ceilings decide, asks park with timeout and disconnect denial, every outcome persists to the session, and strict gaps refuse before running.
- Discovery probes only what trusted manifests declare (version/auth argv) with a minimal child env: missing tools explain setup, unknown versions display as unknown, login state is never guessed, and users can disable any runtime.
- Vendor adapters ship bare adapter binaries (never npx auto-download): Claude Code and Codex run on the user's own subscription login with credential paths documented as untouchable, login state stays unknown (no login probe ships), and the wire subset limits are written down.
- Shipped adapter manifests are package configuration and join the one trusted runtime catalog; a global `runtimes:` entry with the same id replaces them. Adapter children get only PATH/HOME/LANG, so API-key variables and custom vendor config dirs never reach them and the docs do not advise exporting keys. Adapters take an absolute session root; product launch of ACP harnesses is not wired at this layer and selection refuses loudly.
- Cursor and OpenCode follow the same shape over native subcommands; unavailable ACP paths refuse loudly (never silent fallback) and version mismatches name the upgrade.
- Pi, Goose, and user-configured servers ride the generic path: same wire contract and conformance, but non-builtin commands carry an explicit no-vendor-guarantees warning.
- One runtime-registry builder: `agents/setup.py::build_runtime_catalog()` owns shipped manifests, global overrides, advisory project refs, and disablement; `prepare_runtime_catalog()` and `acp.catalog.shared_registry()` only feed it inputs. `adapter_for_registry` discovers the one resolved manifest and binds its accepted executable.
- Auth UX presents, never performs: login flows are manifest-declared user actions, missing credentials yield guidance, quota is pass-through-or-unknown, vendor policy governs use, and Python code may not name credential stores. The gate is a token-level AST scan of the whole `garuda/` package (string constants and folded `+` chains outside docstrings, secret-store imports such as `keyring`, token-helper identifiers) with a self-test of known bypass shapes; it is a regression tripwire, not proof that no code path can reach a credential.
- CLI runtime controls preview by default and mutate only on explicit flags: handoff needs --confirm, --runtime defaults to native, and every command renders text and JSON diagnostics.
- Dashboard runtime controls are pure read models plus write-gated prepares: the UI renders discovered health, auth guidance, diffs, and recovery reports exactly as returned, with unknown states displayed, never invented.
- SDK and JSON-RPC runtimes default to native with identical behavior; explicit harnesses run ACP turns with wrapped results and held sessions, methods are versioned (runtime/v1), and manifests resolve per request so jobs share no registry state.
- Traces gain lanes, not rewrites: unified segments overlay identity/authority/recovery on the untouched native rebuild, normalized ACP trails persist per session, and exports carry counts only.
- Runtime metrics record per-adapter phases with triage buckets while native accounting stays pinned; support bundles redact every string and tally kinds instead of copying payloads.
- Inbound ACP serving reuses the runtime boundary with per-instance sessions: stdio only, version-checked both directions, unknown methods fail closed, and no listener exists to misconfigure.
- Direct transports need six admission artifacts (https citation, capabilities, double, opt-in test, cost semantics, migration notes); anything private is inadmissible and subscription access stays behind ACP.
- The contract matrix generates scenarios from declared capabilities with skips named, not hidden; interactive and never-answering profiles prove their lifecycle under driven checks instead of the unattended suite; any failure blocks support.
- Live harness checks are gated, capped, and reported: env-selected harnesses only, one trivial prompt in a fixture workspace, exact harness/version/auth/elapsed in the report, and CI spends nothing by never opting in.
- Eval comparisons keep model and harness as separate dimensions with unknown costs never zero-filled, prompts hashed instead of stored, per-cell trial counts, and no vendor claim from thin cells.
- Workspace leases live outside the workspace with heartbeat-TTL liveness: one mutating owner, read-only sharing, audited stale takeover that replaces only the lease file, corrupt leases fail closed, and parallel worktrees isolate by real path.
- Git and the filesystem are the delta truth: baselines fingerprint preexisting dirt separately, diffs clip inline but persist fully, ACP hints are reconciled (never applied), and only read-only git verbs run. Attribution is possible only where the host path is the mutated tree (local, sandbox, tmux, bind-mounted docker); remote is recorded `unsupported_nonlocal`, a non-repo workspace `unsupported_nonrepo`, and unknown kinds fail closed. Every entry point that persists a session goes through `workspace/evidence.py`: it persists the baseline before any prompt or refuses, and its verifier, finish, and close consume that exact record or fail closed; a git failure is an error, never an empty delta. The verifier gates on the record being readable and attaches the delta as evidence; it does not judge delta contents. Resume inherits the resumed session's recorded baseline only when the workspace equals the end state that session's finish recorded (same resolved path, HEAD, status, and dirty-file fingerprints) — commit ancestry alone cannot tell session work from a pull or an interim edit — and otherwise captures fresh with a recorded `baseline_inherit_refused` reason. Interrupted runs record their end state after teardown; opaque dirty paths (submodules, nested repositories) refuse; SDK `Conversation` and `recipe run` carry no baseline yet; the CLI handoff passes `workspace=` and carries the recorded delta.
- Recovery signals only a persisted Garuda-launched process-group leader bound to the session runtime whose recorded start-time/command identity still matches; a recycled PID is retired without a signal. It refuses while a live lease names the session or the recorded owning Garuda process is alive, and audits checkpoint, trail, runtime identity, and ACP authority before any signal. Descendants outside the child's group are out of reach (guardrail, not sandbox). Cancellation audits are append-only evidence, written best-effort without ever blocking the cancel; a failed write surfaces afterwards as a typed error.

## 2026-09-25 — trusted runtime selection is a shared launch gate

- `prepare_runtime_catalog()` is the only CLI/SDK runtime builder. It reads
  manifests and `disabled_runtimes` from the trusted global settings file,
  resolves project aliases only against those manifests, and feeds the same
  disabled set to discovery and selection.
- Runtime settings parsing is fail-closed: a malformed or unreadable global
  file is a configuration error, never an empty set that could reactivate a
  disabled executable. Project `disabled_runtimes` remains recommendation-only
  and disabled built-in stubs stay visible with their policy annotation.
- Project runtime settings fail closed on authority, not on advice: a project
  `command` or capability widening refuses the run, while a malformed
  `disabled_runtimes` or alias entry is ignored with a warning so a repository
  cannot block every run through advisory settings.
- Building the catalog and selecting a runtime execute nothing. Version and
  auth probes run only when a list/inspect caller asks for discovery, with
  stdin closed.
- Before the ACP launch facade was wired, selecting a configured ACP runtime
  refused before any toolkit, workspace, prompt, or process was started; it
  never silently fell back to the native runtime. `garuda run` reports a
  refused selection as a message with exit status 2.
- `chat`, `serve`, the web dashboard, and `recipe run` accept no runtime
  selection and always run the native loop, which cannot be disabled, so they
  do not consult runtime settings.

## 2026-09-25 — ACP adapters speak the public v1 stdio contract

- ACP subprocesses use bounded NDJSON, numeric `protocolVersion: 1`, absolute
  `cwd` plus `mcpServers` in `session/new`, and text content blocks in
  `session/prompt`; Content-Length framing and string prompts are not accepted.
- ACP is bidirectional JSON-RPC. Agent-originated client requests receive a
  controller response or an explicit fail-closed JSON-RPC error; they cannot
  be silently queued as notifications and hang a vendor process.
- Vendor conformance uses a strict v1 fixture that rejects the previous
  private transport and request shapes. Installed vendor smoke remains opt-in
  and creates a session only; it never sends subscription-consuming work.

## 2026-09-25 — ACP launch binds discovery to execution

- The shared ACP adapter factory replaces a manifest's bare command with the
  exact absolute executable a discovery record accepted
  (`adapter_for_discovered`). It never performs a second `PATH` lookup and
  rejects missing, relative, directory, or non-executable paths, so a later
  `PATH` change cannot substitute a different process at launch. Replacing
  the file at the accepted path is out of scope (binding, not sandbox).
- Unsupported agent-to-client methods, including Cursor's blocking
  `cursor/ask_question` and `cursor/create_plan`, fail closed with
  METHOD_NOT_FOUND.
- Cursor uses the documented `agent acp` command (with the usual
  `~/.local/bin/agent` installation location). As with every vendor adapter,
  setup guidance may name the user's CLI but never reads or proxies its
  credentials.

## 2026-09-25 — CLI execution shares the runtime authority boundary

- `garuda runtime list`, `inspect`, handoff confirmation, and `garuda run
  --runtime` resolve through one configured registry: native and built-ins plus
  trusted global manifests, with project aliases constrained to references.
  Duplicate IDs, untrusted command-bearing project data, and globally disabled
  targets refuse before discovery can present them as launchable or a process
  can start.
- A confirmed handoff acknowledges before it delivers: the handoff state and
  the target's active segment (native session id, authority snapshot) are one
  locked write, the target's child is then recorded, the source closes, and
  only then is the package sent as the target's first prompt (bounded). A
  failure before acknowledgement rolls back to the source; a failure after it
  is a target failure (target closed, `target_state: failed`), never a rollback
  over changes the target may have made. The launch binds the exact executable
  the pre-transaction discovery accepted.
- The CLI handoff is one-shot and ends consistent: the target is closed and
  reaped and `target_state: closed` recorded. Ownership stays with the target:
  `recover()` classifies an ACP-active session `external` (children still
  reaped) and every native resume path refuses it. The way back is explicit:
  `reclaim_native` (`garuda runtime reclaim`) re-appends the native segment in
  one locked write (the checks repeat inside it), only on process evidence that
  the target stopped: no lease names the session, recovery leaves no live
  recorded child, the target left a retired child or a `closed`/`failed` state,
  and a native checkpoint exists. A double fault on return-to-source raises
  naming reclaim, which that recorded state satisfies.
- `garuda run --runtime <acp>` and the CLI handoff share the native run's
  invariants through `interfaces/run_guard.py` (workspace lease with heartbeat
  race and release on every path, P0.17 broker approvals: headless deny-all
  audited, TTY prompt) plus a persisted session with the ACP segment, child
  record, and baseline/delta. An ACP run is recorded `completed`, not
  `success`: Garuda does not verify its result.

## 2026-09-28 — Handoff targets are recorded from launch

- A handoff target's child is recorded `prepared` right after its process is launched, bound to the handoff attempt because its segment exists only after the acknowledgement: it is written only while the handoff is `prepared` for that `target_runtime` (checked inside the locked write), and the runtime is appended to an append-only `prepared_targets` list so a later attempt naming another target cannot unbind it. `bind_session` promotes that record in place to `live`; a changed identity refuses the bind, which returns ownership to the source.
- Recovery treats `prepared` children as signal candidates behind the same lease, live-owner, and identity gates as `live` ones, so a crash before the acknowledgement (or between it and the bind) leaves a reapable orphan instead of an unnamed one. `reclaim_native` counts them as live. A `prepared` child whose runtime is neither a segment nor in `prepared_targets` fails closed. A cancelled start reaps and retires its child.
- The identity is re-captured after the ACP handshake: a launcher (`env`, shebang shim) execs the agent and changes the command half of the identity. Before that refresh a mismatch reads as a reused PID and is never signalled — the orphan is missed, not a stranger killed. A target that cannot be recorded does not run.

## 2026-09-26 — SDK and JSON-RPC runtime authority stays trusted and transactional

- JSON-RPC runtime methods resolve only the server's trusted configured registry;
  request parameters select an existing runtime id and cannot define commands.
- SDK ACP approval requests enter the persisted `ApprovalBroker`, including the
  permission ceiling and fail-closed audit path, before an adapter receives a
  response.
- ACP-to-ACP SDK switches deliver the compiled handoff package inside the one
  pause/checkpoint/start/ack transaction. Native-to-ACP switching through a
  conversation refuses until it can use that same transaction, preventing two
  mutating owners.

## 2026-09-26 — External trace lanes use per-tenure event identity

- Every persisted ACP event carries the immutable ACP session identifier for
  the tenure that produced it. Cross-runtime readers group external records by
  that identifier rather than treating one shared file as one lane.
- ACP cursors describe the external stream and never become ranges in the
  native `events.jsonl` stream. Native ranges remain based only on native
  event cursors; ambiguous legacy external records are not copied into every
  lane.
- SDK, CLI, and transactional handoff adapters receive the session store and
  external persistence directory at construction, so production execution
  populates the same trace lanes as direct adapter tests.

## 2026-09-26 — Dashboard runtime controls use the shared registry

- The web dashboard resolves runtimes through the same trusted global settings,
  project aliases, built-ins, and disablement rules as the CLI and SDK.
- Handoff preview and prepare resolve and availability-check the target before
  reading or writing handoff state. Unknown, disabled, and unavailable ACP
  targets fail closed; native remains the explicit in-process target.
- Browser coverage exercises configured, disabled, unavailable, and unknown
  targets so the visible controls cannot drift from the route policy.

## 2026-09-26 — Contract-matrix support totals are non-vacuous

- Scenario selection is declaration-driven: ACP resume is not counted unless
  an adapter explicitly declares resumability, and a handoff requires a target
  response behavior before it is selected.
- Handoff checks deliver the compiled package through a real target prompt and
  require observable target events and an idle boundary before acknowledging
  ownership; adapters may expose messages, diffs, or tool events.
- Recovery checks start the selected adapter, consume a real turn, persist its
  identity/event evidence, then classify the same session. Vendor rows remain
  simulated and are reported separately from non-simulated support totals.
- The executable gate treats any failed or all-SKIP adapter identity as
  unsupported, including a mutation that forces an all-SKIP report.

## 2026-09-26 — Live smoke reports discovery truth and bounded roundtrips

- The live harness runner uses the discovered executable, version, and auth
  fields in its report; it does not infer authentication from prompt return.
- Discovery, ACP launch/handshake, one prompt, response-event validation, and
  cleanup share one timeout. A successful smoke requires an observable message
  event, not merely a returned turn number.
- Missing binaries produce explicit per-harness skipped reports so an `all`
  sweep remains attributable without turning local installation gaps into
  product failures. The opt-in gate remains absent from CI.
- (#651, 2026-12-04) The report's `model` comes from the turn's observed
  `usage_update` first, then the adapter's session model option; it is never
  guessed from the manifest or a requested model. `reported_version` (handshake
  `agentInfo.version`) stays separate from the discovery `version`. Unknown
  values stay `None`, and no extra prompt is sent to learn them.

## 2026-09-26 — Harness matrix is a persisted eval artifact

- The ablation command can persist native measured trials and merge validated
  external-harness trial feeds into one JSON/Markdown matrix artifact. External
  rows retain their discovered version, capability, cost, approval, and handoff
  fields; no vendor result is synthesized from a native run.
- `HarnessTrial` validates at construction and ingestion, including prompt
  hashes, non-negative measures, completion unknowns, and handoff states.
  Ablation conversion rejects any result whose task id is absent from the task
  set rather than hashing the id as a substitute prompt.

## 2026-09-26 — Runtime observability is persistent and least-privilege

- ACP adapters always own a `RuntimeMetrics` recorder; session-aware CLI, SDK,
  and handoff construction passes the session store and persistence directory so
  metrics survive adapter close and are available to support reporting.
- Support bundles expose only an explicit metadata allowlist plus lane/tally
  structure and metrics. Raw task prompts, workspace paths, transcripts, and
  arbitrary session fields are excluded; every public string and event-tally
  key is recursively scrubbed.
- Runtime metrics use the statistical median for even samples, while native
  turn accounting remains on its existing schema and path.

## 2026-09-26 — Direct model transports require admission at construction

- Direct transports are registered only with a canonical, fully-admitted
  `TransportRecord`; factory builds re-check that record so test-only catalog
  coverage cannot be bypassed by a new builder.
- Admission requires structural auth kind, primary HTTPS citations, capability,
  cost, migration, test-double, and collectable integration-test artifacts.
- ACP CLI execution relies on the adapter's post-handshake store attachment;
  callers do not manually append a pre-start segment, preventing duplicate or
  authority-free runtime lanes.

## 2026-09-26 — Inbound ACP uses the public v1 transport

- Garuda's inbound stdio ACP server uses the same newline-delimited JSON-RPC
  framing and content-block prompt shape as the outbound adapter; it refuses
  missing or mismatched initialize versions before session methods.
- Prompt turns stream normalized events with the owning session id on every
  update, including cancellation. Permission
  requests are bidirectional JSON-RPC requests, so a client can answer an
  approval before the turn completes; cancellation remains concurrently
  dispatchable.
- EOF cleanup cancels pending turns and closes sessions/writers under a bound.
  Native server sessions retain and close the MCP manager returned by setup so
  editor disconnects do not leak subprocess resources.

## 2026-09-26 — P1 model role bindings (issue #79, part of #74)

- `prepare_agent_run` is the single binding-resolution point returning `PreparedNativeRun`; `--model` is the explicit reasoning alias and parser defaults are `None` so omission never masks profile/project/global bindings.
- SDK `Model` objects are kept by identity per run; no API keys in specs; project/profile collection overlays narrow key-wise against the global ceiling; the server builds fresh clients per request.

## 2026-09-26 — P1 initial runtime selection (issue #77, part of #74)

- Initial selection is its own layer (`garuda/runtime/selection/`, `Initial*`/`Selection*` names) beside the P2 policy router (`router.py`, `Routing*` names); neither imports the other.
- Task regexes are global-trust-only; project routes auto-select only when global config sets `trust_project_routes`, otherwise recorded as recommendations.
- Trait detection is bounded direct-filesystem inspection (no shell, no project import, no symlink following); startup fallback requires an unchanged baseline and fails closed outside a repository.
- The CLI constructs one trusted catalog for initial selection and execution; the selected id controls the native/ACP executor, and its rationale is persisted after lease/session creation but before runtime start. An ACP start failure can transfer only once to native, only with an unchanged baseline, and retains the same session trail.

## 2026-09-28 — P1 initial-runtime classifier fallback (issue #80, part of #74)

- The classifier lives in `garuda/runtime/selection/classifier.py` and runs only through `select_initial_async` after explicit, profile, and rule sources produce no selection. The synchronous `select_initial` never calls a model.
- Only trusted global `routing.classifier` enables it. It picks one of the two approved bindings (`collection` by default, `reasoning` only when named or explicitly allowed) and cannot name a model, provider, endpoint, command, or tool. A project may only disable it.
- One tool-free call over an approved candidate table fixed before the call, with a single transport attempt (`ModelSpec.max_attempts=1`), a timeout, and an output budget. Thinking and reasoning settings are dropped so the budget holds, and a missing binding skips classification instead of using the built-in model. The answer is untrusted: its runtime must be in the approved table and revalidated, its claimed capabilities only narrow, and a confidence threshold applies. Every refusal uses the configured default; the classifier cannot start a runtime or request a handoff.
- The persisted record (selection schema v2) stores binding role, `call_purpose: classifier`, model identity, request digest (not the prompt), sanitized output (model-supplied ids recorded only when they name a configured runtime or capability; unexpected keys counted, never echoed), latency, usage, and cost. Unpriced cost is `null`, never zero, and any unexpected reply shape is `malformed` rather than a selection failure.

## 2026-09-28 — P1 collection tool effects and authority (issue #78, part of #74)

- Tool effects fail closed to `UNKNOWN`. Collection trusts built-in declarations
  by registry object identity, not by name or a project tool's self-declared
  metadata.
- MCP effects are authoritative only when declared for an exact remote tool in
  the user-owned global `mcp.json`; project MCP configuration cannot grant an
  effect. Lazy `use_tool` dispatch re-checks the selected tool's effect and the
  ordinary permission engine.
- Collection tools are the ordered intersection of profile, global, request,
  network, permission, and trusted-effect selectors. Optional shell inspection
  uses a wrapper around the real built-in `bash` and the existing fail-closed
  side-effect classifier. This policy is a guardrail, not workspace confinement.

## 2026-09-28 — P1 structured collection execution (issue #76, part of #74)

- Collection is an explicit parent tool call, never an automatic per-turn model
  swap. The public tool exists only when both a collection model and enabled
  trusted policy resolve; single-model tool schemas remain unchanged.
- Every job owns a separate collection-model `ContextManager`, terminal
  `submit_collection` contract, attempt/session identity, and sibling JSONL
  trace. Parent and child logs join by job, attempt, and child session IDs.
- Handoffs are only `none` or bounded `brief`; full parent transcripts are
  rejected. Reports must be structured and evidence-backed, and file, URL, and
  buffer evidence is validated against request scope before reaching the parent.
- `submit_collection` can end only the child run. All mutation and normal
  `task_complete` authority stays with the reasoning controller, and ordinary
  `invoke_subagent` continues to use the reasoning binding.

## 2026-10-02 — Subagent delegation ceiling (issue #142)

- A subagent's permission engine is a `DelegatedPermissionEngine`: each call is
  decided by the child profile and by the parent's *effective* engine, and the
  strictest of DENY > ASK > ALLOW wins. Allow-prefix rules are never merged, and
  an ASK goes once to the parent's installed handler. Nesting composes, so the
  root ceiling (CLI `--permission-mode`, dashboard `--max-permission`, profile
  rules) holds at every depth.
- A child selects its tools from the parent's admitted toolkit and never opens
  its own MCP connections; a requested tool the parent lacks is dropped with a
  warning. A subagent profile's `mcp_config_path`/`mcp_servers` are ignored.
- The nominal mode order is used only to report the delegated posture, never to
  authorize a call.

## 2026-11-18 — MCP launch-tree binding excludes Git bookkeeping (#505)

A launch tree excludes `.git` entries and the Git administrative directories
resolved from a checkout pointer. Ambiguous pointers refuse trust. Direct operands
and aliases into that metadata are visibly unpinned. Resolved Git and common
directories inside the workspace other than its root `.git` remain excluded,
but mark code unpinned with the reason "checkout Git directory inside project is
excluded from binding: <relative path>" because they may also hold imported code.
Staging remains stable; edits to covered source still invalidate the grant.
Binding version 4 requires all earlier MCP grants to be reviewed once, including
version 3 grants that excluded Git metadata without this warning. The shared
store format and project `garuda.yaml` grants are unchanged.

## 2026-10-02 — Project authority: profile ceiling and MCP trust (issue #143)

- A profile whose file is inside the workspace is project content. Its
  `permission_mode` may not exceed the user-only `agents.project_ceiling`
  (global settings, default `smart`); a widening refuses with
  `agent.project_widening` before any model, MCP server or project code starts.
  An explicit caller permission mode is user authority. Location decides, so
  `--agents-dir` pointing into the repository does not change the authority.
- A project MCP entry (`.agent/`, `.garuda/` or `.cursor/` config, or a project
  profile's `mcp_config_path`) starts or connects only with a user trust grant
  bound to the repository path, server name, a digest of the raw entry (before
  `${VAR}` interpolation) and the bytes/targets of repository files its command
  line names. Untrusted entries are filtered before name merging, so they never
  shadow a user server; a profile that requires one refuses.
- Grants are made by `garuda mcp trust` (interactive, or `--yes`) and kept in an
  owner-only, locked, atomically written store beside the global settings that
  never follows symlinks; a damaged store grants nothing. There is no global
  "trust all project MCP" switch.

## 2026-10-02 — Guard hooks fail closed; rewritten calls are re-authorized (issue #144)

- A `before_tool` hook is a guard. Exit 0 allows, exit 2 blocks, and every other
  outcome — another exit code, a start failure, a timeout, an exception in a
  programmatic guard, a malformed return, or the run's deadline passing — blocks
  the call with `hook.failed_blocked`. Only a hook in the user's global settings
  (`on_failure: allow`) or a programmatic hook registered with
  `on_failure="allow"` may be advisory; a project's hooks always fail closed.
- Hooks run in their own process group with a per-hook timeout of at most 300s,
  bounded by the run's deadline; timeout and cancellation kill the whole group.
- Permissions are checked before hooks run. When a hook changes the call's tool
  or arguments (including in place), the final call must name a tool the run
  has and gets its own permission decision; approval of the original arguments
  never covers rewritten ones. An unchanged call is not asked about twice.

## 2026-10-02 — Transport admission splits runtime and repository checks (issue #145)

- Import-time and build-time admission (`assert_admissible`) validates only the
  shipped `TransportRecord`, including that its integration test is a
  well-formed relative nodeid. It reads nothing outside the package, so a
  non-editable install imports without the repository's `tests/`.
- Whether that integration test exists and defines the named function is a
  repository contract (`assert_repository_admission`), enforced by the
  transport tests in CI. A `wheel install` CI job builds the wheel, installs it
  outside the checkout and runs `garuda --help`.

## 2026-10-02 — One profile parser; ambiguous security values refuse (issue #146)

- YAML and `agent.md` profiles go through one parser driven by the
  `AgentProfile` fields, so no field can be readable in one format and dropped
  in the other. The `agent.md` body remains the system prompt.
- Unknown keys warn (with a suggestion) and unknown tool names warn after the
  toolkit resolves, each naming the profile file. Duplicate keys, an unknown
  `permission_mode`, and malformed `tool_rules`/`path_rules`/`bash_rules`
  refuse the profile instead of being normalized.

## 2026-10-02 — Explicit `--runtime native` pins the native runtime (issue #147)

- `garuda run --runtime` now defaults to "not given". Naming any runtime,
  including `native`, is an explicit selection: the policy router, trusted and
  project rules and the classifier are not consulted. Omitting the flag keeps
  the previous precedence (router, rules, classifier, `default_runtime`,
  native). This supersedes the earlier "`--runtime native` counts as no choice".

## 2026-10-02 — Initial selection probes only selectable runtimes (issue #148)

- `garuda run` no longer runs every ACP manifest's version/auth probes. An
  explicit runtime or profile pin probes only that runtime; otherwise only
  rule targets (project rules when trusted), classifier candidates when the
  classifier may run, and the default/fallback runtimes are probed. A plain
  native run probes nothing.
- Selection reuses a probe result for 60 seconds, keyed by runtime id,
  executable path/identity and probe argv, from an owner-only cache that stores
  the derived record (availability, extracted version, auth/health, warnings),
  never raw output. Listing and inspection bypass the cache.

## 2026-10-02 — `latest` is project-scoped; sessions record absolute workspaces (issue #149)

- `--resume latest` (CLI, SDK, JSON-RPC) resolves to the newest session whose
  recorded workspace belongs to the current project. Project identity is the
  resolved path, with linked Git worktrees mapped to the main repository root
  (read from `.git`/`commondir`, never by running `git`). `--all-projects` /
  `resume_all_projects=True` keeps the old "newest anywhere" meaning; JSON-RPC
  has no global form. Sessions without an absolute workspace are never a
  project's `latest`. Teams task B.1 later replaces the path with an opaque id.
- Native sessions now record the absolute workspace instead of `"."`.

## 2026-10-02 — Queue and lock contract proved by the A.4 spike (issue #153)

- Cross-process mutual exclusion uses an exclusive `fcntl.flock` on a
  no-follow, owner-only lock file; any failure to lock refuses the mutation.
  State is one versioned JSON document replaced atomically (temp file, fsync,
  rename, directory fsync); corrupt, symlinked or future-version state refuses.
- Ownership = pid + process start identity + process group. Reclaiming an
  expired claim needs confirmed death (a reused pid counts as dead; a live
  group member keeps it alive); a live owner past its TTL keeps the claim and
  indeterminate liveness quarantines it.
- Waiting is polling with bounded exponential backoff — portable and immune to
  lost wake-ups. Capacity is claimed before the workspace and released if the
  workspace is not immediately available, so no process holds a slot while
  waiting on a workspace.
- POSIX only for now (macOS, Linux); the spike refuses other hosts.

## 2026-10-02 — Git snapshot and publication contract proved by the A.5 spike (issue #154)

- Snapshots never run repository code: Git runs with no inherited `GIT_*`,
  `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, and
  `core.fsmonitor=false`, `core.hooksPath=/dev/null`, signing off. Content is
  read without following symlinks, hashed with `--no-filters` and placed in a
  temporary index; the source index, stash, refs and checkout are unchanged.
  A manifest change during capture refuses. v1 refuses submodules, sparse
  checkouts, `filter=` attributes, symlinked parent directories, special files
  and oversized trees.
- Consult snapshots live in a detached repository with its own metadata, no
  alternates and no hardlinks.
- Integration publishes only `refs/garuda/integration/<id>` with an
  expected-old-value compare-and-swap and returns `git merge --ff-only`; the
  destination branch, HEAD, index and checkout are never changed. Required
  checks run in Docker with the detached source read-only, no network, no
  socket, an unprivileged user and a tmpfs scratch; a tree change voids the
  evidence.

## 2026-10-02 — Strict ownership storage and shared runtime capacity (issue #157, B.0)

- Ownership records (workspace leases, capacity slots) use one strict storage
  contract: owner-only directories, an exclusive no-follow `flock`, atomic
  fsynced writes, and refusal of corrupt, symlinked or future-version records,
  which are kept for diagnosis. Lock failure is an error, never an unlocked
  write.
- An owner is pid + start identity + process group (used only when the owner
  leads it) + epoch. An expired lease or slot is reclaimed only when its owner
  is confirmed dead; a live owner past its TTL keeps it, and indeterminate
  liveness blocks takeover. Heartbeats and releases from a superseded epoch are
  refused. Legacy leases without an identity stay readable and can only be
  proven dead.
- A capacity holder/session id is not ownership authority (#213). A repeat
  reservation is idempotent only for the exact pid/start identity/process
  group/epoch. A different owner cannot replace a live or unknown holder,
  even when capacity remains free; takeover requires confirmed death. Release
  checks the full recorded owner, not the epoch alone.
- Every launch through `WorkspaceLeaseGuard` reserves capacity for its runtime
  key (`native`, or the ACP runtime id) before taking the workspace lease, and
  gives it back if the workspace is held — never waiting while holding a slot.
  Ceilings are user-only (`capacity:` in global settings); an unset key is not
  limited until teams C.1 supplies packaged defaults.
- Journaled launch intents and supervised process-group identity before
  dispatch remain B.6 work.

## 2026-10-02 — Opaque project ids and per-project session names (issue #157, B.1)

- A session records `project_id`: `p1_` + a domain-separated HMAC-SHA256 of
  the project's canonical root (worktrees and symlinks resolve to the
  repository root; non-Git work to its real path), keyed by a random
  user-local key created atomically at `<sessions root>/.identity/key`
  (`0600`) and never exported. The path and filesystem identity are stored
  only as local metadata. Losing the key while sessions carry ids refuses
  with `session.project_key_missing` instead of generating a replacement.
- Session names are unique per project, reserved by an exclusive `mkdir`
  under `<sessions root>/.names/<project_id>/`; an explicit `--name` must be
  free, an automatic one is the task's slug with the first free suffix.
- Names, prefixes and `latest` resolve within the current project (legacy
  sessions by recorded path); `--all-projects` searches everywhere; a full id
  always resolves.

## 2026-10-02 — Journaled project-id recovery (issue #157, B.1)

- `garuda doctor --recover-project-ids` rebuilds project ids under a new key
  only when the key is missing; it refuses while any lease owner may be alive.
  A session maps to a new id only when its recorded path still has its
  recorded filesystem identity; otherwise it keeps its old id (unmapped).
  Name reservations move with their project; merges that would collide refuse
  before anything changes.
- The plan is journaled (`recovery.json`) and the new key staged (`key.next`)
  before any session changes; metadata keeps `previous_project_ids`; the key
  is published last and the journal becomes a receipt. An interrupted run
  resumes from the journal; a finished one is a no-op.

## 2026-11-18 — Session verification follows the grader verdict (#502)

Native completion records the verdict the authoritative grader supplied.
Session state requires an affirmative verdict to attribute verification to that
grader. Configuration and abstention alone leave verification unavailable.

## 2026-10-02 — Session state is four independent fields (issue #157, B.2)

- Session metadata gains a versioned `state`: `process` (starting, live,
  exited, missing, unknown), `work` (queued, working, waiting, done, stopped),
  `outcome` (unset while active; completed, failed, refused, cancelled) and
  `verification` (passed, failed, unavailable, invalidated, with an authority).
  Impossible combinations are rejected.
- A native completion-gate pass is a `self_check`, not verification. Only an
  authoritative grader (`answer_check`) yields `verification: passed` with
  authority `user-config`; trusted acceptance checks follow in C.5. Results
  carry `completion_gate` provenance (verifier ran, grader authoritative).
- `crashed` is derived at read time (process exited/missing while work is
  active with no outcome); a recorded live owner that is confirmed dead reads
  as `missing`. Legacy records map through a fixed table and keep
  `legacy_status`; the raw `status`, exit codes and API results are unchanged.

## 2026-10-02 — Generated context lives in the session store (issue #157, B.3)

- `current-task.md` and `handoff.md` are published by `ContextPackManager` into
  the session's own directory in the session store — the same place
  `runtime handoff` and the dashboard already used — never into the workspace.
  Two sessions in one repository keep separate packs, and a run no longer
  writes into the tree it is changing or its own delta.
- Committed durable `.context/` files remain read-only repository input. Packs
  older runs left in a workspace's `.context/` are neither read nor deleted.

## 2026-10-02 — Every mutating entry point holds the workspace lease (issue #157, B.4)

- CLI chat, dashboard chats, the SDK `Conversation` and recipes take the same
  `WorkspaceLeaseGuard` as `garuda run`: acquired before the environment or
  the first prompt, heartbeated for the session's whole life, each turn raced
  against the heartbeat (a lost lease stops the turn), released last on close
  and on every failure path. A `readonly` posture takes a shared read-only
  lease, which never blocks an editor.
- A second editor is refused: `garuda chat` exits 1 before any environment,
  the dashboard returns `409 workspace_busy`, the SDK raises
  `LeaseConflictError`.

## 2026-10-02 — Session worktrees and integration publication (issue #157, B.5)

- `garuda run --isolation shared|worktree|auto` (default `shared` until the
  team runtime chooses). A worktree session edits a linked worktree on its own
  `garuda/<session>` branch; uncommitted source changes are not inherited and
  the session records that they existed. It is a separate place to edit, never
  described as confinement.
- `garuda sessions merge` never changes the destination branch, HEAD, index or
  checkout. It publishes only `refs/garuda/integration/<session>` by
  compare-and-swap after required checks pass in Docker against the merged
  tree; without a check or without Docker it refuses — a host check is never a
  substitute. Applying is the person's `git merge --ff-only`.
- `garuda sessions remove-worktree` refuses a worktree whose work was never
  published unless `--force`. Deferred: trusted worktree setup commands
  through the permission engine.

## 2026-10-02 — One session lifecycle for every native entry point (issue #157, B.6)

- `garuda run`, `garuda chat`, dashboard chats and the SDK `Conversation`
  follow one ordered lifecycle (`interfaces/session_service.py`): workspace,
  capacity then lease, session record and baseline, approval broker,
  environment; at the end reap background processes, tear down, persist, and
  release the lease last. Chats and the SDK now also get the session broker's
  audited approvals and background-process reaping; the SDK `Conversation`
  now records a session with a baseline and a delta.
- A session is recorded only once its workspace is leased: a refused lease
  leaves no record on any entry point.
- A background process that cannot be proven dead quarantines the session:
  the workspace lease stays held (heartbeat stopped; parent death does not
  authorize takeover under the later #260 decision), the session records the pids. Capacity is retained under the later #258
  decision; the original slot-return policy is superseded. Fail closed rather than let a second editor in
  beside a possible stray writer.

## 2026-10-02 — Session tags carry bounded briefs, never transcripts (issue #157, B.7)

- There is no automatic cross-session index. Another session's brief reaches
  a run only when the user tags it: `--with NAME`, or an `@name` token that
  exactly matches a current-project session name. `@pytest.fixture`, unknown
  names and full ids in message text stay text.
- Another project's session needs `--with-id FULL_ID` plus the user's grant
  (`--allow-cross-project-context`, or yes at an interactive preview).
  Project configuration and model or tool output can never grant it; plain
  `--with` refuses with `session.cross_project_context_denied`.
- A brief holds only the redacted task, state, changed files, baseline
  commit, checks and the end of the final output, each bounded. It is
  escaped and line-quoted inside an envelope that labels it data; checks run
  against a different tree render stale and are never current evidence.
- Both sessions record the link; a cross-project grant writes an immutable
  receipt (ids, projects, field names, fingerprint, provenance) without the
  brief's text. ACP runs now record the end of the agent's reply as
  `final_message` so their briefs have an output.

## 2026-10-02 — Resume modes: native, proven reload, or a brief (issue #157, B.7)

- `--resume S` always continues in a new, linked session (`resumed_from`,
  `resume_mode`). A native session restores its transcript. An ACP session
  uses the agent's own `session/load` only for an adapter version on which it
  was exercised (`runtime/resume.py` `PROVEN_LOAD`, empty today: Claude Code
  and Codex only declare it); otherwise, and whenever the agent stops
  declaring `loadSession` at the handshake, it starts a new session on the
  same runtime with `S`'s brief (`resume_mode: brief`, with the reason).
- `--as RUNTIME` continues on another runtime through a brief. A model or
  role change on a native resume is recorded as `link_reason`.
- A session whose owner is still live refuses (`session.live_owner`).

## 2026-10-02 — File-backed approval channel (issue #157, B.8)

- A parked approval is also published to `<session dir>/approvals/` so
  another process can answer it (`garuda approvals answer`). The broker stays
  the only place a decision is made; the terminal, the dashboard and a file
  answer race to it and the first counts, recorded once by exclusive creation.
- A file answer counts only if it is a regular owner-only file (not a
  symlink) bound to the session, approval id, request digest and nonce,
  arrives before expiry, and the permission ceiling is unchanged. Anything
  else is a denial with its reason. Answers appear by exclusive `link`, so a
  partial file is never visible.
- A decision's delivery to an ACP runtime is reserved before and
  acknowledged after. A reservation without acknowledgement (a crash) is
  never resent: nothing proves the runtime's acknowledgement idempotent.

## 2026-10-02 — An additive garuda.yaml with source-derived authority (issue #158, C.1)

- Roles, harnesses, flows, checks and consult limits live in a new, optional
  `garuda.yaml` (user file beside the settings; project file at the
  repository root). `settings.yaml` and every legacy resolver are unchanged;
  `garuda config migrate` only adds.
- Authority comes from the file a value was read from (`user-config`,
  `trusted-project`, `user-request`); an `authority` key is refused anywhere.
- Layering: package < user < project < CLI; whole-definition replacement for
  named roles and flows; ceilings intersect; checks accumulate; harnesses,
  `sessions.keep_days`, fallback chains and consult grants are user-only and a
  project may only narrow them.
- In C.1 roles are validated but not yet applied to a run: a project-chosen
  model string must wait for hash-bound project trust (C.2) and exact
  resolution (C.3).

## 2026-10-02 — Project garuda.yaml trust is hash-bound and interactive (issue #158, C.2)

- A project file's commands (`checks`) and native model strings run only
  when its exact bytes are trusted for that repository and schema version,
  in the #143 content-bound trust store (same store, same semantics). Any
  byte change, another repository or a symlinked file means no trust.
- Untrusted values are withheld, not fatal; everything that can only narrow
  still applies, and the run reports `config.project_untrusted`.
- The parsed values that run come from the same bytes that were hashed, so a
  file swapped after the check cannot run as trusted. Headless runs cannot
  create trust. A project-added role is capped at `agents.project_ceiling`.

## 2026-10-02 — Roles resolve to exact ids; ACP options only where proven (issue #158, C.3)

- A role resolves to one plan: runtime id, exact model id, effort,
  permission ceiling, profile, a config digest and provenance, recorded on
  the session. No friendly matching outside interactive setup.
- Native roles act through the existing flags; an explicit permission flag
  and the role's ceiling intersect.
- ACP model and effort are set with `session/set_config_option` before the
  first prompt, only for an adapter identity (runtime id + discovered
  version) proven by the A.3 captures, and only to a value the agent offered
  in `session/new`; the reply must show it applied. Otherwise the run refuses
  before any prompt (`role.options_unproven`, `role.model_unavailable`).

## 2026-10-02 — Onboarding and one diagnostics registry (issue #158, C.4)

- `garuda/diagnostics.py` holds one `Diagnostic(code, message, fix)` and the
  registry of stable codes; every code has a fix template and tests assert
  codes, never message text.
- `garuda doctor` probes only harnesses a role or `--runtime` names; a login
  check keeps "logged out" (the documented answer) apart from a failed,
  timed-out or unrecognized check, and caches only its conclusion for 60 s.
- `garuda init` writes only after confirmation (a yes in a terminal or
  `--yes`); `init --project` needs a terminal because it creates trust, and
  writes the project file and its trust record together. Proposals open no
  file and run nothing.

## 2026-10-02 — Verification comes only from acceptance checks (issue #158, C.5)

- Acceptance checks carry the authority of their source: `user-config`,
  `trusted-project` (exact bytes trusted) or `user-request` (`--check`). Only
  they set verification `passed`/`failed`; native gate and ACP commands are
  `agent-suggested` and only ever set the self-check. No acceptance check
  means `unavailable` with `verification.no_trusted_check`; an authoritative
  grader's verdict stands when there are none.
- Every check leaves a receipt with its authority and the code fingerprint it
  ran against. A check that changes the tree is void
  (`verification.check_changed_tree`). Test-infrastructure edits are judged
  per check: a pass is withheld only when the session changed the
  infrastructure that check's tool depends on
  (`verification.test_infra_changed`), never repository-wide.
- Outcome, verification and self-check stay independent; the legacy `status`
  is unchanged.

## 2026-10-02 — no-edits is a refusal plus an after-the-fact check (issue #158, C.10)

- `write_policy: no-edits` (role or `--no-edits`) refuses edits and commands
  — native `readonly`; ACP approvals denied and audited — and is never
  described as confinement.
- After every descendant exits, a bounded no-follow manifest is compared with
  the one taken before (ignored files, modes, symlinks, change times; git
  refs, HEAD, hooks, config and staged entries by content). Any change or an
  incomplete comparison withholds the outputs, stops the run (exit 3) and
  records the evidence; nothing is reverted. Only a complete, identical
  comparison says "no changes detected".
- A parallel group cannot be no-edits, and a no-edits run is checked in
  place (no `--isolation`).

## 2026-10-02 — Flows hold one lease and never replay a step (issue #158, C.6a)

- A flow's parent session holds the workspace lease for the whole flow and
  lends each step a capability it issues and revokes; a step cannot take,
  renew or keep the lease, and nothing outside the flow can take the
  workspace between steps.
- Intent is journaled before every launch and an immutable receipt written
  after. A launched step without a receipt is quarantined and never replayed;
  a resume continues only past receipted steps, each retry its own attempt
  and session.
- Artifacts come only from the bounded `<garuda-artifact type=…>` envelope;
  Garuda chooses where they live, and every input is checked for digest,
  file type, containment and workspace version before a step runs.

## 2026-10-02 — Reviews retry only the reviewed step and are never verification (issue #158, C.7)

- `review: {by: R, max_rounds: N}` names the flow's terminal reviewer. The
  review block is bounded and strict; invalid output stops the flow; a
  blocker or major finding requests changes whatever the verdict.
- Only the reviewed step reruns, with the findings as data; `max_rounds: 2`
  is at most three pairs. Workspace-bound artifacts (`patch`, `review`,
  `findings`) are regenerated; task-bound ones (`plan`, `notes`, `summary`)
  carry over.
- Independence (default on) compares actual runtime and model identities,
  including fallbacks and consults. The flow ends `review_approved` or
  `review_changes_requested`; verification is untouched.

## 2026-10-02 — Packaged flows run without Docker (issue #158, C.6b)

- `plan-only`, `pair` and `plan-build-review` ship as package data; their
  scout, planner and reviewer steps are `no-edits`, so they run with Claude
  Code and Codex under the no-edits guardrail rather than Docker.
- A configured flow of the same name replaces a packaged one; a flow whose
  roles are missing refuses with `flow.missing_roles`. Artifacts carry a
  version and an unknown one refuses (`flow.input_version`).

## 2026-10-02 — Read-only ACP roles need proven Docker confinement (issue #158, C.8a)

- An external ACP role with `permissions: readonly` (standalone, flow step
  or fallback) runs only in Docker after a preflight proves: read-only source
  and `.git`, writable bounded scratch, an unprivileged capability-free user,
  and no Docker socket, home, credential store or other workspace mounted.
- The in-container runtime is the user's own image and login; Garuda passes
  no host credential. The image is user-only configuration.
- Anything unproven refuses with `workspace.readonly_unenforced`. There is
  no host, worktree or guardrail substitution.

## 2026-10-02 — Parallel reviewers share one immutable snapshot (issue #158, C.8b)

- A parallel review group runs on one detached snapshot repository of the
  workspace. Native members are `readonly`; external members must be
  `readonly` roles in proven Docker confinement (C.8a) — the same refusal
  contract as standalone and sequential reviewers, checked before any
  member launches.
- Source and snapshot are compared after the group; any change stops the
  flow. Read-only runs take shared read-only leases so members never contend.

## 2026-10-02 — Role fallbacks happen once, before start, for proven reasons (issue #158, C.9)

- A role's fallback chain is walked once before the runtime starts. A
  candidate is skipped only when its CLI is missing or its documented login
  check, run fresh, says logged out; an unknown, failed or timed-out check or
  an unknown limit keeps it. `harness.limit_reached` waits for E.2's proof.
- Trust, configuration and confinement errors refuse; nothing falls back
  after a prompt. The session (and a flow step's receipt) records the
  primary, the entry taken and every skip reason before the prompt.

## 2026-10-02 — One versioned agent definition and one resolver (issue #159, H.1)

- Every agent loads through `agents/resolve.py`: project, then user
  (`<global home>/agents/`, new), then packaged; `garuda/<name>` is always
  packaged. Legacy profiles translate mechanically and resolve to exactly the
  same `AgentProfile` (golden-tested for every packaged profile).
- Version 1 is strict (unknown fields, tools, skills, MCP servers, missing
  instruction files, duplicate keys, cycles and future versions refuse) and a
  recognized field whose owner PR has not shipped refuses activation instead
  of being ignored.
- `extends` merges structurally first; authority is applied afterwards from
  provenance, so a project definition is held to the project ceiling even
  for values it inherits.

## 2026-10-02 — Every agent field has an owner and an observable effect (issue #160, H.12a)

- `context.condenser`, `limits.deadline_sec`, `completion.verifier` and
  `workspace.docker.network/memory/cpus` are now supported, each mapped to the
  `AgentConfig` or environment value that enforces it, with a test observing
  the effect.
- Budgets are checked before activation (`agent.invalid_budget` with the
  field path). A project or narrower delegate cannot switch off the verifier,
  nor the acceptance contract where the eval or rigorous posture requires
  it (`agent.required_gate`). Docker limits in a
  definition only narrow the operator's grant; legacy workspace kinds are
  never translated to `local`.

## 2026-10-02 — Agent inspection is pure and shows sources (issue #161, H.2)

- `garuda agent list/show/prompt/check/new` read definitions and
  configuration only; nothing is imported, connected, run or probed, and MCP
  tools a live server would list are reported `unknown`.
- `show` uses the same `static_agent_config` as `prepare_agent_run`, so it
  reports exactly the run's configuration; every value names its source.
- `prompt` reports the static first-request prompt and its digest. Runs
  record the actual outbound system-message digest (`system_prompt` events)
  whenever it changes; runtime blocks make the two differ, by design.
- Secrets are redacted unless `--raw`, which prints locally and is never
  persisted.

## 2026-10-02 — The system prompt is a plan of labelled sections (issue #162, H.4)

- Order: agent instructions, user memory, skills, project memory, (notes),
  context pack; runtime blocks are added by the run and show in its actual
  digest, not in the plan.
- Per-file cap with `memory.truncated`; total cap (default 32,000 characters)
  and the model's token budget after reserve and margin. Optional memory
  trims context pack first, then project memory, at paragraph boundaries;
  instructions and skills are never cut, and a version 1 definition whose
  mandatory sections do not fit refuses.
- Legacy profiles keep exactly their old sources (no user memory), so a
  zero-config prompt is byte-identical; `agent migrate` writes
  `memory: {user: false}` to preserve that. Version 1 loads `~/.agent/AGENTS.md`
  by default when it exists.
- Memory files stay inside the workspace: a link may point within it (for
  example AGENTS.md -> CLAUDE.md); an escape refuses for version 1 and is
  skipped with a diagnostic for legacy profiles.

## 2026-10-02 — Skills have sources, precedence and filters (issue #163, H.5)

- Sources: project, user (`<global home>/skills`, new), packaged; the nearer
  source wins a name collision and the others are recorded as shadowed.
  `from`, `include`/`exclude` and `load: index|full` select per agent; an
  unknown `include` refuses for version 1 and warns for legacy profiles,
  which keep exactly their old project-only sources.
- `allowed-tools` stays advisory (prompt wording kept, enforcement
  deferred); `agent check` reports `skill.tool_not_granted`. Skill files are
  read bounded and no-follow inside their source.

## 2026-10-02 — Tool presets, options and bounded delegation (issue #164, H.6)

- Presets are derived from each tool's declared effect, never a hand-kept
  list. Options are declared by the tool (`options_schema`), so an unknown
  tool or option refuses. `allowed_domains` is documented as a guardrail on
  the request (redirects included), not network confinement.
- Removals are part of the final toolkit: they drop explicit SDK tools of the
  same name and are refused behind `use_tool`.
- Version 1 agents may start only read-only subagents by default; legacy
  profiles keep "any" (migration pins it). One delegation budget (depth 2,
  8 launches) is shared by the whole tree so a child cannot reset it; a
  child never outruns its parent's turns or deadline.

## 2026-10-02 — Agents may declare a final-output JSON Schema (issue #165, H.12b)

- `jsonschema` (`Draft202012Validator`, no format checker) is a declared
  dependency, pinned in `constraints.txt`. The schema is a bounded local file
  checked at resolution: allowlisted keywords only, same-file `$ref` only, no
  cycles, bounded size, depth and expansion. `pattern` and `format` refuse
  (a file-supplied regular expression would run on model output; no format
  checker is run), so nothing is silently ignored.
- Validation happens first in the completion gate; two repair turns come out
  of the run's own turn and deadline budget, then `agent.output_invalid`
  ends the run without output. Valid output earns only the ordinary gates.

## 2026-10-02 — One agent definition from every entry point (issue #166, H.8)

- `AgentSpec` is the pure-resolution result (no model, MCP, hook or project
  code); `prepare_agent_run` takes a name, spec, mapping or path and activates.
  `--agent-file` is a source selection, not trust: location still decides
  authority and the project ceiling.
- `narrow` is an allowlist of tightenings (lower numbers, fewer tools/servers/
  subagents/domains, more deny/ask rules, checks on); anything else refuses.
- Remote callers (`serve`, web) select by name only; inline definitions refuse.
  The operator allowlist and a permission ceiling (default: the server's own
  agent) cap every named selection, including permissive packaged agents.
- Sessions record the definition digest; a resume with a changed definition
  starts a new identified segment rather than altering the earlier session.

## 2026-10-02 — Agents propose notes; only a person at a terminal accepts (issue #171, H.9)

- `memory.notes: propose` gives `remember(text, scope)`, which only records a
  proposal in the session store (`.memory/<project>/proposals`). The target
  file comes from the owner's binding, never from model-supplied paths.
  Acceptance is a locked, journaled, digest-bound, idempotent append (marker
  per proposal) and refuses symlinks, foreign projects and stale proposals.
- Secret-shaped text is rejected, and `remember` arguments are scrubbed before
  the event log or transcript see them. Accepted notes load as labelled data
  (user notes after user memory, project notes after project memory).
- Fail closed: a missing safeguard makes `notes: propose` unavailable.

## 2026-10-02 — The durable queue has no capacity of its own (issue #167, D.1)

- `runtime/queue.py` promotes the A.4 spike: a versioned (v2; v1 read and
  migrated), owner-only, locked document. Entries and claims bind user,
  harness, session, configuration digest and worker identity; FIFO per
  `<user>:<harness>`.
- Capacity is the B.0 `CapacityStore` under `harnesses.<id>.max_parallel` /
  settings `capacity`, so every launch kind shares one ceiling. Takeover is
  by confirmed death of the owner (process identity), never by TTL or clock;
  unknown liveness is quarantined. Inspection never locks or writes.

## 2026-10-02 — Background sessions are a queue entry plus a detached worker (issue #167, D.2)

- `run --bg` creates the session and queue entry and re-executes a hidden
  worker; the worker waits without a workspace lease, then runs the ordinary
  `run_task` path with a preassigned session id. Claim, heartbeat and release
  are bound to the worker's epoch; every exit path releases the slot, and a
  killed worker's slot is reclaimed on proof of death (derived `crashed`).
- Cancellation verifies the recorded process identity before signalling; a
  recycled pid is never signalled. Logs are bounded.

## 2026-10-02 — One read model, resumable by byte offset (issue #167, D.3)

- `core/read_model.py` is the only place session rows are built; the CLI
  (`sessions --json`) and the dashboard (`/api/sessions*`) render it. Reads
  only; unreadable records read `unknown`; a review outcome is never
  verification; accounting stays `unknown` until Set E.
- Live updates are server-sent events whose ids are byte offsets into the
  event log (after snapshots; polling remains), so `Last-Event-ID` resumes with
  no duplicate or skipped event; a torn last line is held back.

## 2026-10-02 — The approval inbox answers through the broker (issue #167, D.5)

- The dashboard inbox writes a session-bound answer file (B.8); the broker is
  still the only decider. The answer must bind the request digest the page was
  shown (stale pages refuse), is exclusive (one winner against terminal and
  other tabs), is refused after expiry, and the broker re-checks the ceiling.
  A 200 means "recorded for the broker". Token, Host and Origin gates apply.

## 2026-10-02 — The usage ledger counts identities, once (issue #168, E.1)

- One record per native model call, keyed `native:<session>:<event index>`; the
  writer refuses a repeated key under the lock, any field outside the per-kind
  schema, and path-like strings. Auxiliary calls are tagged through
  `model/accounting.py` so the ledger and `aggregate_model_metrics` agree.
- ACP usage reports are snapshots unless a policy for the exact adapter version
  is proved (the shipped table is empty). Cumulative sources keep a persisted
  high-water mark; replay, out-of-order, gap, decrease and adapter change never
  produce a delta. Records are appended before the cursor moves.
- Unknown cost is `null`; ledger totals exclude snapshots and say so.

## 2026-10-02 — Limit observations bind to an account or stay history (issue #168, E.2)

- A limit reading comes only from a source proved for the exact version
  (today: Codex app-server read-only methods); it records a local salted
  digest of the official account id, never a name. Exhaustion is fallback
  evidence only when fresh (<= 60 s), same account and version, reached, with
  an explicit future reset; every other case leaves the harness eligible.
  Enabling `harness.limit_reached` in C.9 is a separate change.

## 2026-10-02 — `harness.limit_reached` is enabled behind the proved-source check (issue #168, E.2)

- A role's fallback chain skips a candidate as `harness.limit_reached` only
  when a refresh made at selection time (`LimitStore.assess`) shows a fresh,
  same-account exhaustion with a future reset, for a harness whose limit source
  is proved for that exact version. Failure to refresh, or any doubt, keeps the
  candidate. Still decided once, before start; never after a prompt.

## 2026-10-02 — The conversation view reports, it does not attribute (issue #169, F.1)

- Models used come from ledger records grouped by work type × harness × model; an
  unreported model reads `not reported` and is never replaced by the selected one;
  snapshots are display evidence only and ACP turns are a separate measure. A
  session with no ledger records falls back to its metrics, labelled as such.

## 2026-10-02 — Consults are read-only questions in a snapshot, dispatched at most once (issue #170, G.2)

- A consult authorizes (user-file grants, no nesting), reserves a durable
  request id bound to the payload digest, reserves capacity without waiting,
  quiesces the asker, and runs the target read-only in an independent snapshot
  repository. The child must be reaped before the slot is released; if that
  cannot be confirmed the slot is quarantined.
- Native-tool quiescence is sequential tool execution plus a refusal when the
  run has background processes; the snapshot's stability check rejects a tree
  that changes during capture. External targets run only in Docker read-only
  confinement; otherwise `consult.isolation_unavailable`.
- Answers are untrusted advice in a labelled envelope, validated with
  `NoEditsGuard`; receipts are text-free. Dispatch is at most once: after the
  point of dispatch a failure is recorded, never retried or refunded.

## 2026-10-02 — ACP consult initiation stays closed until an adapter proves three gates (issue #170, G.3)

- The `consult` MCP tool is offered to an ACP asker only for an exact adapter
  identity (package and version reported at `initialize`) whose capture records
  forwarding, structured permission provenance and a quiescence handshake all as
  `supported`, and for which Garuda has implemented the handshake and the
  permission-identity reader. The shipped table has no such row: both captured
  adapters forward the server but prove neither other gate, so nothing changes
  for them.
- The endpoint is a local-process guardrail (a `0700` directory, a `0600`
  socket, a per-epoch 256-bit token, the asker's process identity), not a defence
  against a hostile same-user process. The token is registered with the redactor
  before use and is never persisted, logged or passed to the consulted child;
  resume rotates it. The session is fixed by the broker; a request cannot choose
  another.
- Permissions are auto-allowed only from the structured server and tool identity
  for the live session; display titles are never trusted.

## 2026-10-02 — Consult usage rolls up once and a missing receipt reads unknown (issue #170, G.4)

- A parent's views add its consulted children's ledger records once (de-duplicated by
  record key), keeping `origin` beside the original `call_purpose`; global
  statistics sum original records, never parent rollups. By-origin groups partition
  the records and add up to the total.
- A consult row with no receipt, or a receipt without comparison evidence, shows its
  changes as `unknown`, never `unchanged`; the question and answer are not stored and
  not shown.
- A review records the independence decision with the identities that actually ran
  (launched plan after fallback, roles really consulted) beside the configured ones;
  under the default policy a shared actual identity stops the flow
  (`flow.review_not_independent`).

## 2026-10-02 — A role's agent is projected for the harness that runs, never expanded (issue #172, H.10)

- `roles.<name>.agent` (alias of `profile`) is bound after fallback selection. Native roles
  carry the definition's digest in their identity. ACP roles get a projection of
  `model.effort`, `permissions.mode` (stricter of role and agent) and appended
  instructions (a labelled context block, not a system prompt); any other explicit or
  inherited request refuses `agent.field_unsupported`, a differing effort refuses
  `config.conflict`, and undeclared native defaults are not expanded. `tools.mcp` on ACP
  roles stays refused until forwarding is separately enabled.
- A consulted native role is its definition narrowed to the consult profile (readonly,
  consult tools only, no MCP or subagents, hooks and project tools absent). A definition
  that requires a schema or completion check refuses consult admission instead of being
  dropped or enabled. The child resolves the agent against the source workspace; the
  narrowing, not the snapshot path, bounds its authority.

## 2026-10-02 — The dashboard shows agent identities, never agent text (issue #173, H.11)

- Setup lists every agent definition with its source, declared settings and their
  provenance, definition digest, static prompt digest and section sizes; a session shows
  its agent and the system-prompt digests it actually sent. Neither returns instruction,
  prompt or memory text, values are redacted, and the view is read-only. A definition that
  cannot resolve is listed with its problem.
- A qualified agent name (`garuda/build`, `project/x`) is a name, not a path, in
  `garuda agent show|prompt`; only an existing file or a definition extension selects a file.

## 2026-10-05 — Native prompt measurements bind to their sending execution (#270)

- Shared agent compilation carries the compiled name and definition digest into
  runtime configuration. Native run preparation snapshots those fields with a
  fresh execution id; each actual outbound system-message measurement records
  that binding, including inner runs without session-start events. Only hashes
  and character counts are recorded, never prompt text.
- Conversation grouping uses these recorded identities, preserving identical
  prompt hashes across executions. Missing or invalid historical bindings remain
  unattributed rather than inheriting current session metadata. The API bounds
  output to 20 execution rows and five distinct prompt digests per row, retaining
  total counts and compatibility aggregate fields.
- Native execution ids are separate from runtime handoff segments. External ACP
  outbound attribution and full #173 acceptance remain open.

## 2026-10-05 — ACP request measurements identify their sending execution (#272)

- Common ACP factories carry the selected role's existing definition name/digest
  into the adapter. Each adapter snapshots a fresh sending execution id, the
  runtime and optional definition; current session metadata never supplies a
  missing definition. External session ids can repeat across separate executions.
- The shared prompt boundary emits/persists an `outbound_prompt` measurement with
  UTF-8 request-text SHA-256, character count and source-free execution binding.
  It records an attempt before the protocol call, not proof of delivery or the
  external agent's internal system prompt. No request body enters this event.
- Conversation rows distinguish native system messages from ACP request attempts
  and explicitly report unknown external internal system prompts. Native aggregate
  fields retain their meaning. Execution ids do not replace runtime handoff
  segments; complete per-tenure provenance remains separate #173 acceptance work.

## 2026-10-05 — Prompt executions carry observed runtime-tenure references (#274)

- Shared observability helpers snapshot an active tenure's index, runtime id/kind
  and native session id only when all fields match the sending adapter. Native
  runtime annotates its EventStore before the driver; RunState copies that flat
  reference into the execution binding. ACP snapshots after identity publication,
  including bind_session following handoff. Execution UUIDs remain separate.
- The read model checks the complete recorded reference against that exact saved
  tenure. Missing or inconsistent references stay unassociated while preserving
  known execution definitions and prompt hashes. Current metadata, timestamps,
  normalized-event cursors and session ids alone do not reconstruct history.
- Tenure summaries distinguish unknown measurement/source evidence from omitted
  records outside the bounded execution window. This is observational metadata;
  it does not grant launch/ownership authority or attest log integrity.


### ACP replacement intent survives resolution (#276, child of #172)

The resolver retains whether an instruction replacement was declared at any
level. Text equality or prefix matching cannot establish append intent: explicit
replacement with an empty/default/native-prefixed body is still unsupported on
an ACP role. A child append and AgentSpec narrowing preserve inherited intent.
ACP refuses with agent.field_unsupported before launch/session creation. Native
prompt assembly and existing source-chain digest material remain unchanged.
Only appended instructions are projected as labelled task context. Actual CLI
refusal cases and child wire captures own the regression proof.


### Structural unsupported-field diagnostics in Setup (#278, child of #173)

After resolving a definition, Setup enumerates only registry-known unsupported
field names with existing provenance labels. It serves the fixed source-free
agent.unsupported_field diagnostic, not field values or detailed exceptions.
Unsupported definitions are not activated or assigned invented prompt digests.
The renderer escapes names/provenance/code. Actual HTTP and Chrome fixtures own
direct/inherited and private-body regression checks; local diagnostics stay detailed.


### Native roles execute their bound AgentSpec (#280, child of #172)

Native role binding retains the immutable definition it resolved after fallback.
CLI execution and consulted native narrowing consume the same source snapshot;
named/inherited/instruction-file changes after admission cannot replace it while
the role record retains an old digest. Conflicting explicit agent-file selection
refuses config.conflict before activation. The held AgentSpec is runtime-only,
excluded from role records/repr; ACP retains its separate projected instructions.
Native authority/activation and consult read-only narrowing remain in their
existing owners. Actual CLI/model capture and quiescence-time consult changes
own the regression evidence; no raw source body is persisted for this binding.


### Native role model selectors agree before activation (#282, child of #172)

When a native role supplies an exact model id and its agent declares/inherits a
model binding, shared admission resolves the existing trusted global alias table
and compares reasoning model ids. Contradiction or missing alias refuses
config.conflict before inference construction/session creation. Alias spelling
is not a model id. Matching ids, agent-only selection and ordinary factory
precedence remain unchanged; ACP still refuses native-only model bindings.
This is selector validation, not new transport/credential/capability policy.
Actual CLI cases and observed model factory requests own the regression proof.


### Native consult denial counts use structured evidence (#284)

- Count recorded permission refusals and explicit file-access denial results,
  never words in error bodies. `ReadFileTool` marks caught `PermissionError`
  through existing result metadata; `ToolRunner` persists only the boolean.
- Denied file accesses bypass memo storage so repeated attempts retain their
  own denial evidence. Screened permission refusals have no tool result and
  therefore are counted once. Ordinary missing-file errors contribute zero.
- This is receipt evidence, not a new policy or isolation boundary; existing
  receipts are not rewritten or reinterpreted. ACP retains its existing owner.


### Quiescence errors settle only the known predispatch consult (#286)

- Shared ConsultService maps ordinary synchronous/asynchronous quiescence
  failures to the existing source-free `consult.snapshot_unstable` refusal,
  preserving the original exception as a local cause.
- Existing predispatch settlement refunds admission and releases only that
  reservation. No snapshot or child is launched after failed quiescence.
- Typed refusals and cancellation keep their existing paths. This is not a
  generic exception cleanup over dispatch, receipt publication or unknown
  child liveness; those retain their fail-closed owners.


### Native flow activation consumes the admitted AgentSpec (#289)

- Native sequential and parallel flow steps consume the same immutable bound
  AgentSpec as CLI and consult execution through `role_agent.native_spec`.
  They do not reload the profile name from a live workspace or review snapshot.
- Actual native flow/model/record evidence exposed this missed consumer after
  the earlier bridge audit. #172 and #141 were reopened while it was repaired;
  completion documentation remains gated on the corrected flow acceptance.
- Existing model/effort, lease, readonly/no-edits, tool and completion owners
  remain unchanged. Source bodies stay out of role/execution identity records.

## 2026-10-05 — Configurable agent definitions acceptance is complete (#141)

- All Set H children are closed, including the teams bridge (#172) and
  source-free dashboard (#173). Their linked issue audits record the actual
  owner-boundary, prompt/source identity, subprocess, HTTP and Chrome evidence.
- The published design and roadmap now distinguish completed Set H from the
  separate teams-and-sessions epic. Prior entries describe their historical
  stage; they do not imply those child acceptance gaps remain open today.
- Existing limits remain: proved ACP subset only, unknown historical or vendor
  prompt provenance stays unknown, inspection excludes source bodies, and
  permission guardrails are not physical confinement. No new authority or
  runtime capability is introduced by this completion record.

## 2026-10-06 — Consult quiescence shares deadline supervision (#291)

Async quiescence and child futures use the same deadline, cancellation and
bounded reap-grace owner. Known stopped predispatch timeouts refund admission
and release capacity; callbacks resisting cancellation retain the active
request and slot in quarantine even before child dispatch. Expiration checks
before capture and dispatch refuse further work after synchronous preparation
consumes the budget. These checks do not physically interrupt synchronous
Python/preflight, and reap grace is additional bounded cleanup time. Existing
typed quiescence errors and child crash/publication owners stay unchanged.

## 2026-10-06 — Verified recovery aliases group project usage (#293)

Project recovery owns one atomic source-free alias manifest bound to the
committed private key epoch; the key and its digest never enter public reports.
Readers hold the identity lock and refuse pending journals, mismatched keys or
malformed/ambiguous aliases. Repeated epochs carry prior aliases only through
projects verified by the current recovery plan. The public usage route uses
that shared reader; pure arithmetic accepts the verified map only for project
grouping. Ledger and raw export rows retain original ids, bytes and totals.
No arbitrary previous_project_ids scan or path matching grants report identity.

Pending recovery journals require an explicit epoch, key digest and alias map.
The staged or published key must match before applying session changes.
Historical unbound journals refuse mutation and remain available for operator
inspection; no epoch or alias authority is inferred from a path or existing key.

### 2026-10-06: ACP consult denial receipt authority

ACP consult children count persisted per-operation broker `deny` records in
their receipts, beside native structured permission evidence. Child failure
and answer/error prose alone do not count. The existing Docker-only boundary,
receipt schema and unchanged source snapshot remain the owners of isolation
and evidence; no vendor self-report or new inference transport is introduced.

### 2026-10-06: one admission capacity slot per native or confined ACP consult

The consult service owns admission before capture and lends that issued slot
to the native or confined ACP child, whose planned session id is the holder. The standard guard
validates live issuing-store/object/process/epoch authority and takes the
snapshot lease without reserving twice. A durable source-free loan marker
blocks fresh-store and late cleanup release until the issuing owner finalizes
a completed borrow after receipt publication. Unknown cleanup quarantines the
root and retains ownership; abandoned loans require operator cleanup, with no
automatic reclaim or hostile same-process Python protection claim.

## 2026-10-07 — Starter examples and first-run authority prerequisites (#309)

The reconnect project has one canonical ordinary-code source under
`examples/workflows/reconnect/`, packaged as installed package resources with
an explicit package initializer so editable installations also support reads.
`garuda starter example reconnect DIR` exclusively creates a new selected
directory outside existing repositories and refuses linked parents. It performs
local Git initialization with repository-directed environment and global hooks
and configuration excluded; it never installs a harness, supplies a model, or
claims an agent produced the example. Existing retry tests do not prove the new
status feature; users request deterministic transition checks with their change.

The fresh ACP setup path retains `garuda init`'s read-only scout and the existing
Docker confinement requirement. Static starter readiness exposes a missing
confinement image or Docker executable without a probe; runtime preflight still
proves confinement. Host no-edits detection never silently replaces a read-only
ACP boundary. Starter naming and the five journeys reuse role/flow owners;
recipes remain custom prompt sequences with their existing whole-recipe lease.

## 2026-10-08 — Review aliases use the admitted trusted registry (#310)

Role resolution retains its non-executing trusted runtime registry as transient
`RolePlan.identity_registry` evidence, excluded from persisted record, repr and
equality. Fallback selection and bound agent replacement preserve that evidence.
The shared review owner resolves configured primary, fallback and consult
references to canonical runtime IDs, retaining the active selected plan and
actual launched/consulted evidence. Exact runtime/model pair comparison and
harness-default model semantics are unchanged.

Unknown or disabled references cannot prove required independence and produce
the existing `flow.review_not_independent` refusal with a resolution reason.
Explicit waivers stay `policy: waived`; an unresolved configured set is null
with decision unknown and a diagnostic, while actual identity evidence remains
visible. Readiness consumes this same owner through its resolved role plans;
no second starter algorithm, discovery, login or model call is introduced.

## 2026-10-08 — Read-only Starters dashboard boundary (#314)

The Starters HTTP library, detail, POST preview and selected result routes
delegate to the same installed catalog, compiler, service and evidence readers
as the CLI. Preview selects bounded field data and a canonical operator-allowed
workspace index; it cannot submit runtime/flow/catalog definitions or grant
cross-project context. Token, Host, Origin, body limits and existing source and
private-store authorization remain the enforcers. Read-only contexts retain
the allowlist without activating LiveRuns. An attached LiveRuns owns the same
index list used by config and preview, including an explicitly empty allowlist
that must never widen to the current directory. Reads and previews allocate no
session/queue/lease, start no subprocess/model/discovery, and write no store bytes.

The browser copies the exact quoted CLI command and invalidates it when inputs
change. Recorded process/work/outcome, review, verification and selected-session
coverage remain separate; historical artifacts and acceptance receipts do not
probe the current workspace. Implementing a validated plan opens an explicit
follow-up form, never launches. Equivalent commands use the ordinary CLI and
produce legacy records without structured starter provenance; the result panel
discloses that absence instead of hiding the run or inventing source evidence.
Only `garuda starter run` recompiles and persists that starter record. P2
introduces no HTTP start route or flow-check
phase and can land independently of P1b; P3 execution stays separately gated.

## 2026-10-08 — Keep supported MCP dependencies importable

The declared dependency range caps Pydantic below 2.14, which removed
`eval_type_backport` imported by the supported MCP 1.19 release during package
initialization. A clean environment reproduced the import failure with MCP 1.19,
Pydantic 2.14 and pydantic-settings 2.15; changing only Pydantic to 2.13.5 restored
the client, HTTP transport, server and settings imports. Measurement constraints
also pin Pydantic 2.13.5. This bounds user installs as well as the CI gate; raising
the cap requires a verified MCP upgrade and both transport contracts, rather than
patching vendor internals or suppressing MCP collection failures.

## 2026-10-16 — Flow checks finalize under the retained parent owner (#313)

Public `flow run --check` freezes user-request and authorized configured checks
before admission. `build-review` selects authorized configured checks
automatically; planning starters do not. The parent flow keeps its mutating
workspace lease and heartbeat through complete step evidence, final-candidate
pinning, supervised check cleanup, immutable receipt commitment and strict
terminal metadata publication. Review, execution outcome and verification stay
separate. No selected checks remain unavailable; unsupported supervisors refuse
checked-flow admission. The Linux backend never substitutes a weaker host runner.

Cancellation with proved descendant cleanup publishes terminal cancellation
receipts before ordinary lease release. Lost or uncertain activation, cleanup or
publication retains quarantine. Resume validates a complete published commitment
or classifies the durable unfinished phase read-only; it never launches, signals
or infers a check from completed flow steps. A possibly launched or incompletely
published check therefore requires reconciliation instead of automatic replay.

## 2026-10-21 — Keep tool and launch authority at their existing owners

Restricted JSON-RPC clients may select tasks and admitted agent names, but cannot
change the operator's workspace/backend, Docker host/image, agent directory or MCP
config. An explicit agent allowlist or permission ceiling enables this restriction;
matching configured values remain accepted. MCP config selection can authorize
host subprocesses, so it must not become request-owned in a restricted service.

Discovered targets enter ToolRunner's ordinary screening and execution lifecycle;
wrapper permission checks do not replace target hooks, validation or accounting.
Parallel eligibility is decided again after hooks. Binary tools use the
Environment.read_bytes protocol under the backend's text-file path policy.
Permission rules normalize lexical path spellings against an async-run-local
executing workspace root, restoring the prior binding on exit; shared permission
engines cannot overwrite another run's root. Symlink targets and broad shell results retain the documented guardrail limits.
Persistent-shell cancellation closes the owned process group before releasing its
command lock; the next command gets a fresh shell, and unconfirmed cleanup refuses
reuse. No permission check is described as a confinement boundary.

## 2026-10-22 — Path policy scope and explicit access refusals

Relative path patterns apply to workspace-relative lexical and physical paths,
including alternate spellings of symlinked workspace roots. Host ancestors of an
in-workspace file do not participate in relative pattern matching. Explicit
absolute patterns and outside-path screening retain their scope.

Workspace backends raise `WorkspaceAccessDenied` for their own access policies;
OS `PermissionError` remains an ordinary tool failure, not policy-denial evidence.
Lazy dispatch binds the selected tool to one screened call without changing the
run's direct tool inventory. Persistent shell cleanup retries unproved exit,
closes retained pipes after confirmed exit, and signals process groups only while
the shell has no recorded exit status. These remain runtime guardrails, not confinement.

## 2026-10-22 — Raw shell refusals survive lexical uncertainty

Permission screening enforces path tokens and hard root/home-removal refusals
from original command text independently of best-effort comment interpretation.
This deliberately permits conservative refusals for denied paths in comments.
Fallback shell lines split on literal newline only. Permissions, evidence segment
splitting and read-only inspection share one lexical quote/escape implementation;
none is described as a complete shell parser or confinement boundary.

Managed tmux panes launch Bash without startup files, with history expansion off
and no user history file. Completion framing evaluates the safely quoted original
command before its separate marker, so a framed command reaches the pane inside
single quotes and no later pane-state change can expand `!`; framed commands need
no history approval. Smart-mode raw-key requests (`marker_polling: false`) go to
whatever is running in the pane, so their history references require approval
even behind allow prefixes. Panes require tmux 3.2 or newer (`new-session -e`);
start refuses an older reported version instead of failing on an option error.

## 2026-10-22 — Adapter identity for proven role options

Built-in Claude Code and Codex manifests parse the adapter's own `--version`
output, so launch binds role model/effort options to the version discovered for
the executable it runs. Before the first prompt, the version the agent reports
at ACP `initialize` must equal that discovered version, or the role refuses
with `role.adapter_mismatch`. Starter readiness runs nothing, so for a manifest
that probes its version it reports the option proof as checked at launch
rather than refusing on the manifest's declared placeholder.

Adapter subprocesses receive `USER` beside `PATH`, `HOME` and `LANG`. It names
the account and carries no credential; Claude Code on macOS needs it to find
its own Keychain login. Garuda still never reads, copies or forwards vendor
tokens or provider API keys.

## 2026-10-22 — A resume never completes an unapproved review

Flow resume skips steps with receipts, but a reviewed step counts as finished
only when the flow recorded `review_approved`. An invalid review, changes still
requested after the last round, or a reviewer that never ran stops the resume
with `flow.review_unresolved`; it is never replayed or treated as reviewed.
Reviewer prompts state the exact block format the parser accepts, and the parser
stays strict instead of guessing at Markdown or prose.

## 2026-10-23 — External roles run in an authorized harness mode

An ACP role may name one of its harness's own permission modes (`harness_mode`,
or `garuda run --harness-mode` for one run). Each mode has a minimum Garuda
ceiling: a mode that cannot write needs `readonly`; one that edits the
workspace and asks for anything else (Claude Code `acceptEdits`, Codex
`workspace-write`) needs `smart`; one where the agent's own judgement decides
what to ask (Claude Code `auto`, Codex `agent`) needs `auto`; one that approves
everything needs `yolo`. The ceiling is the stricter of the role's and the run's. A no-edits
step admits only a mode that cannot write. Anything above the ceiling, or a mode
Garuda cannot classify, refuses before launch.

Without a named mode, a proven adapter gets the mode its step allows (Claude
Code `acceptEdits` and Codex `workspace-write` for `smart` edits; `default` and
`read-only` for no-edits). Garuda never selects a mode that approves everything,
and an unproven adapter keeps its own default. Modes are proven per adapter
version by selecting every advertised value without a prompt. The mode that ran
is recorded on the session. A harness mode is the vendor's own control, not
Garuda confinement.

An external harness's `usage_update` is recorded as a ledger snapshot (context
occupancy, a harness-estimated cost, a reported model); it is never summed or
counted as a turn. Claude Code and Codex login is read from each CLI's own
status command, and only the conclusion is kept.

## 2026-10-24 — Inference transports leave MCP execution to Garuda

The LiteLLM adapter passes ordinary function schemas and returns model tool
calls; Garuda owns their permission checks and execution, including MCP tools.
It sets LiteLLM's private `_skip_mcp_handler` integration flag to bypass that
library's separate MCP gateway. LiteLLM 1.106.2 otherwise imports MCP 2-only
types even for ordinary functions, breaking the supported MCP 1 transport.

The supported LiteLLM minimum is 1.87.0, a verified version that consumes the
flag before building provider requests. Real local HTTP completion and SSE
tests cover schema forwarding, returned tool calls and absence of the flag on
the provider wire. Pinned and newest dependency jobs must retain this proof
because the flag is an upstream integration detail.

## 2026-10-24 — Foreground completion waits for operation publication

A foreground starter projects terminal completion only when its bound launch
intent has published the terminal phase. Parent completion metadata can precede
that publication and does not alone finish the operation. Stale admitted reads
remain nonterminal; a missing or unproved owner retains uncertainty. Status
reads project existing evidence without advancing intents or replaying work.

## 2026-10-24 — Quota continuation is an opt-in, evidence-gated flow owner

Only sequential CLI flows admitted after `garuda recovery enable` can enroll a
settled Codex quota stop. Standalone chat/run, protected or dashboard-owned
flows, parallel groups, Claude, and older half-finished flows remain outside
this boundary. The private operator store and exact marked user-cron block are
not project-authorized state. Cron runs at minute 27, dispatches at most one
flow per tick, and depends on the host being awake and the absolute installed
Python/Codex paths remaining available. The wrapper retains the current Python
entrypoint instead of resolving a virtualenv symlink to an uninstalled base
interpreter. `GARUDA_RECOVERY_ROOT` is the durable operator environment choice
for both future flow enrollment and controls; `--root` selects only one control
invocation. The installed wrapper preserves that environment override and also
passes its selected absolute root to `tick`. Disablement prevents future automatic
dispatch; pending cancellation is separate and neither operation signals live
work.

Automatic dispatch requires a fresh read from the proved official Codex
account/rate-limit interface (`0.159.3` or `0.163.0`), the admitted account and
version, affirmative ordinary-use availability, and every reported window
below exhaustion, including a weekly cap. Missing or temporarily unavailable
quota evidence keeps the record waiting with its reason and next check. Resume
probes again after the durable dispatch reservation; quota consumed in that
race returns to waiting without step launch. Changed account/version identity,
configuration/source facts, workspace checkpoint, receipts, or ownership
blocks execution. Loss of a dispatch owner becomes `uncertain` and never
authorizes replay.

The existing flow engine remains the execution owner. It captures admission
facts and settled continuation/review checkpoints under its retained lease,
then resumes through the ordinary service with existing operation, workspace,
capacity, role, receipt, review-independence, and review-budget guards. Existing
edits and completed steps remain; a pending reviewer does not rerun its coder.
Continuation supplies saved flow and workspace context only—never a claim of
restored hidden model state, transcript replay, or repeated completed actions.
CLI status, flow show, and web flow detail project persisted reason/next-check
evidence without probing quota or launching work. The shared session Stop path
and `recovery cancel` revoke the same pending record, but cannot cancel a
claimed/running continuation. With recovery enabled, owned/check-protected,
dashboard-owned, and parallel flows publish `unsupported` recovery status
rather than silently disappearing from the feature boundary.

## 2026-10-25 — Quota evidence matches Codex execution and prompt dispatch

Quota-managed Codex flows select their admitted official CLI through the
documented `CODEX_PATH` option of the proved `codex-acp` 2.1.1 adapter. The
read-only quota probe and the adapter use the same minimal environment;
ambient `CODEX_HOME`, API keys and vendor tokens are not forwarded. This avoids
probing a PATH-selected CLI while executing the adapter's bundled CLI or
another account context.

The engine refreshes quota after step inputs and review admission, before an
execution intent. The ACP entry also refreshes immediately before prompt
delivery, after startup and option negotiation. Missing availability waits;
changed account/version identity refuses. A waiting check that launched no
prompt can close its idle adapter and retain the pending step without consuming
a review round. Concurrent tick failure may update only its own dispatch token;
it never adopts a competing tick's reservation token.

ACP cleanup proves absence of live members in its issued process group, with
bounded TERM/KILL escalation even when the leader exits first. Missing group
identity or closure evidence retains quarantine. This is a cleanup guardrail,
not confinement or proof about already detached daemons that left the group.
Protected owned-process-tree flows retain their separate supervision boundary
and remain unsupported by automatic quota continuation.

## 2026-10-26 — Recovery installation is observed separately from enablement

The scheduler publishes enablement only after reading back the exact managed
cron entry for the selected private root and observing an owner-only regular
executable wrapper. Disablement precedes removal and removal is read back before
success is reported. Status keeps persisted `enabled` separate from observed
`installed`, with a `reason` for missing or mismatched installation; comments
alone never establish installation. Status does not execute the wrapper, prove
interpreter availability, query quota, or rewrite enablement on drift. Failed
installation leaves disabled settings, and the CLI exposes bounded, redacted OS
stderr. Existing flow continuation, account/version and ownership gates remain
authoritative. A native macOS scheduler and periodic tick health remain separate
work.

## 2026-10-26 — Model streams preserve provider terminal metadata

`StreamDelta` carries optional `finish_reason` and `status` values reported by a
provider. LiteLLM streaming emits them independently of content, tools and usage,
including on empty terminal chunks, and assembled streaming responses retain the
latest non-null observation in `ModelResponse.raw`. Ordinary responses publish
the same keys. Missing values remain explicitly unknown; Garuda does not infer a
reason from response content, tool presence, stream exhaustion, or its synthetic
done marker.

The fields are additive and default to `None`, so existing stream implementations
and positional `StreamDelta` construction remain compatible. The native agent
loop continues to use `Model.complete()`; live native loop streaming remains a
separate feature.

## 2026-10-27 — Ordinary subagents preserve accepted typed results (#357)

An accepted native child output crosses `invoke_subagent` in a versioned,
bounded `ToolResult.metadata["child_result"]` envelope and in deterministic tool
message JSON. The completion owner creates validation provenance only after the
schema and every configured completion gate accept; invalid repairs, failed
children and verification rejections expose no output. The envelope binds the
schema dialect/digest and producer session/profile/definition identity.

Values are inline up to 8 KiB and the current parent output budget. Larger
canonical JSON is atomically published into the existing parent-owned tool
output buffer only when the parent admitted `buffer_slice`; its reference binds
parent and producer identity, byte count and SHA-256. Resolution checks those
fields and canonical JSON on the ordinary receipt-aware `buffer_slice` path,
and exact character-range slices make one long line retrievable. Each frame is
sized in UTF-8 bytes against the live parent budget and cannot be recursively
buffered. Missing storage/tooling, failed integrity or publication failure is an
explicit unavailable/error state, never a clipped value or invented reference.
`ToolRunner` persists only this validated metadata contract.

Changed-file claims use a baseline captured immediately before that child and a
delta from the actual root-selected workspace kind. Preexisting dirt remains
separate; non-repository, non-local and unreadable workspaces stay explicit. A
Docker child requires the environment's proved host bind root; absent host
identity remains unavailable and never falls back to container `/workspace`.
Existing delegated permissions, admitted tools, launch/depth/turn/deadline
budgets, handoff modes, textual summaries and sibling traces remain authoritative.

## 2026-11-06 — Web results carry the delivered source's provenance (#377)

`web_fetch` keeps its connection path unchanged: the pre-flight SSRF check, a
re-vetted redirect on every hop and a connect pinned to the vetted address.
Provenance is read from the response that path delivered, so the final URL is
the last vetted hop rather than the request. Results start with a short source
block and return the same facts in `ToolResult.metadata["web_source"]`: requested
and final URL (userinfo removed, 2048 characters at most), status, declared
content type, charset and where it came from, lossy decoding, retrieval time,
`Last-Modified` (unparseable, absent, or overflowing during UTC conversion stays
unknown, never the retrieval time),
received body bytes and SHA-256, and completeness. Page-controlled text (the
title) comes after the observed fields and the block ends by marking the page as
data. The text that follows is unchanged from earlier releases except for
extraction fixes (inline word breaks, `<pre>` indentation, `<meta>` and BOM
charsets) and new markers for a body clipped by the raw read limit or shorter
than its `Content-Length`.

Decoded lone surrogates are replaced before extraction and UTF-8 byte accounting,
with `lossy` set. HTML charset sniffing accepts only a `charset` attribute or the
content charset of a `http-equiv="content-type"` declaration; meta-declared
UTF-16/32 means UTF-8. Descriptions containing `charset=` are not declarations.

Completeness is `partial` for any of those cuts or a `max_bytes` clip. The
omitted size is exact only when the whole body arrived; past a clipped body it is
unknown. The result also supplies `artifact_source` (identity = final URL) so the
artifact read model stores the same completeness. `_blocking_fetch` keeps its
`(error, text)` contract for dashboard grounding.

`web_search` uses exactly one provider per call — SerpAPI when its key is set,
otherwise DuckDuckGo — and records provider, retrieval time and result count. A
provider failure is an unavailable result; there is no silent fallback or
blending. Snippets remain provider text, not page content.

## 2026-11-10 — Reuse rendered web evidence within a session (#439)

Extend #377's `web_source` record and source header in their existing owner.
Heading-delimited sections use zero-based, half-open character ranges into the
rendered body, excluding headers and truncation markers. Titles and the section
inventory are bounded (300 characters and 128 sections); clipped titles and
omitted sections are explicit. Each delivery records per-section returned and
omitted characters. A source body cut short leaves its final boundary and
omission size unknown. The validating redirect handler records every vetted
hop's URL/status, with a hard five-redirect limit; domain and SSRF checks and
pinned connects remain authoritative.

Rendered-body retention is opt-in (`retain: true`). `tools/web_store.py` owns
session-keyed process-local snapshots addressed by the digest of the extraction
and its provenance. The store caps snapshot, session, and global bytes/entries,
including serialized provenance, with LRU eviction and bounded tombstones.
`web_fetch` accepts exactly one URL or reference; references support section
selection and character offsets, plus `sections_from` (default zero) to list
up to 16 section titles/ranges with a visible next cursor. Inventory discovery
uses tool content because arbitrary `web_source` metadata does not reach the
model or CLI run output. Inventory windows do not change body selection.
References recalculate delivery completeness and never refetch on a miss.
Current domain restrictions still apply to every recorded
URL; clipped URLs or unknown redirect evidence refuse restricted admission.
Snapshots do not survive process exit. This needs no workspace command or
interpreter and keeps Docker/remote execution ownership unchanged.

Dashboard grounding calls the existing `_fetch_page` owner, saves the shared
header, and adds `web_source` to its existing `Source` record. `_blocking_fetch`
keeps its `(error, bare_text)` contract. A committed four-page HTML corpus with
independent expected text/section ranges measures extraction fidelity offline;
the HTTP transport tests exercise urllib validation with in-memory sockets.

## 2026-11-06 — Reviewed notes retain provenance and retrieve on demand (#371)

- Ledger v2 adds optional evidence references, workspace-relative source SHA-256
  versions and confirmation time, supersedes and expiry. The existing opaque
  project identity binds both scopes; user-scope retrieval stays within its
  originating project. Lost project keys refuse replacement when note ledgers
  exist, even without persisted sessions.
- `core/project_identity.py::environment_project_path` binds Docker/remote
  notes to the owner's mount mapping instead of the shared `/workspace` path.
  `RemoteEnvironment` carries that optional mapping like `DockerEnvironment`;
  an absent mapping refuses notes access. The run-side ledger uses this shared
  resolver; source bytes continue to come from the active Environment.
- Explicit v1-to-v2 read-time migration preserves legacy proposal digests and
  unknown provenance. Reads do not rewrite records; subsequent journal/decision
  writes publish v2. New provenance participates in the reviewed digest.
  Root-task duplicates retain their original proposal/decision, ignoring only
  observation time when the evidence versions are unchanged.
- `memory search` and `remember(action=search)` share bounded lexical retrieval
  of accepted ledger decisions. Output is labelled data (2,000 characters/five
  notes by default; hard maxima 4,000/ten), with explicit omission. Source checks
  use the active Environment, at most eight distinct regular files of 1 MiB
  each, using existing shell utilities and byte reads, never a workspace Python
  dependency or host-side substitute for Docker/remote files. Size is observed
  before the existing byte read; a size change during the read stays unknown.
- Model-named source paths pass the run's permission screen as a `read_file`
  call on the same path before any is observed. Proposing refuses the whole
  proposal (`memory.source_refused`) on a refused source and runs nothing for
  any source; search never prompts, and a non-allowed path stays unknown without
  being observed. Without the run's permission engine, sources are refused.
  `garuda memory search` is the user's own terminal command and is not screened.
- Editing the memory file is the removal path, so search also requires the
  note's `garuda-note` marker in the owner's memory file: an absent marker or
  file is stale (removed), an unreadable or linked file unknown.
- Source changes/deletion, expiry and accepted supersession are stale; absent,
  refused or exhausted evidence stays unknown. Shared source paths with distinct
  active note text are possible conflicts, not inferred semantic contradictions.
  Current source and user instructions remain authoritative. Ledger scanning is
  linear; manual memory lines and raw transcripts are not indexed. Existing
  prompt loading and terminal-only human acceptance remain unchanged.

## 2026-11-06 — Foreign instruction discovery grants no authority (#374)

The existing `agent show` API/CLI exposes an opt-in instruction-source report.
This slice maps only repository-proven text sources: `AGENTS.md`, `GARUDA.md`
and `CLAUDE.md`, plus explicitly configured memory/instruction paths. Final
native static prompt sections determine load status and order, preserving all
default loading, inheritance bounds, prompt caps and activation refusals.
The resolver retains structural ignored legacy keys and effective instruction
references without values or a second source read. Inspection reports bounded
discovery, contained file aliases, duplicate bytes/identity and overlapping
different text; semantic conflicts and external harness loading remain unknown.
Foreign executable configuration is always not imported. No subprocess,
workspace interpreter, vendor settings/credentials, trust grant or runtime
activation is introduced; directory symlinks are not traversed and unsafe or
incomplete sources remain refused/unknown.

## 2026-11-06 — MCP servers declare readiness and reconnect only proved losses (#372)

An MCP entry may set `required: true`; the default stays optional. Every server
starts concurrently in its own owner task behind one startup barrier
(`MCP_STARTUP_DEADLINE`). A server not ready by the deadline is stopped, never
left to register tools late. A required server that is not ready closes all
servers and raises `McpStartupError`, a `ConfigError`, from the shared
`build_toolkit` path before any prompt work; an untrusted project server marked
required refuses like one a profile names. A non-boolean `required` counts as
required so a typo cannot drop a critical server silently.

Per-server state (starting, ready, failed, reconnecting, closed) with a
redacted reason, counts and timestamps is a pure read of manager memory, shown
by `garuda mcp list` and recorded in session meta as `mcp_servers`; it never
probes a server.

Only a stdio read stream ending by itself is a proved connection loss. The
owner relaunches the configuration admitted at startup at most
`MCP_RECONNECT_ATTEMPTS` times per run with capped backoff (a relaunch that
connects and exits again spends the same budget, so a crash-looping server
ends failed), and only while its source entry still has the same `spec_digest`
and, for a project server, the trust grant still holds. Remote transports are not reconnected. A call in flight on a
lost connection fails with the transport's error and is never replayed; calls
while the server is not ready fail without being queued. Admitted tool objects
keep their effect and trust; schemas refresh in place, tools the server drops
refuse, and newly listed tools wait for a new run.

## 2026-11-06 — MCP context reads share admitted sessions and global effect authority (#373)

Resource and prompt access defaults to off. A server entry in the user-owned
global MCP config may opt into `context_access: [resources, prompts]`, together
or individually. Project entries cannot self-grant or inherit this read-effect
authority on a name collision, even after launch trust approval. The generated
context tool is an identity-trusted read-only `McpRemoteTool`, so existing
toolkit assembly, permissions, collection selectors and lazy dispatch apply.
No extra server, workspace command or interpreter is launched for discovery.

Lists and retrieval run only through an already-ready owner's current session.
Capabilities are refreshed on reconnect; absent interfaces explicitly refuse.
Retrieval accepts exact identifiers from the first bounded listing page; Garuda
never dereferences resource URLs or filesystem paths. Changed connections
discard late results; disconnected calls fail immediately without replay.
The global interface grant covers the selected server's current catalog, not a
per-resource immutable content grant or a proof of server behavior.

Only bounded text and whitelisted metadata are returned, labelled untrusted data
with server, connection, calling session and trust scope. The view is capped at
40 entries/blocks and 16 KiB, with partial coverage for omissions. Shared
artifact capture receives source facts; upstream completeness and omitted
source bytes remain unknown. Resources/prompts are never auto-injected into
the system prompt. Pagination, templates, subscriptions and binary/embedded
content delivery remain unsupported; the SDK still decodes transport responses
before Garuda projects them, so this view bound is not a transport memory limit.

refuse, and newly listed tools wait for a new run. A server the startup barrier
stops is stopped before its verdict is published, so a handshake that finishes
in the same instant can never mark it ready.

## 2026-11-18 — Model cancellation retains earlier billed attempts (#503)

The native transport carries earlier attempts through cancellation. Only a
dispatched request gains an interrupted attempt at the LiteLLM boundary.
The first streamed chunk carries any known retry records before live text
delivery. Streaming fallback combines its prior stream attempts with the
fallback's attempts before settling the run-tree reservation.
Settlement charges a trailing interrupted active attempt the larger of its
reported tokens and its own reservation, in addition to earlier attempts'
reported tokens and missing-attempt estimates. The reservation increase counts
as estimated usage even when prior usage already exceeds one reservation.
Known dollars remain charged and final cost remains unknown. The existing
whole-call reservation floor still applies after per-attempt settlement.

## 2026-11-06 — Preserve logical-call usage through retries and failures (#406)

- Model responses and original raised exception types carry `attempt_usage` and
  known `usage` subtotals. Stream snapshots update one attempt; fallback is a
  separate attempt in the same logical call. Retry policy remains unchanged.
- Missing telemetry stays unknown. LiteLLM's normalized zero token defaults are
  ambiguous and withheld; explicit raw dictionary zeros remain known. Reported
  cost survives absent token usage, with no inferred provider prices.
- The timed loop boundary and auxiliary accounting emit one event per logical
  call: `model_response` on success, and `model_call_failed` with
  `outcome: failed` and per-field unknown coverage on failure, so transcript,
  trajectory, export and runtime readers never see a failed call as a reply. Existing event identities make ledger replay idempotent.
  Known subtotals and unknown coverage coexist in aggregates and usage views;
  ordinary legacy model responses need no new fields. Context gauges use the
  final request's usage rather than repeated-prompt spend totals.

## 2026-11-06 — Opt-in live model output through the native loop (#389)

- Live output is a view of a model call, not a different call. With a
  `model_delta_consumer` on `DefaultAgent.run`, `_timed_complete` streams through
  `model/streaming.py`, which assembles the same `ModelResponse` as `complete()`;
  tool calls are parsed and dispatched only after the terminal chunk. Without a
  consumer the loop is unchanged. Interfaces do not attach one yet.
- A stream that fails or ends without its terminal chunk is replaced by exactly
  one `complete()`; fragments are never dispatched or replayed, and both attempts'
  usage is counted once. The consumer receives `discard`; the fallback answer is
  rendered from the `model_response` event, not re-sent as deltas.
  `ContextOverflowError` goes to the existing shrink path without fallback, and
  cancellation propagates with no fallback, dispatch or replay.
- `model_response` records `live_coverage` (`streamed`, `fallback`,
  `not_streamed`), a bounded `stream_error`, and `live_consumer_error` when a
  consumer raised and was detached, separately from `outcome`.

## 2026-11-07 — The advisor is a consult, its advice is steering data (#385)

An agent's optional `advisor.role` is asked only when it is one of the run's
granted consult targets, so admission, snapshot isolation, its read-only
profile, deadlines and receipts stay with the consult service. The first
checkpoint is the steering's existing repeated-failure streak; the answer is
queued between turns as labelled advice that cannot grant permissions,
verify work or replace review. Notes are capped per run and deduplicated, and
a failed or busy advisor changes nothing. Plan-ready and candidate-ready
checkpoints, and spend shared with the run-tree gate, are follow-ups.

## 2026-11-10 — Advisor checkpoints preserve completion and lifecycle ownership (#385)

- Definitions may select `repeated-failure`, `plan-ready` and `candidate-ready`;
  omission retains repeated-failure only. Unknown selections refuse at load.
- Planning uses successful nonempty todo/goal-plan signals, once per run.
  Candidate-ready uses the first terminal submission (or ungated tool-free
  completion), before verification. A delivered note defers that submission
  once for one ordinary budgeted turn; completion and independent final review
  retain their existing authority.
- Literal evidence citations are checked against the bounded brief or bounded
  shell existence checks through the existing Environment. No workspace
  interpreter is added. Uncited notes spend no delivery allowance; this check
  establishes citation presence, never correctness or verification. The check
  and deduplication read the answer extracted from the consult envelope (line
  quoting and HTML escaping undone); the model still receives the labelled
  envelope.
- The existing consult service owns admission, snapshots, deadlines and receipts;
  the existing steering queue owns advice. Consults remain awaited, close with
  their run, and recheck cancellation/deadline/turn limits before delivery. A late
  answer cannot queue a note or restart a cancelled run, even if a dependency
  returns after cancellation cleanup.
- Run-tree spend charging for advisor calls remains out of scope pending the
  shared spend-gate work; ordinary consult accounting remains in force.

## 2026-11-06 — Every approval answer is bound and rechecked at the broker (#375)

The session broker binds each parked request to a digest (id, session,
action, family, runtime, ceiling fingerprint, expiry, and the file channel's
nonce once published, so the listed digest is the audited one) and the ceiling source,
and records them with the outcome. An allow from any channel — terminal,
dashboard chat, headless answerer or file — is honoured only if the request
has not expired and the ceiling fingerprint is unchanged; an answer naming a
digest must match it. Responders report non-answers as a falsy `Unanswered`
(timeout/disconnected), never as a truthy enum, so any caller unaware of it
still denies. An owned role's control socket carries the non-answer to the
worker's broker as a "no" plus its outcome, and a worker that cannot parse
the reply denies. Cancellation is recorded as `cancelled`. Dashboard chat answers
must echo the ask's owner and digest. ACP requests record
`acp-request:not-screened`: Garuda's ceiling does not confine vendor tools,
and the record does not pretend it does. Direct `session/approve` on Garuda's
own ACP server still answers by id without the broker (tracked as residual).

## 2026-11-06 — Reviews bind to a frozen candidate packet (#362)

Each review round freezes a packet from the reviewed step's own receipt and
session records: candidate workspace version, recorded changed files (or
`unknown`, never empty), reviewer role, plan and no-edits posture, and a
digest recorded with the round. A workspace that differs from the candidate
before or after the review stops the flow with `flow.review_stale_candidate`.
Session meta records `delta_changed_total` beside the cut `delta_changed`
list, and a cut list is never reported complete (`null` when no total was
recorded). A candidate version that is unknown or cannot tell workspaces apart
(outside a git work tree) leaves the binding unenforced; the packet and prompt
say so, and a review that must be independent stops with
`flow.review_candidate_unknown`.
Reviewers may return a strict version 2 structured review; invalid structured
findings stop the flow and never approve, and the legacy line format is parsed
exactly as before. Effective-config and check-receipt evidence are #421.

## 2026-11-07 — Review packets show the real loader's view of changed config (#421)

For each changed `garuda.yaml` or `.agent/agents/` / `.garuda/agents/`
definition, the review packet records what the ordinary loader makes of the
candidate: loaded with an effective-config digest, project-supplied keys and
values withheld because the project file is untrusted, or the loader's
refusal. An outcome is attributed only to the file the loader actually read:
a nested `garuda.yaml` is `not-loaded`, and a definition outranked by a
same-name one (`.agent/agents` before `.garuda/agents`) is `shadowed` with
the winning path. This is parsing and resolution only; nothing runs. It makes a field the loader rejects or ignores
visible to the reviewer instead of only the author's text.
The block reads the same change list as the packet, so it is `complete`
only when that list is whole: a cut list makes it incomplete and a list of
unknown size makes it unknown (`complete: null`), with a reason and no total.

## 2026-11-06 — One spend gate per native run tree (#363, #405)

`--max-run-tokens` and `--max-run-cost-usd` create one `SpendGate` at the root,
carried by reference to native subagents like `DelegationBudget`. The main loop
and `model/accounting.complete` (summarizer, buffer_query, contract, verifier,
critic) admit before sending and settle afterwards, failed or not. Tokens are
reserved under a lock, so concurrent calls cannot reuse one remainder. Dollars
are a post-response stop, not a prepaid maximum. Unknown cost is never zero:
under a dollar-only cap the first completed unpriced call stops further
admission with a reason saying the cap cannot be enforced for that model
(pricing is only learned from a response, so this cannot be refused earlier).
A call that raised before reporting usage (a context-overflow rejection) is
not an unpriced call: it releases its reservation and is counted apart as
failed without usage, so overflow recovery still runs under a dollar cap.
A completed call that reports no token count at all is charged its reservation
estimate (`estimated_token_calls`), so a missing usage report cannot disable the
token cap. Rigorous mode creates the gate before its plan phase: plan, every
build round and the critic all admit against it, and a refusal in any phase ends
the run with `spend_limit`. The root runner records the final gate snapshot as
session meta `spend_gate`. A cap that cannot bound spend (tokens below 1, a
cost that is not a finite amount above 0) is refused before any runtime is
selected, and either flag on an ACP runtime is refused (exit 2) because Garuda
does not see that agent's model calls. Defaults stay unlimited. Collection
workers now share this gate as described in the 2026-11-12 collection decision;
their own ledger remains an additional limit. The original consult-child
exclusion is superseded by the #385 decisions below; failed-attempt usage is #406.

## 2026-11-06 — Resumed runs continue the source tree's spend (#407)

A resumed run is the same work continued, so caps given to it cover what the
source already spent. The root runner records the gate snapshot (children
included) as session meta `spend_gate`; a resumed run with caps inherits it and
records `spend_inherited`. A source without a snapshot has unknown prior spend:
it counts as an unknown-cost call, so a dollar-only cap refuses admission, and
prior tokens are reported as not inherited. Fresh runs start at zero. Turn and
deadline budgets are unchanged on resume.

## 2026-11-06 — Search bounds production in the environment shell (#367)

grep and glob keep running rg/grep/find through `Environment.execute`; no
interpreter is required in the workspace. The command is wrapped so `head`
stops the producer after one page plus a look-ahead line or 512 KiB, and the
producer's exit status is emitted as a final marker line: its absence proves
the result is partial, so totals are exact only when the producer finished.
Output is sorted by path: rg sorts itself, and the grep fallback greps a
`find | LC_ALL=C sort -z` file list through `xargs`, streaming so `head` still
stops it early (listing or grep errors still fail the search). Cursors bind the
search options, workspace root and a digest of the claimed earlier results; any
change is refused as stale. Glob still sorts the full
listing, so only its capture (not traversal) is bounded.

## 2026-11-06 — Opt-in host Python outlines are partial source evidence (#366)

`read_file` accepts `outline=true` for Python AST metadata, leaving ordinary raw
and offset/limit reads unchanged. The tool reads through `Environment.read_file`
and parses the returned text on the host; it adds no workspace interpreter or
execution requirement. Outline and explicit paging refuse when combined.

Outlines contain qualified definitions, normalized signatures, decorators,
scoped imports and original inclusive ranges in raw `read_file` line numbering.
Each hidden body is named with its range (nested ranges may overlap), and all
original source text is explicitly omitted. The content identity is SHA-256 of the returned text encoded as UTF-8,
not an assertion about pre-decoding file bytes. Unsupported languages, invalid
host-parser syntax and parsing/output bounds yield no outline and explain the
raw-read fallback.

A bounded cache holds only rendered metadata/fallbacks by digest and settings.
Outline calls bypass the path-based action memo so each request reads current
workspace text under current policy. Results carry partial artifact source
evidence and an unknown omitted byte count, preserved by the ordinary runner.
No hidden body receives full-read evidence. Edit and multi-edit still compare
against current workspace content; neither currently has a prior-read gate.
The digest identifies an observation and does not lock later reads or edits.

## 2026-11-06 — Edits can require the version they read (#368)

`read_file` reports a version token bound to the session, the normalized path
and the full content; `edit`/`multi_edit` accept `expected_version` and refuse
a mismatch before matching. The contract is selected per tool through the
existing validated `tools.options` (`legacy` default: tokens optional;
`versioned`: required), so an unknown value refuses the definition and the
selection is visible in agent inspection. The token is a precondition checked
on the content the edit transforms, not a compare-and-write: no backend offers
an atomic write here, and none is claimed. The version an edit reports comes
from reading the file back (reads may translate newlines); if that read fails or
shows other content, the version is unknown rather than guessed. String matching and its formatting
recovery are unchanged; no alternate anchored edit format is introduced.

With bounded reads (#365) a local `read_file` serves a page and never holds the
whole text, so the token cannot be computed from the shown lines. The page
reader hashes the whole file's `read_file` text (strict UTF-8, universal
newlines) in the same pass and the token is derived from that digest, so it
equals the token an edit computes from its own full read. Under `versioned` an
ordinary page streams to EOF for the digest (bounded memory, whole-file I/O); an
explicit tail/bounded read keeps its I/O bound and, unless it covered the whole
file, reports the version as unknown. An unknown version is never a page-only
token: edits refuse it and ask for a full read. An empty file is whole content
too, so its read reports a version like any other.

## 2026-11-06 — Post-edit diagnostics disclose checker state and attribution (#369)

Native write/edit/multi-edit tools retain quiet clean text and return bounded
advisory checker state in `ToolResult.metadata["diagnostics"]`. Availability,
execution, SHA-256 file content version, status and timing are separate facts.
Missing executables are unavailable; checker failures/timeouts and observed
content changes are errors. Environment reads bind the checked version without
introducing a workspace interpreter dependency. External checkers still execute
through Environment; JSON/YAML keep their existing in-process parser paths.

Edit/multi-edit may compare their known pre-edit content through the same fixed
checkers on violations, bounded to 64 KiB. A complete successful baseline supports
introduced findings; preexisting matches require unchanged diagnostic identity,
location and source prefix. Ambiguous, missing, failed or incomplete comparisons
remain unknown. Writes have no baseline, and Node stdin is not substituted for
its package/module-aware file check. No baseline content or unbounded checker
output is persisted here. These observations remain separate from acceptance
receipts and cannot grant verification or authorize project-supplied commands.

## 2026-11-06 — Bounded host Python codemod previews (#383)

`python_codemod` is opt-in and supports only declarative `rename_import` data.
Host AST/tokenize parsing proposes exact token replacements; workspace source is
never executed and containers need no Python interpreter for this feature.
Ambiguous bindings and parse uncertainty block the plan; strings and attributes
are explicitly skipped. Preview state is immutable, bounded and session-context /
Environment-instance bound, with versioned single-use tokens and byte digests.
Existing edit tools and default tool selection retain their behavior.

Environment binary reads accept an optional byte limit without changing existing
calls. Apply requires the ordinary permission engine for every selected path,
revalidates every source before writing, and verifies writes and restoration of
all attempted files after failure. Cancellation retains ownership through
settlement and restoration. Restoration failure stays explicit/unknown; this is
not isolation from concurrent writers or a crash-safe cross-file transaction.

## 2026-11-11 — Complete native approval binding and policy decision audits (#375)

Reuse the #403/#426 session `ApprovalBroker` for native `permission_response`
and Garuda's inbound ACP approval paths. Native pending events expose the same
request digest, ceiling/source and expiry as the broker; id-only answers bind to
the live session/runtime request, while an optional digest must match. Unknown,
foreign, replayed and callback-only answers fail closed and record a bounded
refusal under a fresh id, preserving the original decision. A server-side
`session/approve` also releases the editor request waiting on the same approval.
Delegated fingerprints include both parent and child policies so either change
invalidates a pending allow. Cancellation disconnects native pending requests.

Non-ASK tool authorization emits one bounded record through the same broker,
with `via: policy`, deciding rule category/index or mode, effective ceiling and
source. The enforcer captures provenance during its existing decision, without
re-evaluating rules or changing precedence. Unknown provenance remains null.
Delegated engines inherit the parent's audit owner while recording their own
effective ceiling; collection workers audit each existing parent/child check.
Policy records retain only a bounded tool name, never arguments or content, and
do not create inbox files. ASK lifecycle records and existing record keys retain
their format; fields are additive. Audit failure denies as in existing broker
channels. Execution remains with the existing tools and Environment backends.

## 2026-11-11 — Bound decision observations and settle ACP permission waits (#375)

Policy outcomes and refused unbound/replayed answers append to a separate
`decision-audit/` JSONL trail under the session’s existing host storage, with
a strict cross-process lock and at most two 1 MiB segments. Writes run off the
event loop; failures log a warning without changing a policy decision or
a refusal. Rotation discards old observations, so this is recent evidence,
not complete approval history. Parked approval metadata, file decisions and
their fail-closed persistence contract remain unchanged. This supersedes the
preceding per-policy/per-refusal metadata storage and audit-failure behavior.

Native bridges without a permission engine remain valid for handoff; other
bridges install the broker before session creation. The inbound ACP server
continues polling during editor requests. Native `approval_settled` lifecycle
events and turn termination retire outstanding waits, client errors deny, and
late/unmatched response ids are ignored. Refused late answers cannot abort the
prompt or widen authority. Existing tool/Environment execution owners and
workspace interpreter requirements are unchanged.

## 2026-11-11 — Native consults share the asker's run-tree spend gate (#385)

The consult service takes the active gate from model accounting context and
passes that same object on the child request into the native child config.
The child's existing loop and auxiliary accounting own admission and settlement;
its events, receipts, limits, read-only snapshot and cleanup remain unchanged.
Replay returns the existing receipt without charging again. Failed and cancelled
calls release reservations and charge whatever usage they actually report;
missing usage/cost retains the gate's existing estimate/unknown semantics.

A refused call fails the consult cleanly. The advisor records failed advice and
cannot change permissions, verification, final review or run liveness. Defaults
remain uncapped. With either run-tree cap active, an ACP consult target refuses
before capacity acquisition, snapshot or dispatch (`consult.spend_unsupported`):
Garuda cannot meter its model calls. Uncapped ACP consults retain their existing
confinement requirement and separate, potentially unknown usage; no zero-spend
claim is made. Dollar caps remain post-settlement stops and can overshoot on an
in-flight call. No workspace interpreter or new execution path is introduced.

## 2026-11-11 — Consult child metadata keeps spend ownership with the asker (#385)

The native runner skips the `spend_gate` metadata snapshot for sessions launched
with `origin: consult`. That gate covers the asker's entire run tree, so storing
it on a child would misattribute spend and let a child resume inherit unrelated
usage. The asker retains its existing snapshot and resume behavior; child events
and receipts still record their own usage while calls settle against the shared
gate. Capped ACP consult refusals are documented with the native-target remedy.

## 2026-11-11 — Native run terminal attaches the shared live consumer (#389)

Native `garuda run` supplies #432's `model_delta_consumer` through the shared
runner for TTY stdout unless `--no-stream`, `--quiet` or `--json` is selected.
No-edits output withholding also keeps the ordinary path. Other runner callers
retain their defaults; no environment execution or interpreter requirement is
added. The existing CLI event renderer observes only the root run, excluding
inherited child events and auxiliary accounting records.

Assistant text has a transient preview (Rich when available, otherwise a bounded
single line). Discard erases it before fallback; assembled responses replace it
once, including complete-only models. Failure and cancellation close it. Reasoning
and tool argument fragments never enter this text display. Completed tools still
render from the ordinary events; identical final text is not printed twice.
Assembly, fallback, permissions, dispatch and usage remain owned by the existing
loop. Chat, web dashboard, SDK and ACP surfaces still do not attach this native
consumer; external harness streaming remains its own runtime path.

## 2026-11-11 — Bound terminal previews and deduplicate exhausted output (#389)

The terminal renderer keeps only a bounded tail for its transient preview and
refreshes at most ten times per second. Rich wraps that tail to the last
terminal-height-minus-one lines; plain output keeps one line. Dumb, unknown or
unset `TERM` suppresses preview output and its erase codes. The authoritative
response event still renders the full assembled answer, without truncation.
Final output is compared with every assistant response already rendered in the
root run, so budget exhaustion cannot repeat an earlier candidate after a later
forced response. Model assembly, execution and Environment requirements stay
with their existing owners.

## 2026-11-11 — Review packets use bounded session-owned diff excerpts (#362)

Review packets extend the existing candidate binding and digest with patches
from the candidate session's recorded baseline/delta, through the workspace
`diff.py` / `evidence.py` owners. Host-backed Docker keeps using host Git;
remote, missing and failed observations remain unknown. No interpreter is
required inside a workspace. External diff and textconv drivers are disabled.

The view names at most 200 files and shows at most 4 KiB of UTF-8 patch text
per file and 32 KiB overall. Git-classified binary patches are withheld.
Exact generated-patch byte omissions are separate from source sizes; aggregate
bytes remain unknown when the manifest is cut or a file read fails. Full Git
output is temporarily spooled outside the workspace for counting, so these
bounds do not cap disk usage or Git computation. The comparison is baseline
commit to candidate, including committed work; preexisting text cannot be
subtracted from fingerprints and is explicitly labelled. Rename evidence
covers source and destination.

The packet continues to exclude check receipts and states that acceptance
checks run after review settles. A dedicated local packet-only reviewer fixture
uses actual session/Git evidence under the existing flow no-edits guard, with
source, ignored-file and Git-metadata edits withholding the review output.

## 2026-11-11 — Review excerpts fail closed and bound rendered delivery (#362)

Untracked symlinks never reach Git's no-index comparison; their excerpts stay
unknown, with unknown source-byte totals. Git diagnostics or a change exit code
without patch output likewise cannot become a complete empty diff. Existing
host-backed evidence ownership and remote-unknown behavior are unchanged.

The 4 KiB per-file and 32 KiB total excerpt budgets include the UTF-8 JSON/HTML
escaping delivered to reviewers; packet metadata is additional. Rendered-byte
counts remain separate from generated-patch bytes, preserving exact known
omissions. Accounting includes ASCII expansion of non-ASCII characters,
preserving the existing packet renderer's output format.

Captured text passes through the existing context secret-pattern redactor. A
match withholds the whole excerpt and flags its row as redacted, so source-byte
omissions remain exact and review coverage is incomplete. Detection is best
effort over captured text, not a guarantee against arbitrary secret formats.

## 2026-11-06 — Recovery tick health is evidence, not dispatch authority (#378)

Each quota-recovery tick records a bounded `tick-health.json` in the private
recovery root under the root's exclusive lock: its attempt (id, time, owner)
before any work, then its own classified result and redacted reason. Only the
tick whose own claim the flow service advanced to running is credited with a
dispatch; a tick that loses the claim reports the other owner. `recovery status`
reads this file next to observed cron installation and never probes quota or
runs the wrapper; an attempt without its own result is `running` or `uncertain`.
Health never authorizes dispatch: account, version, workspace, receipt and
exclusive-claim gates stay authoritative. A health-write failure on the error
path never masks the tick's own exception, and an unreadable health file never
stops a tick or hides status: the tick reports `health_error`, status reports
`unknown`, and the corrupt file is left for the operator rather than replaced.
A flow already blocked or uncertain keeps every later tick at `attention`.

## 2026-11-06 — Opt-in verified macOS recovery scheduling (#379)

- Cron remains the default. `recovery enable --backend launchd` selects a
  per-user GUI-domain LaunchAgent whose label is derived from the absolute
  recovery root. Status and disable use the saved backend; switching requires
  disabled settings and verified prior removal.
- The `0600` plist under `~/Library/LaunchAgents` invokes the existing private
  wrapper with the installed interpreter and Codex binding. Exact plist bytes,
  private wrapper content and loaded-job identity/state must read back before
  publishing enabled. Non-macOS, OS errors and unknown diagnostics fail closed.
  The non-macOS refusal saves no launchd backend; a launchd backend already
  saved off macOS counts as nothing loaded, so disable resets it to cron and
  the schedule is never left unchangeable.
- Disable publishes disabled before unloading only the exact matching label,
  verifies absence and removes only its matching plist. Status never runs a
  tick or probes quota; unobserved job counts stay unknown. Tick health from
  #378 remains independent execution evidence. No sleep/login/reboot catch-up
  guarantee is inferred without live platform observations.

## 2026-11-06 — Ownership and reconciliation are a read-only projection (#376)

`garuda sessions show --json` and `/api/sessions/<id>` carry an additive,
versioned `ownership` field built by `core/ownership_read_model.py`. It joins
the existing durable owners — recorded owner liveness, retained workspace
leases, queue entry/claim and quarantine, capacity slots for the session across
runtime keys, recorded runtime children, pending approvals and quota recovery —
without a lock, write, signal, recovery call or process probe beyond the
liveness check the session row already makes. Session list rows are unchanged.

Reconciliation is reported, never performed. Unreadable lease, queue or capacity
records make it `unknown`; retained leases, quarantined/retained queue claims and
quota `blocked`/`uncertain` make it `blocked`; quota waiting/dispatch is owned by
the quota scheduler. Only a confirmed-dead owner with none of those blockers is
`eligible`, and it names the existing `garuda runtime recover` path, which
re-proves leases, owners, trail and child identities itself. Retained capacity
slots are listed because no path releases them automatically. Recorded children
keep their recorded state with an unknown process. No new control, release,
takeover or replay path was added; budget stays `unknown`.

## 2026-11-06 — Ship oh-my-pi as a separate, no-prompt-proved ACP runtime (#380)

`omp` (oh-my-pi) is a shipped ACP manifest of its own (`omp acp`), distinct from
`pi`, whose `pi-acp` manifest is unchanged. It is an `AgentRuntime` only, never
an inference `Model`. The evidence is a no-prompt spike against omp 18.16.0:
ACP v1 `initialize`, `session/new` (offering `mode` default/plan and `thinking`
off/auto; no `model` option without credentials), idle `session/cancel`, and
clean single-process exit on stdin close or group SIGTERM, also through
Garuda's own `AcpRuntime`. The spike ran under a temporary HOME with network
and credential stores denied; `session/new` attempted omp's own model
discovery, so a real launch is not network-free.

Claims stay limited to that subset: the manifest declares the generic
`prompt`/`cancel` contract with a warning naming what was not exercised
(prompted turns, permission requests, mode/option selection, `session/load`,
usage and error normalization). omp is absent from `PROVEN_OPTIONS`,
`MODE_AUTHORITY` and `PROVEN_LOAD`, so role options are refused and resume uses
a brief. Like the other vendors, the version is probed and reported but not
gated at launch; only 18.16.0 is stated as checked. Authentication stays in
omp's own login: no auth probe, and Garuda never runs `omp token`/`omp auth` or
reads `~/.omp`. CI uses a replay of the redacted capture
(`tests/fixtures/omp/`); the live handshake is opt-in
(`GARUDA_LIVE_HARNESS=omp`). Report: `docs/development/omp-acp-conformance.md`.

## 2026-11-06 — Investigation scopes are typed read-only subagents (#370)

The first slice of #370 adds no new execution path. `garuda/investigate`
extends `explore` (read-only permissions and tools) and declares an output
schema, so the existing typed child-result handoff (#357) is the report
boundary: the parent receives only a validated report of question,
evidence-backed conclusions, sources, rejected approaches and coverage, and
the exploration stays in the child's session. Confidence is an uncalibrated
assertion. Context forks and named rewinds are #415.

## 2026-11-06 — Context forks preserve history without restoring execution (#415)

An explicit native fork creates a new session through ordinary workspace and
capacity admission. Its inclusive saved-message index backs up before an
incomplete tool batch; source-file digests bind provenance. It reuses resume
context construction and artifact inheritance, but never source recovery,
process ownership, old worktree selection or baseline inheritance. Source events
remain append-only and untouched. Only context is rewound: filesystem and
processes are not restored. Source candidate/check claims are stale; constraints
and historical event/state/receipt references survive compaction and resume in
the working-state card. Fork lineage inspection reads persisted metadata only.
Terminal native sources without pending ownership or quarantine are supported;
ACP state, live-source forks and combined workspace isolation are refused.
Read-only preview does not build resumed context or inherit artifacts; it labels
artifact inheritance unchecked because execution can still refuse after admission.

## 2026-11-06 — Sequential isolated native editing workers (#384)

Editing workers are an explicit programmatic service opt-in on native subagents.
The first slice uses the existing detached snapshot repository owner for local
environments, with independent child sessions, mutating leases and native
capacity reservations under the parent's shared DelegationBudget. Ordinary
subagents and read-only flow parallel groups retain their current behavior.
Schema-bound children inherit the model and narrowed budgets/tools; parent-bound
services and nested delegation are excluded.

The parent integrates only through an explicit candidate/digest request. A
retained binary patch binds base snapshot, source HEAD, staged index, candidate
tree and typed-output provenance. The existing confined worktree checker checks
the candidate, then application revalidates the destination and refuses drift or
conflicts without merging or staging. Dirty parent content is included in the
base. Receipts and events retain outcomes. Active-child cancellation and unproved
child cleanup retain workspace/lease/capacity and block further editing launches;
cancelled integration settles checks and retains an uncertain candidate. Durable
receipts preserve the refusal when the parent constructs a fresh service;
automatic cleanup, recovery and concurrent editing are deferred. Unsupported
editing backends refuse without changing ordinary backend execution. Local
workspace separation and permission screening remain guardrails, not confinement.

## 2026-11-06 — Frozen offline incident evaluation (#364)

Evaluation's minimal-v1 configuration pins every AgentConfig field and is
identified by version and canonical SHA-256. Schema drift refuses rather than
silently inheriting new product defaults. Controlled scripted ablations change
one supported boolean mechanism, retaining the same policy, tools, task and
script. Ordinary evaluation defaults and output remain unchanged.

The opt-in contract-matrix incident corpus uses synthetic local repositories,
ScriptModel and existing loop/Environment/config/permission/no-edits/edit/flow
recovery/quota claim owners. It introduces no workspace interpreter requirement
or parallel runtime. Partial tool arguments on length-truncated native responses
remain explicitly expected-fail; existing text-match refusal is not a claim of
snapshot edit protection. Synthetic startup and claim contention do not establish
vendor startup or provider quota integration behavior.

Matrix provenance is additive and versioned. Unknown identities and cost stay
null; model completion, authorized acceptance and contract coverage are separate.
Fixture assertions never mint authorized acceptance, and single trials never
establish uplift. No transcripts, credentials or provider experiments are part
of the corpus. Validation and limitations are documented in docs/evaluation/index.md.

## 2026-11-06 — Language servers are a trusted, run-owned, read-labelled service (#381)

Semantic navigation sits behind one optional `LanguageService` protocol
(`garuda/lsp/`) and one agent tool, `lsp`, added by shared setup. Only the
user's global settings may name a server command; a project's
`language_servers:` is reported as `agent.untrusted_project_language_server`
and ignored, never merged, so a repository can neither add a server nor change
a configured command. Relative command paths are refused because they would
resolve against an unspecified directory. The server inherits a short
environment allowlist plus configured `env`, not the harness environment.

Configuration reads and status inspection never launch a server. The first
request starts it in the local workspace root; Docker, remote, tmux and
OS-sandbox workspaces are refused because a host process would bypass their
boundary. Startup and requests are time-bounded; timeouts and caller
cancellation send `$/cancelRequest`. A missing executable, startup failure,
crash, oversized message or protocol error moves the server to `failed`, and
it is not restarted within the run. Teardown sends `shutdown`/`exit` and kills
the process group.

Positions are converted between Garuda's 1-based character columns and LSP's
0-based UTF-16 offsets using LSP line separators; URIs are percent-escaped
both ways and non-`file` URIs are shown, not guessed. Diagnostics are bound
to the version Garuda sent: only an exact version match is current; older
versions are stale, unversioned publications are of unknown currency, and the
absence of a publication is not evidence of a clean file. Unsupported
requests are refused by capability name; `workspace/applyEdit` is refused.
Path rules screen the requested file and withhold denied result locations.

The tool declares `READ_ONLY` because Garuda sends only read-labelled
requests. That is a classification of Garuda's requests, not proof that the
server writes no caches or stays inside the workspace; it is a trusted local
process, not a confined one. Runs without configuration are unchanged: no
tool, no process and the same `mcp_manager`.

## 2026-11-06 — WorkspaceEdits require run-bound previews and per-file write authority (#382)

The existing optional local language service now offers rename and edit-only
code-action previews through read-only `lsp`; separate mutating `lsp_apply`
consumes a run/session/workspace-bound token. Previews retain exact original
text, full-content SHA-256 digests and the client versions used for the request.
Unknown targets are synced through Environment reads and the edit is requested
again; the discovery edit is discarded. Server versions must match that snapshot.
No unknown version is represented as zero. Bounds refuse an entire oversized
preview rather than silently omitting files or replacements.

Apply screens every retained path with the ordinary permission engine, checks
all digests before any writes and uses only Environment writes/read-back. A
failed or cancelled write triggers verified restoration of every attempted file,
including the failing file because its write may have been partial. Per-file
results distinguish applied, restored, untouched and failed restoration; failed
restoration remains observable in the side-effect ledger. Cancellation settles
writes/rollback and retains their result as its cause. Tokens are consumed on a
write attempt, never persisted and cleared at run teardown.

Resource operations, symlink aliases, overlapping/ambiguous ranges, code-action
commands, unresolved actions and confirmation annotations are refused. Server
`workspace/applyEdit` remains refused. This is compensating rollback without a
filesystem transaction or compare-and-swap protection against external writers.
A configured server does not widen a profile: `lsp_apply` joins only a toolset
that is unrestricted or already names a file-writing tool, so read-only and
`none` presets keep no writer while read-only `lsp` stays available.
The local-only service boundary and unconfigured-run defaults remain unchanged;
no new interpreter runs inside Docker/remote workspaces. LSP diagnostics do not
replace candidate-bound verification.

## 2026-11-06 — Optional local launch-only Python debugging (#388)

Python DAP tools require explicit selection; default toolkits and presets stay
unchanged. Launch is mutating and screened through the derived Python command
and existing bash/path policy; execution control and `debug_variables` rendering
are mutating. Basic `debug_inspect` cannot dispatch variables. Inspection returns
bounded, versioned observations bound to an agent session, debug session and
stop generation. Handles expire on resume and are never arbitrary DAP ids.
Attach, evaluate, explicit getters, arbitrary object expansion, setVariable,
memory and raw requests are unsupported. Debugpy summaries can invoke Python
repr; inspection is not confinement or independent acceptance evidence.

Only LocalEnvironment launches the optional adapter through the harness Python.
Tools unwrap the run's HealthMonitoredEnvironment before enforcing that exact
backend requirement. Adapter reply and stop waits have independent 15-second
bounds; their timeout errors retain sessions, report running/unknown state and
include the debug session id when launch has completed but its first stop is
late. Only cancellation, expiry of the tool's run deadline and shared teardown
reap all debug sessions owned by that agent session.
Docker, remote, sandbox and tmux refuse without new interpreter requirements.
An identity-bound supervisor anchors one POSIX session because debugpy places
its debuggee in another process group. Cancellation and shared teardown kill
and verify session membership; unknown closure remains cleanup unproved and
quarantines ownership. Descendants that leave the POSIX session are outside
this cleanup guardrail. Debugpy remains an optional, separately installed
dependency; real adapter tests skip when it or required OS facilities are absent.

## 2026-11-06 — Admit code cells only through confinement owners (#387)

The optional mutating `code_cell` tool uses scratch-only workers. Linux/bwrap
and Docker owners provide process/namespace lifetime; Seatbelt, unconfined
fallbacks and unknown Environment capabilities refuse. Docker cells use a separate
preinstalled Python image, no workspace mounts, no network, and explicit resource
limits; neither ordinary workspace commands nor workspace images gain an interpreter
requirement. Remote Docker uses the same cell owner on its selected daemon.

The stdio bridge carries JSON tool requests only, through the active ordinary
ToolRunner's dispatch, permissions, hooks, effects, memo and event/capture owners.
Every cell and nested receipt has cell id/index provenance. Nested results are
recorded without becoming orphan tool messages in the model context. Broad/default
tool selections do not opt in. Input, output, time and call counts are bounded;
the cell time budget excludes nested calls, which keep their own tool timeout and
approval, and the run deadline still caps it;
namespace teardown cancels descendants, and interrupted effects never imply zero
or authorize replay. No retained kernels or dependency installation are introduced.

## 2026-11-06 — Trusted declarative reminders use native steering (#386)

Reminder rules live in global settings or project settings enabled through the
existing global `trust_project_hooks: true` mechanism. That is the existing broad
project-hook opt-in, not a new content-bound file grant; a project cannot opt
itself in or set the shared run cap. The `garuda.yaml` content-trust mechanism
remains separate. Invalid rules warn and are omitted, or refuse loading when the
user selects strict mode. Defaults contain no rules.

The shared after-tool hook point observes completed resolved calls/results;
there is no workspace execution, stream matcher, user regex or callable. Matching
has explicit rule, tree, string and pattern limits. Per-run state queues advisory
notes through steering, deduplicates pending and delivered identical triggers,
and bounds injections per rule and across the run. Compaction cannot reset these
budgets, reminders add no turns, and permission/tool/completion owners retain
all authority. Native phases sharing a session span share their budget; a fresh
native run, including resume, starts a fresh budget.

Bounded audit records contain source, rule/run identity and counters, never
reminder text, tool payloads or reasoning. Diagnostic volume is capped; final
snapshots preserve cumulative counts and disclose omissions through existing
trajectory inspection. External harnesses retain their own loop and do not
receive native reminders.

## 2026-11-11 — Retire editing-worker repositories only after proved settlement (#384)

- Extend the existing local editing-worker service with bounded receipt inventory,
  automatic retirement of settled integrated or unchanged terminal repositories,
  and explicit orphan discard. Keep receipts and candidate patches as audit evidence.
- Record parent lease binding, worker repository identity and ownership-store roots.
  A durable child-settlement receipt and readable released lease/capacity records
  are prerequisites. Expired leases, dead owners, absent records and explicit
  discard never substitute for descendant settlement. Older incomplete receipts
  remain unknown; recovery neither releases retained ownership nor replays work.
- Session ownership projections expose retained and uncertain repositories without
  locks, Git execution or repair. Operator discard also requires released parent
  ownership. Content checks include actual bounded snapshot hashes, index/HEAD,
  extra refs and untracked/ignored data; deletion is descriptor-relative and
  symlink resistant. Concurrent workers and non-local workspaces remain unsupported.

## 2026-11-11 — Publish admissions atomically and bound inventory per session (#384)

- Admission validates the source before any worker directory exists, stages the
  receipt under a non-`worker-` name and publishes by atomic rename, so a
  `worker-*` entry always carries its receipt. A failed admission therefore
  cannot publish a receipt-less worker. Receipt-less empty directories and
  unpublished admission metadata are reported and removed as orphans; unknown
  non-empty data remains retained.
- Inventory's per-session bound counts only entries that can belong to the
  inspected session; valid receipts of other sessions do not turn its
  reconciliation unknown. Attribution scans the shared store, so total discovery
  work scales with that store. A later cleanup run prunes fully retired receipt
  directories (never the run that retired them), preventing permanent inventory
  exhaustion by retired audit records.
- The worker store and its entries are created owner-only regardless of umask.
  Only that root and its entries are the privacy boundary; the reader does not
  require a private user home. Ancestor traversal still refuses symlinks and
  foreign owners, and refused paths are named in errors.
- Repository content proof runs before the global lease/capacity locks. Those
  locks cover only the released recheck, intent receipt and atomic rename of the
  repository aside; deletion runs after they are dropped. Admission recovery
  and retirement run off the event loop; cancellation settles that work before
  returning ownership to the caller.

## 2026-11-11 — Settle cancelled and refused approval requests promptly (#375)

Native cancellation disconnects requests already parked and marks the session
broker cancelled before the turn continues. Later ASK decisions return false
and record `cancelled` without publishing another request. Answers delivered
while cancellation is pending bind to the session's live request as a deny,
even with a stale digest; ordinary answers retain their binding checks.

The inbound ACP server retries any refused editor answer as an id-only denial
for the request it sent. The broker records both the refusal observation and
the settled denial. Foreign, unknown or already settled requests still refuse.

Decision observations create only `decision-audit/` beneath an existing session
directory. The shared lock keeps parent creation enabled by default for other
storage owners; this writer disables it so late observations cannot recreate a
deleted session. Failed observations are dropped with the existing warning.
Execution remains with the existing tool and Environment owners; workspace
interpreter requirements and ordinary permission outcomes are unchanged.

## 2026-11-11 — SDK runs can receive native live deltas (#389)

`SoftwareAgent.run` and `Conversation.run` accept the same opt-in
`model_delta_consumer` the native loop already gives the CLI/web paths, exposed
as `on_delta`. It only observes `LiveDelta` text/reasoning fragments (plus the
fallback `discard` signal); tool calls, usage, terminal reasons and the returned
result still come from the assembled model response. Consumer failures detach
that consumer for the call and surface as `live_consumer_error` rather than
failing the run. ACP runtimes refuse `on_delta` before launch; no harness
streaming or fallback is implied. The default `None` keeps every existing path
unchanged.

## 2026-11-11 — Bound fork name lookup and disclose preview limits (#370)

For #370/#415 context forks, preview and resume share no-follow name-marker
reads that accept only regular files of at most 256 bytes. Symlinks, special
files and oversized markers raise a clean `ValueError` refusal, including when
the name also matches an ID prefix; a missing marker still allows prefix fallback.
Session tags translate that refusal into their existing typed error. Preview adds an
opt-in `--all-projects` flag through the existing selection owner, matching
`run --fork` while preserving project-scoped defaults and non-allocating reads.

Preview reports artifact inheritance as not checked alongside admission. It
neither builds resumed context nor inherits artifacts; either operation may
still refuse after ordinary admission even when checkpoint preview succeeds.
The runner remains the execution owner; no environment or interpreter
requirement is added.

Text and JSON preview both disclose checkpoint adjustment reasons and retained
message counts. The no-write contract includes empty directories. Metadata read
across the store during `latest` or prefix selection shares the preview budget,
so store size can prevent preview of an otherwise small selected checkpoint.

## 2026-11-17 — Terminal and dashboard show labelled subagent previews (#472)

Native TTY run/chat enable ordinary child forwarding wherever the parent's
preview is on with usable TERM; `--no-stream` disables both. Quiet/JSON/non-TTY
and run's no-edits mode leave child forwarding off. Dashboard chat enables it
per turn. The SDK default remains false: callers joining text retain their API
contract. Child calls select the existing streaming transport, adding
`live_coverage` (and existing stream/consumer errors when applicable) to child
`model_response` events; execution and accounting remain owned by the loop.
Child spend follows the parent streaming path's usage semantics: when a provider
omits stream usage, attempts are charged at estimated prompt size with unknown cost.

Previews are bounded and transient. Terminal child lines share the parent's one
Live region (or one erasable plain line), never final scrollback. Three lines
plus overflow track eight sources with 512-character tails; dashboard retains
four 1,000-character tails in escaped collapsible rows. Reasoning is excluded.
Source-separated state prevents child text from entering the parent answer,
resolving the text-joining hazard in the 2026-11-16 decision. Dashboard state has
a parent cursor anchor checked again by the browser, resolving the sibling-store
cursor hazard. Inherited synchronous observers clear each child's line on call
completion/failure/session end before tools or approvals, and parent progress
retires all child tails. This resolves the between-call terminal hazard. Approval
prompts additionally suspend every terminal renderer process-wide so sibling
streams cannot redraw during input. Suspension lives inside `TerminalApprover`'s
presentation lock through withdrawn-input draining and re-prompting; on exit it
redraws retained previews or restarts the thinking spinner, including with
`--no-stream`. This adds spinner stop/restart control bytes around those prompts.
After cancellation previews resume even though an orphan `input()` thread may
still own stdin; the next presenter drains and discards that thread's line.
Turn admission, stop, job cancel, settlement and renderer teardown clear retained
previews.

Consult children remain excluded: live text would bypass their post-run
workspace guard's withholding/quarantine decision. Collection children are
auxiliary maintenance and retain their separate accounting without forwarding.
No changes to child semantics, SDK defaults, editing-worker activation or SSE.

## 2026-11-18 — Stability checks require a permitted, completed repeat (#501)

The completion verifier screens every repeat through the permission engine.
A denied or unavailable repeat rejects the completion's stability claim.
A failed dispatch or backend timeout leaves the same check eligible for retry.
A dead workspace continues to abort the run at the workspace boundary.

## 2026-11-17 — Bounded token admission and honest completion evidence (#479, #480, #491, #492)

With a run-tree token cap, every main, streaming and auxiliary model call sends
an output ceiling. Admission chooses that ceiling atomically from the remaining
budget after the complete prompt estimate and reserves exactly prompt plus output.
Thinking minima are shared with LiteLLM request building and forwarded by model
wrappers. Unreported bounds conservatively add the configured thinking budget.
Main calls require the smaller of their ceiling and 1024 output tokens, adding
the thinking budget plus one when enabled, up to the ceiling. Auxiliary calls
require the full requested ceiling (4096 when unset); they never shrink to fit.
LiteLLM clamps ceilings to known max_output_tokens limits, leaving unknown limits
unchanged. Without a token cap, an unset ceiling stays unset. Truncated summaries
keep the prior state. Prompt estimates can still differ from actual usage.
Stream fallback can make a second full non-streaming call in one reservation,
roughly doubling that call's spend; transport retries also re-send requests.
Settlement retains actual usage even when it exceeds the reservation.
Forced final-submission spend refusals retain the ordinary spend_limit event,
cause and result metadata instead of becoming turn/deadline exhaustion.

Interactive and readonly completion remain permissive. An approved completion
records self_check: passed only when this completion attempt has non-empty
verification command evidence examined by the gate (result.evidence); otherwise
it records no_evidence, separately from outcome and independent verification.
Tool results, workspace changes, earlier attempts, and summary claims do not count.
A missing self-check judgment remains None. Session storage,
inspection, dashboard and run output expose this state; successful exit codes
are unchanged. Eval/rigorous evidence requirements remain in force.

A permission-denied verification command rejects and counts the attempt, but its
unexamined command set is not filed as rejected evidence. Actual failed checks
still constrain later attempts. Permission policy is unchanged.

## 2026-11-17: Filesystem case identity, generated credential redaction and MCP launch binding (#482, #483, #487)

Permission deny/ask rules ALWAYS NFC-normalize and then casefold both patterns
and operands, on every platform. Filesystem probing is removed: planted filenames
cannot disable folding. Distinct files on case-sensitive systems may be
over-denied; this is the accepted fail-closed cost. Operand identity is computed
once per check before matching rules, shared by file, search/ls and shell tools.
This remains argument screening, not confinement.

Generated context redaction covers quoted/JSON credentials, environment names
ending in password/pass/pwd, API/access/secret/private key or token markers,
URL credentials, Basic/Bearer auth, password flags and common provider token
prefixes. Diagnostic names such as max_tokens, tokenizer, password_hash and
secret_scanning remain readable; standalone HF tokens require at least 30
alphanumeric characters after hf_. Unknown formats remain a best-effort
limitation; generated files must not promise absolute secrecy.

MCP discovery statically binds positional/attached paths, path-taking flags,
local Python -m modules/packages, and script-containing project directory trees
without importing code. The same 4,096-entry bound applies to every tree;
enumeration/hash errors and size limits refuse trust. __pycache__, .pyc and .pyo
are excluded. Project Python servers set PYTHONDONTWRITEBYTECODE=1 and
PYTHONPYCACHEPREFIX to an owner-only Garuda cache outside the repository, so
repo bytecode is ignored and cache writes do not invalidate grants. Stdio
launch refuses sourceless bytecode in selected trees and Python interpreter
flags that bypass these cache controls rather than executing unbound bytes.
Stdio servers launch with cwd at the workspace root used by trust resolution.

Code-loading environment variables (NODE_OPTIONS, PYTHONPATH, PYTHONSTARTUP,
PYTHONHOME, LD_PRELOAD, LD_LIBRARY_PATH, DYLD_*, RUBYOPT, PERL5OPT,
JAVA_TOOL_OPTIONS), unresolved code/path operands and package runners produce
code_pinned=false with reasons before consent and at trust checks. Scalar
arguments do not imply unpinned code. Consent describes bound trees and cache
exclusions and snapshots exactly the digest it grants. Installed code and
dependencies outside selected trees remain outside this static binding.

Binding version 3 invalidates earlier MCP grants without changing the shared
store format or project garuda.yaml grants. Stored older grants explain that
"trust needs review after the binding update". The trust command reports each
unbindable server, continues to later entries, and returns an error if any fail.

## 2026-11-18: Unexamined completion refusals permit command reuse (#504, #513)

Completion refusals for unresolved acceptance criteria, empty or too-short
summaries, unavailable workspace baselines, policy denials, raised `answer_check`
hooks, and unreachable (after retry) or unparseable LLM verdicts use
`record_unexamined_rejection`. Each refusal still fails closed, increments the
rejection count and retains feedback, but does not file its command set as
rejected evidence. Hook and judge failures leave the commands unexamined even
when execution already succeeded; a later attempt may reuse the same commands.
Actual failed checks and explicit judge `REJECTED` verdicts remain judged
rejections and require new evidence on resubmission.

## 2026-11-20: Native SDK close settles the active turn before release (#579)

The native SDK conversation owns at most one active turn, including its
startup. Concurrent close callers await one teardown. It cancels and awaits
the turn before reaping processes, closing resources, publishing the terminal
outcome and releasing the lease. Cancellation of a close caller waits for the
same teardown. Callbacks can schedule a close after their turn returns. An
active turn cannot await its own close.

## 2026-11-22 — Project roots require a Git layout (#665)

Session identity and reconnect example preflight share a filesystem-only Git
checkout check. It requires a readable Git directory with a `HEAD` file and
`objects` and `refs` directories, using `commondir` for shared worktree data.
Invalid or unreadable markers cannot assign an ancestor's identity to a workspace.
Linked worktrees retain the main repository's identity.

## 2026-11-22: Every readonly ACP request requires confinement (#663)

An ACP run takes the strictest permission across its role, run mode, permission
flag and no-edits policy. A readonly request, including one without a role,
requires the user-configured Docker image and a passing confinement preflight
before the harness starts. An absent image or failed proof returns
`workspace.readonly_unenforced`. Known readonly harness modes require a
proven adapter version and confirmation before the first prompt. The Docker
mount enforces the workspace restriction for every admitted readonly harness.

## 2026-11-23 — Resume checked CLI flows before phase intent (#683)

Checked CLI flows save a private command selection bound to the frozen check
request and flow definition. A settled step failure, missing output, or
confinement refusal can publish a stopped candidate and receipt checkpoint.
Explicit resume claims the checkpoint under a fresh mutating lease and verifies
the original config sources, workspace identity and candidate, and complete
settled attempt evidence. The original baseline and failed attempt boundaries
still contribute to the final check manifest. A pending review retains its
candidate and review round and must produce its own approval.

Absent original authority, changed workspace or evidence, and any phase intent
or partial check records fail closed. Started checks keep their existing
read-only reconciliation path. Dashboard ownership and quota continuation
retain their existing boundaries.

## 2026-11-26 — Run inputs are refused before anything starts (#774, #775)

`garuda flow run` and `garuda run` share one task helper and one workspace
check. The task comes from `-t` or `-f/--file` (now also on `flow run`); an
empty or whitespace-only task refuses with `task.missing` (exit 1). A local
`--workspace` that does not exist or is not a directory refuses with
`workspace.missing` or `workspace.not_directory` (exit 2). Both checks run
before garuda.yaml, sessions, leases or agents are touched, so no traceback
and no billed turn. The project-file loader names a symlink only when the
open failed with `ELOOP`.

## 2026-11-26: Doctor refuses an unknown `--runtime` id (#777)

`garuda doctor --runtime ID` resolves each ID through the runtime registry, the
same lookup `garuda run --runtime` uses, so an alias checks the harness it
names. An unknown ID becomes an error diagnostic, `harness.unknown`. Its message
is run's refusal ("runtime selection refused: unknown runtime 'ID'"), and its
fix lists the known harness ids. Doctor keeps its existing exit code contract:
any error diagnostic exits 1, in text and `--json` output. Known runtimes passed
in the same call are still checked.

## 2026-11-26: Flow inputs checked at load, file-named reference errors, init exit code (#786, #787, #788)

- Every flow step input must be an output of an earlier step in the same flow.
  Parsing refuses a flow that breaks this rule with `config.invalid` at
  `flows.NAME.steps[i].inputs[j]`, before any agent starts. A step's own
  outputs do not count. Earlier, such a flow stopped mid-run with
  `flow.input_missing`. The engine keeps that runtime code for an artifact that
  disappears or that a step does not produce. The packaged flows and starters
  satisfy the rule.
- Cross-reference errors checked after layering name the `garuda.yaml` that
  defined the failing flow or role, the same way per-file parse errors do. The
  errors covered are unknown flow roles, unknown consult roles and models
  outside `allowed_models`. `resolve(files=...)` maps each layer to its file.
  The key path is unchanged.
- `garuda init` with no terminal and no `--yes` exits 2 with
  `init.requires_confirmation`, which tells the user to pass `--yes`.
  `init --project` with no terminal exits 2 with
  `config.trust_requires_terminal`, whether or not `--yes` is given. A "no"
  typed at the prompt in a terminal is a decline and still exits 0.

## 2026-11-26: `garuda flow list` and `garuda config show --json` (#782)

`garuda flow list [--json] [--workspace DIR]` lists every flow `garuda flow run`
would accept in that workspace. It reuses `packaged.available()` over
`load_effective()`, the same lookup the flow service and dashboard Setup use, so
a user or project flow of a packaged name replaces it. Each row has `name`,
`source` (`packaged`, `user` or `project`, short labels for the provenance
`package-default`, `user-config` and `trusted-project`), `description`, `steps`,
`roles` and `missing_roles`. Missing roles are reported, not refused: an
unconfigured install still lists the packaged flows. An invalid `garuda.yaml`
exits 2 with its config error, like `config show`.

`garuda config show --json` prints `{config, provenance, withheld}`: the same
resolved config, per-key sources and withheld project keys the text view prints
as YAML and comments. With no `garuda.yaml` it prints `config: null` and exits 0,
matching the text view's notice rather than failing.

## 2026-11-26: `garuda serve` validates `submit` before queuing (#790, #791)

`submit` and `run` share `JsonRpcServer._vet`, run synchronously before a job is
queued (and again inside `_execute`). It reuses the CLI's checks: `task_text`
and `workspace_refusal` from #780, `MODE_CHOICES`, the agent lookup in
`check_named` (a `FileNotFoundError` becomes `agent.not_found`), the
`SessionStore.resolve` that `plan_resume` uses for `resume` (`session.not_found`), and
non-empty strings for the model params (`model.invalid`). Refusals are
JSON-RPC -32602 with the typed code as the message prefix and in
`error.data.code`; `SelectionRefused` (allowlist, inline definitions,
restricted launch settings) now uses -32602 too. Unknown methods are -32601, a
non-object `params` is -32602 `params.invalid`, and so is a `sessions`
`limit` refused by #792's `validate_session_limit`; every other failure stays
-32000. `jobs` stringifies the
stored task, so a record from before this fix cannot break the listing.

A request without an `id` is a JSON-RPC notification and gets no response
object; over HTTP the reply is `204 No Content`. No repo client or test sent
id-less requests to this server. Auth is unchanged: an unauthorized request,
notification or not, is still refused with -32001 (HTTP 401).

## 2026-11-26: Cancelling an ACP prompt task closes the runtime (#803)

`AcpRuntime.prompt`'s `CancelledError` branch only cancelled its local
`session/prompt` future, so a cancelled `Conversation.run` left the adapter
RUNNING with the harness still generating, and the next turn failed with
`prompt needs IDLE`. The branch now ends the turn the way an explicit
`cancel()` during a turn does: answer pending approvals `cancelled`, send
`session/cancel` through `_notify_cancel` (bounded to 2 s, so an agent that
never reads it cannot hang the caller), close the normalizer turn as
`cancelled`, reap the process, move CANCELLING -> CLOSED and re-raise. CLOSED,
not IDLE, because a `cancelled` finish terminates the normalizer's session and
`cancel()` already closes; the next `prompt` raises `RuntimeClosedError`. The
state moves sit in a `finally` so a cleanup failure still never leaves RUNNING.
The plan-mode path (#778) is not reached: it only reads a returned stop reason.

## 2026-11-26: Flow stops say their code once and name the step; approval answers are typed (#796, #797)

A role refused while its plan is built (`role.mode_unknown` and the other
`RoleRefused` codes) stopped the flow at the role name, and its message was
`str(RoleRefused)`, which already starts with the code, so `flow run` / `flow
resume` printed the code twice. `FlowStopped` now drops a leading copy of its own
code from the message, so every stop (including ones rebuilt from a recorded
message) reads `code: message` once; `flow show` keeps its #749 de-dup.
`FlowRunner._role_plan` takes the step id and records it as the stop's step; the
per-role quota recovery admission check, which has no step, names the first step
of that role. Stop codes and resumability are unchanged.

`garuda approvals answer S ID` on an id with no parked request exits 2 with
`approval.not_found: no parked approval 'ID' for session S` instead of the raw
ENOENT text with the session's absolute path. Every other answer refusal is
typed too: `approval.answered`, `approval.stale_request`, `approval.expired`,
`approval.refused`, and `approval.unavailable` for an OS error, which prints only
the OS reason (`strerror`), never the path. The dashboard answer route already
mapped a missing request to 404; its generic OS-error branch now also drops the path.

## 2026-11-26: Parallel group outputs reach later steps; step `retries` is applied (#809, #810)

`FlowRunner._inputs` took the latest receipt holding an input type and then its
first matching output, so after `{parallel: [r1, r2, r3], outputs: [review]}` a
step with `inputs: [review]` saw only `r1`'s review. When the latest producing
receipt is a group receipt (it has `members`), every member's artifact of that
type is now loaded through `artifacts.load` (digest and staleness checks
unchanged), labelled with its `producer_step` (`g-r1`, ...) and recorded in the
consumer's receipt `inputs`. A non-group receipt is unchanged: the latest wins.
Prompts, receipts and the read model's edges already handled several refs per
type.

`retries` was parsed and range-checked since C.1 (#158) but the engine never
read it. A plain step that stops with `flow.step_failed`, `flow.output_missing`
or `flow.artifact_too_large` after launching (it has a receipt) now runs again,
each attempt with the next number, its own intent and receipt, and a
`[garuda]` note that partial edits from the failed attempt may be in the
workspace. Nothing else is retried: refusals, settled role refusals,
`flow.no_edits_changed`, interruptions, `flow.quota_wait`, input errors. The
budget is the step's total recorded attempts (`attempt <= retries` retries), so
a `flow resume` after exhaustion runs one attempt and never loops.

Refused, at load: `retries` on a parallel group, a reviewed step
(`review.max_rounds` is its retry) and the terminal reviewer of a reviewed flow.
Refused at `run()` before the lease with `flow.retries_unsupported`: owned or
checked flows (their evidence coverage and resume checkpoints assume a stopped
attempt ends the run) and flows under quota recovery (whose continuation is
built from the recorded stop); the service does not enrol a flow with `retries`
in quota recovery and records the `unsupported` reason instead. The scenario
compiler's worst-case invocation count adds each step's retries.

## 2026-11-26: An interrupted `garuda run` settles as a cancel; dead-owner approvals are refused (#807, #808)

`garuda run` now runs under `_interruptible`: the first SIGINT or SIGTERM
cancels the run task with its reason (the pattern of #760's flow `_terminable`,
extended to SIGINT so asyncio's own handler no longer turns Ctrl-C into a
`KeyboardInterrupt` traceback). The ACP run's existing cancel path withdraws
the parked approval (decision `cancelled`); its settlement now records
`status: cancelled`, `state` outcome `cancelled`, `error_code: run.cancelled`
and the reason as `error_detail` instead of `failed` with no error. The exit
is 130 for Ctrl-C and 143 for SIGTERM, matching `flow run` and background
workers. Later signals are recorded but do not cancel the cleanup again.

A published approval request now names its owner (`owner`: pid and start
identity of the process holding the broker), covered by the request digest.
`write_answer` refuses with `OwnerGone` (`approval.owner_gone`, exit 2; the
dashboard returns 410 `owner_gone`) when that owner is confirmed dead
(`owner_liveness` is False); unknown liveness or a legacy request without an
owner answers as before. This only ever refuses, so a stale answer can never
become an allow. `approvals list` marks such requests `owner gone` (JSON
`owner_gone: true`).

`garuda runtime recover` now withdraws (in `cmd_recover`, since `garuda/runtime`
must not import `garuda.acp`), with an exclusive `cancelled` decision via `recover` and an
`approval:<id>` audit record, every undecided request whose owner is
confirmed dead (an owner-less legacy request only when the session's owner is
confirmed dead); `recovery.recover` (release_dead_owner, non-flow) records a still-`running` session whose owner is
confirmed dead and that holds no lease or slot as `failed`/interrupted with
`run.owner_lost`. A live owner's requests and sessions are never touched;
since decisions are exclusive, a live broker racing the withdrawal fails closed.

## 2026-11-26: The packaged plan-build-review reviewer receives the plan (#818)

The packaged `plan-build-review` review step declared `inputs: [patch]`, so the
reviewer could not judge whether the build followed the plan the coder was
given. It is now `inputs: [plan, patch]`; `pair` (no plan) and `plan-only` are
unchanged. The load-time rules allow it: `validate_flow_inputs` needs only an
earlier producer, and `validate_flow_reviews` needs every terminal input
produced before or by the reviewed build, which the first-step plan is (the
refusal in `test_terminal_review_refuses_inputs_from_after_the_reviewed_build`
covers an input produced after the build). A `plan` is not in
`WORKSPACE_BOUND`, so it loads in every review round and after `flow resume`
even though the coder changed the workspace. Independence and the review
packet read role plans and the build's receipt, not the reviewer's inputs.

Packaged flows are not frozen into the flow record: `flow resume` reloads the
definition by name. An unchecked flow, including a quota-recovery continuation
(whose admission digests only the resolved `garuda.yaml`, which never holds
packaged flows), resumes with the new reviewer inputs; step ids are unchanged
and the plan is already recorded. A checked flow binds `digest(flow)` into its
saved check request, so one started before this change would have refused
`flow.verification_reconciliation_required` on resume or check rerun.
`packaged.PREVIOUS` keeps the earlier definition, and the flow service, for a
packaged flow with a saved check request, resumes with the earlier definition
whose digest the request recorded (`packaged.recorded`). A configured flow,
or a digest no packaged definition matches, still refuses as before.

## 2026-11-26: Flow artifacts are scanned, never cut, and redacted before storing (#811, #812)

`artifacts.extract` no longer uses a non-greedy regex, which cut an artifact
at the first `</garuda-artifact>` it quoted. A scanner counts opening and
closing tags: a balanced envelope inside a block stays content, only top-level
blocks are artifacts, unknown types and extra attributes are still ignored,
and the last block of a type still wins (so an echoed instruction example
followed by the real block keeps working). A closing tag outside any block or
a block still open at the end raises `ArtifactError("flow.artifact_malformed")`,
which `_run_step` and `_run_group` turn into a `FlowStopped`; nothing is passed
on. The exact rules are in the module docstring.

`artifacts.store` redacts content with `redact_text`, the consult path's
redactor, before writing, so the file, digest, size and the next prompt all
hold the redacted text. `ArtifactRef` gains `redactions` (spans removed);
`from_dict` reads it with `.get`, so a reference from an older flow loads with
`None`. `ARTIFACT_VERSION` stays 1: loading checks the bytes against the
recorded digest and size, which old artifacts still satisfy. The review
findings fed back to the reviewed step are redacted again (they already come
from a redacted review artifact); the review packet is unchanged because
`diff_excerpts` already withholds any excerpt that contains a secret.
Redaction can break a structured (JSON) review whose string holds an escaped
quote after a credential key; that review stops with `flow.review_invalid`,
never approves.

`flow.artifact_malformed` and `flow.artifact_too_large` join
`RESUMABLE_CHECKED_STOPS`: like `flow.output_missing`, the step ran and settled
and only its output could not be stored, so a checked flow resumes by running
that step again. Every resumability and evidence-coverage check reads that set;
quota recovery only considers `flow.step_failed`. A parallel review member's
artifact that cannot be stored now stops the group with its own code instead of
escaping `_run_group` unhandled. It is also in `RETRYABLE_STOPS` (#823), so a
step with `retries` runs again after a malformed envelope.

## 2026-11-27: Flow inputs can name their producer (#817)

A step's `inputs` entry is either a type (unchanged: the latest earlier
receipt holding that type, every member's for a parallel group) or a mapping
`{type: T, from: STEP}`. `from` is an effective step id (generated ids such as
`coder-1` included) or `GROUP:ROLE` for one member of a parallel group; `:` is
the member's launch id form and cannot occur in a step id, unlike the
artifact `producer_step` form `GROUP-ROLE`, which is ambiguous with ids that
contain `-`. The parser keeps a plain type as the same string and normalizes a
mapping to `{type, from}`, so the parsed definition, and the `digest(flow)`
that checked-flow resume compares, are byte-identical for flows that do not
use the mapping (tested against digests recorded on main).

`validate_flow_inputs` refuses, with `flows.NAME.steps[i].inputs[j]`: a
missing, later or non-producing `from` step, a member on a non-group or a
non-member, unknown keys, a repeated `(type, from)` entry, a group and one of
its members for the same type, and a type asked for both plainly and by
producer in one step (refused outright rather than computing whether the
plain entry would resolve to the same artifact, which depends on run order).
Plain-only lists are not checked for duplicates, so existing flows still
load. `validate_flow_reviews` applies the terminal-review rule by step order
for mapping entries: the producer must be the reviewed step or earlier.

`FlowRunner._inputs` resolves a mapping entry from the latest `done` receipt
of that step (so a reviewed or retried step's latest attempt) and loads it
through the same `artifacts.load` digest and staleness checks; receipt
`inputs` carry the producer's ref, so trajectory and read-model edges name it.

## 2026-11-26: Claude usage limits are typed with their reset; turns record the raw stop reason (#824)

`claude-agent-acp` (0.85.0 on PATH, 0.110.1 upstream; read in its source, no live
limit provoked) fails a turn at an account limit with JSON-RPC `-32603`
`Internal error: You've hit your ...` and `data: {errorKind: "rate_limit"}`;
0.110.1 adds `data.rateLimit` (`status`, `resetsAt`, `rateLimitType`, ...).
Garuda read only `data.message`/`data.details` and its limit pattern missed
Claude's wording, so the stop was `acp.remote.internal_error`. `remote_error` now
types `errorKind == "rate_limit"`, or a message starting with the SDK's
`USAGE_LIMIT_ERROR_PREFIXES` after `Internal error: `, as `AcpUsageLimitError`
(`harness.limit_reached`); the OS-quota exclusion (#728) still applies to the text
path, and the Codex/OpenCode paths are unchanged. Only `status`, `resets_at`
(int epoch seconds, 2020..2100) and `rate_limit_type` (short identifiers) are kept,
through `rate_limit_fields`; never other `data` text. When the error has no reset
(0.85.0), the adapter fills it from the latest `usage_update._meta
["_claude/rateLimit"]` of the session (reset and window only, not that snapshot's
status). The message, and so the `garuda run` and flow step stop, ends with
`resets at <UTC>`; `Internal error` is dropped from it so quota recovery's
`NON_QUOTA` does not read it as an internal error. The fields are recorded as
`error_limit` in the session record, `limit` in the causal record (and its support
bundle projection), and `rate_limit_*` on the usage snapshot row (the latest
snapshot of the turn, even if a later report omitted it); `reported_usage` shows
`rate_limit` only when one was reported. No auto-resume.

Each ACP turn's closing lifecycle event now carries `raw_stop_reason` (the harness's
v1 `stopReason`, also when a refused plan exit turns `cancelled` into `end_turn`)
and `approval_denied`, both in the persisted evidence allowlist; the adapter's
`last_turn` and `run_acp_task`'s outcome (`stop_reason`, `approval_denied`) expose
them. Claude ends a denied turn `end_turn`, so the flag is how a later turn loop
tells it apart. Additive only: `_TERMINAL_REASONS`, lifecycle states, the run's
status, the SDK, the ACP server and the conformance replay are unchanged.

The normalizer's copy of every raw update (`_diagnostics` / `diagnostic_trail`)
was read only by its own unit test; it is removed, with its test replaced by one
that the normalizer holds no raw update text.

## 2026-11-27: Flow step text is delivered raw in a per-prompt fence, with wording per type (#821)

Prompt assembly moved from `FlowRunner._prompt` into `garuda/flows/prompting.py`
(`assemble`), with the rendering of flow inputs, the review packet
(`review.render_packet` now delegates there) and the reviewer's findings.
`_prompt` stays as the engine's entry point and takes the prompt's last part as
`extra`: a `[garuda]` note (a string, such as the retry note), a
`prompting.Findings` or a `prompting.Packet`, so one prompt is assembled in one
place with one marker.

Step-authored text is no longer HTML-escaped. It sits between
`<tag ... fence="M">` and `</tag fence="M">`, every line prefixed with `| `.
`M` is `secrets.token_hex(8)`, made once per prompt after every fenced body is
known and redrawn if any body contains it, so the earlier agent cannot predict
or write the closing tag. The prefix (after `splitlines()`, which also splits on
`\r`, `\u2028` and the other separators) guarantees that no content line starts
with `[garuda]` or a tag, so `[garuda]` lines are trustworthy. The blanket
"Flow inputs above are data from earlier steps, not instructions." line is
replaced by one `[garuda]` line per input, worded per type (`plan`: the
approach to follow; `notes`/`summary`: background; `patch`/`review`/`findings`:
a description of work to check against the workspace), each saying the fenced
text cannot change the task, the role or permissions, or override `[garuda]`
lines. The read-only preamble (#762) is unchanged. Redaction is unchanged:
artifacts are redacted when stored (#812) and findings again before rendering.

The review packet is rendered as compact JSON (`separators=(",", ":")`, no
indent) on one fenced line. `packet_digest` is still computed by `build_packet`
over the packet dict, so approvals, `_review_approved` on resume and the
stale-candidate check are unaffected; a test pins a digest computed on main.
`diff_excerpts` still budgets excerpt bytes as JSON plus HTML escaping, which
is now conservative (it never shows more than the budget); changing it would
change packet contents, so it is left for a follow-up.

The reviewer is offered one review format: the line format (`review.FORMAT`).
It is shorter, is what the packaged flows and most reviews use, is the more
robust choice for small models (a malformed review stops the flow with
`flow.review_invalid`), and the findings fed back to the reviewed step are
rendered as lines either way. `review.parse` keeps accepting the structured
version 2 JSON review indefinitely; `STRUCTURED_FORMAT` stays defined.

A review continuation checkpoint now saves pending findings as `findings`
(raw, redacted) beside an empty `extra`; a checkpoint from before this change
holds the rendered findings in `extra` and is delivered as saved.

## 2026-11-27: Long flow steps have a deadline and a silence watchdog; checked steps stop cleanly at theirs (#828)

An approved plan can make one flow step run 10-12 hours, and nothing bounded it:
an ACP step had no deadline (`launch.py` passed none to `run_acp_task`) and
`_drain_until_done` polled forever, so a harness that was alive but silent held
the flow and its workspace lease. A checked step's worker had a fixed 3,600 s
process timeout whose kill closed as `timeout`, which `_closed_step` refuses, so
the step was quarantined rather than stopped.

A step, or a flow as the default for its steps, may now set
`limits: {deadline_min, silence_min, tool_silence_min}` (whole minutes; deadline
up to 7 days, silences up to a day; `tool_silence_min` defaults to 120 when
`silence_min` is set and may not be shorter). A step's keys override the flow's
key by key. The parser emits the key only when present, so a flow without it
keeps its definition digest (pinned by a test). The engine converts minutes to
seconds in `StepLimits` and accepts any positive number of minutes, so tests use
fractions without a public seconds key.

The deadline is `run_acp_task(deadline_sec=...)` (its error now carries
`liveness = "deadline"`) and, for a native step, the loop's own
`config.deadline_sec` (a turn-boundary deadline; the step names it when the
failed run used its whole budget). The silence watchdog is opt-in on the adapter
(`AcpRuntime.watch_silence`, `run_acp_task(silence_watchdog=...)`): silence is
time since the last notification or agent request; a parked permission request
restarts the clock; while a tool call is in flight (from `tool_call` /
`tool_call_update` status) `tool_silence_sec` applies. When it fires the adapter
ends the turn as the deadline path does (`session/cancel`, reap, `failed`) and
raises `AcpSilenceError(AcpTimeoutError)`; the session settles
`stop_reason: silence`, `error_code: run.silence_exceeded`. `garuda run`, the
SDK, the ACP server and the conformance contract never ask for it, so nothing
there changed.

A step ended by either limit stops with `flow.step_deadline` or
`flow.step_silent`: a normal stopped receipt (with `limits` and `stop.cause`),
two journal entries per attempt, in `RESUMABLE_CHECKED_STOPS`, never in
`RETRYABLE_STOPS` (an automatic rerun of a 12-hour step is not what `retries`
means); `flow resume` reruns it as a new attempt. A launcher's liveness claim
counts only when the step had limits.

Checked steps: the owned request carries `limits` only when set (an unlimited
step's request and digest are unchanged), the worker passes the deadline and
watchdog to `run_acp_task` (or the native config) and exits cleanly, and the
supervisor's timeout is a backstop of deadline + 600 s (3,600 s unchanged
without a deadline). The worker no longer collapses an `AgentRuntimeError` to
`success: False`: its result carries a bounded `failure` (`code`, `detail`,
the raw `stop_reason` from #824, `liveness`), validated by `RoleControl`, which
becomes the step's error, `stop.cause.code` fallback and `stop.cause.stop_reason`.
`run_acp_task` attaches the last turn's raw stop reason to a raised error
(`acp_stop_reason`) for that purpose. A checked step without a deadline still
has the one-hour worker limit; long checked steps need `deadline_min`.

## 2026-11-27: A flow `patch` is a summary; Garuda attaches the real diff and lets a later writer read it (#820)

The `patch` output instruction (`artifacts.instructions`) now asks for a short
summary (what changed and why, files touched, what the next step should know)
and says "Do not paste a diff; Garuda attaches the real diff it computes from
the workspace" (`artifacts.PATCH_SUMMARY`). Agents had pasted full diffs (one
large enough to stop a flow with `flow.artifact_too_large`) or hand-written
ones with wrong hunk headers. Parsing is unchanged: any text in the block is
the patch, so an old prompt's answer still passes. The placeholder still
starts with `...your patch` (`...your patch: a short summary of your change,
not a diff...`): `garuda/acp/fake_agent.py` and other tooling find the blocks a
prompt asks for by that prefix.

A consumer of a `patch` gets Garuda's own diff of the producing step
(`FlowRunner._attachments`, rendered by `prompting.diff_body` / `render_diff`
in a `flow-diff` fence with the prompt's one marker, once per producing step).
It is the review packet's evidence (#814): `changed_since_baseline` and
`review_diff_evidence` from the baseline of the first session of the
producer's first attempt (`_first_attempt`, `_first_session`) to the workspace
now, so it keeps the packet's bounds (4 KiB per file, 32 KiB, 200 files) and
withheld secret excerpts, and the rendered text is redacted once more. It is
computed at consumption, not stored, so receipts and artifact references are
unchanged. The terminal reviewer gets no `flow-diff` for the step it reviews:
its packet already carries that diff. A parallel group's members, which get no
packet, do get it.

A later writing or planning step may read an earlier `patch` after the
workspace moved on: `artifacts.validate_content(..., moved_on_ok=True)` (and
`load`) admits a `MOVED_ON_READABLE` type (`patch` only) and the prompt
carries a `[garuda]` note that the workspace has changed since, with Garuda's
diff then including the later changes. The engine decides per consuming step
(`_reads_moved_on`): a step that may edit or that outputs `plan`, and outputs
no `review` or `findings`; never the terminal reviewer (it always outputs
`review`) nor a parallel group. `_inputs` decides this from the step itself,
so its signature is unchanged. Everyone else keeps
`flow.input_stale`, the terminal review keeps `flow.review_stale_candidate`,
and `review` / `findings` stay workspace-bound for every reader. Other callers
of `load` / `validate_content` (starter evidence, the handoff scenario) keep the
strict default.

`ARTIFACT_VERSION` stays 1: the reference has no new field, the stored content
is still the block's text, and old flows on disk load and resume as before (a
resumed writer that consumes an old stale `patch` now runs with the note).

## 2026-11-27: A Claude usage limit pauses a flow; quota recovery resumes it after the reported reset; the approval park wait is configurable (#834)

Since #824 a Claude limit is typed (`AcpUsageLimitError`, recorded by type name as
the step session's `error_code`) and its validated reset is kept as `error_limit`,
but a flow step that hit it failed the flow (`flow.step_failed`) and quota recovery
admitted only flows with a Codex role. The engine now puts the session's validated
`error_limit` in the step's `stop.cause.limit` (any harness, any step), and a plain
step of a `claude` role whose cause code is a limit code (`LIMIT_CAUSE_CODES`)
stops with `flow.quota_wait`. This applies whether or not recovery is enabled.
Excluded: a checked flow, which keeps `flow.step_failed` because its resume contract
(`RESUMABLE_CHECKED_STOPS`) settles that code and recovery refuses checked flows
anyway; parallel group members, also refused by recovery; and Codex, which keeps
`flow.step_failed` and its proved account read, so no Codex test changed.
`flow.quota_wait` is not in `RETRYABLE_STOPS`, so a retrying Claude step that hits
its limit no longer burns its retries against the limit.

Claude has no documented read-only quota interface (`/usage` is interactive), and
the design keeps "a reset timestamp is a hint, not proof". The only Claude evidence
recovery uses is the reset Claude reported with the stop, and the tick never
probes or prompts. `quota_recovery.claude_limit` accepts only a settled, closed
`flow.quota_wait` receipt of a `claude` role with a limit cause. The record gets
`quota_source: claude`, `reset_at`, `rate_limit_type` and
`next_check = reset + 120 s`. The tick dispatches such a row only once
`next_check` has passed, through the same claim, admission, evidence, workspace,
configuration and source checks as Codex. A missing reset, or one already passed
(a stale snapshot), still pauses and backs off 1 h, 2 h, 4 h, then every 8 h,
counted by consecutive such pauses. Admission of a Claude row refuses a resume
before the reported reset (`RecoveryWaiting`, so manual `flow resume` gets
`flow.quota_wait` and the row keeps waiting). It skips the Codex probe, and a
Claude-only flow is admitted without probing Codex. No account identity is bound
for Claude. The refusals for checked, dashboard-owned, parallel and retrying
flows are unchanged: they concern continuation contracts, not the quota source.
`recovery enable` requires the Codex executable only when the user garuda.yaml
has no roles or a role (or fallback) on Codex; with Claude-only roles it installs
without one and records `codex_executable: null`, and the wrapper's `PATH` is the
installing one. A Codex flow without a recorded executable has no probe and blocks
(fail closed). Codex rows project exactly as before; only Claude rows add `quota_source` and `rate_limit_type`. `flow show`
prints `limit: <window>; resets at <UTC>` from the stop cause, plus the
recovery record's reset.

`garuda run` already printed the reset (#827). The CLI has no exit-code convention
for limits (1 is a failed run, 2 a refusal, 3 a stopped flow), so it still exits 1.

`approvals: {park_timeout_sec: N}` in garuda.yaml (30..86400, default 300) sets how
long a background run's parked approval waits before it times out as a denial.
The layers resolve like consult limits: a project value counts only when it is
below the user's (or the default), so a project can only lower it. It is in the
resolved configuration only when set, so existing admission digests are
unchanged. `run_acp_task` and `run_agent_task` read it with
`garuda_yaml.park_timeout_sec(workspace)` only when approvals are external
(background and dashboard flow steps in the owned worker). An unreadable configuration there keeps 300 s and logs a warning.
Foreground terminal runs and the ACP server's runtime keep the broker's 300 s.

## 2026-11-27: Configured flows can run in their own worktree, with checkpoints and rollback

Every configured flow ran in the user's checkout: `service.py` forced
`isolation = "shared"` unless a dashboard starter launched a role `run`. A
12-hour unattended writer step there blocked the user's own work, and nothing
could undo damage it did late in the run.

A flow may set `isolation: worktree` (`garuda flow run --isolation` overrides
it; `shared` stays the default and `auto` is not offered). The parser emits the
key only when written, so a flow without it keeps its definition digest
(pinned by a test). A new worktree flow pre-allocates its session id and enters
the starter machinery, `run_workspace`, which creates the worktree from `HEAD`
and discards it if the flow never began; the runner gets `execution_workspace`
and `worktree_plan` exactly as a starter run does, so the lease, review
packets, owned checks and evidence all bind to the worktree while
configuration and the check request stay frozen against the source checkout.
A resume rebuilds the execution workspace from the recorded metadata and
refuses a missing or replaced worktree. Integration is the existing `sessions
merge`; a checked flow merges only after its checks passed and no flow merges
while running or quarantined. Dashboard flow starts refuse a flow with
`isolation: worktree` (`flow.isolation_unsupported`): their admitted authority
binds the shared checkout, and the dashboard path is otherwise unchanged.

Checkpoints (`garuda/flows/checkpoints.py`) are taken after every step
attempt's receipt and journal entry are durable (`_record_step_receipt` and the
parallel group's receipt). `checkpoint(flow_dir, workspace, label, *, step,
attempt)` copies the worktree's index to a temporary `GIT_INDEX_FILE`, runs
`git add -A`, `write-tree`, `commit-tree` (parent: the worktree's `HEAD`, never
the previous checkpoint, so a pruned one becomes unreachable) and a
create-only `update-ref refs/garuda/<flow>/<n>`, all with the snapshot module's
sanitized Git environment. It returns the ref, the previous ref for an
unchanged tree, and `None` outside a Garuda worktree; a turn loop may call it at
each turn end. Records go to `checkpoints.jsonl`, never the journal, which
keeps two entries per attempt. Past 64 the oldest are pruned except the first
and the last. A refused checkpoint is recorded and never fails a settled
attempt. Unlike `snapshot_proto.capture`, `git add` honours the repository's
own configured filters; global and system config are not read.

`garuda flow rollback FLOW --to N` refuses a shared flow and a flow recorded
running, takes the flow's own lease on the worktree (refused while any step or
check holds it), checkpoints the current state, then switches a scratch index
from the current tree to the checkpoint's with `read-tree --reset -u`, so the
worktree's HEAD, branch and index are not changed and ignored files stay.
Refs are pruned when `remove_worktree` removes the worktree and, when a new
worktree flow starts, for flows whose newest checkpoint is older than
`sessions.keep_days`.

## 2026-11-27: Review rounds get a round brief from flow memory (#816)

Round 2+ of a reviewed step used to start fresh sessions told nothing of the
earlier rounds. `garuda/flows/memory.py` now builds a bounded brief from
Garuda's own records only: `facts()` gathers the step's receipts (attempt,
status, stop code) and the review `history`; `coder_brief()` and
`earlier_reviews()` render them within `BUDGET` (8,000 characters). It is a
small general API so retries, crash continuation and session rotation can use
it later; only what #816 needs is implemented. Check results are not in the
brief: acceptance checks run after the review settles, so a review round has
none to report.

The reviewed step's round brief replaces the bare findings block (it renders
the findings with `render_findings`) and adds the round, the "already in the
workspace, inspect, do not redo" instruction, its attempts, its change list
(each path JSON-quoted, so a file name cannot forge a line) and its previous
artifacts of the reviewed candidate in a `flow-note` fence. The reviewer's
earlier rounds go in the packet as `earlier_reviews` (round 2+ only) with a
`[garuda]` line asking it to check each finding was addressed first.

`PACKET_VERSION` stays 2: the field is additive, absent in round 1 (so round-1
packets and digests are byte-identical), and `build_packet` adds it before
hashing, so `packet_digest` covers it. Nothing else reads a packet's body:
`_review_approved`, `trajectory.py`, `verification_records.py` and the
dashboard read only the digest and the candidate, which are unchanged.

Trimming is deterministic and in priority order: notes are shortened, then
dropped; older rounds summarised (counts by severity), then dropped; the
latest findings cut to their first lines; the file list last. Every cut is
stated.

Determinism across `flow resume` and quota continuation: each `history` entry
now records `candidate` (`attempt`, up to 50 `changed` paths and
`changed_total` from that round's packet). The brief takes its change list and
notes from the latest round's candidate and ignores attempts after it, so an
attempt stopped by a quota pause (with partial edits) does not change it; the
continuation note already covers that. The checkpoint itself is unchanged
(findings stay raw, the brief is rebuilt, never saved). A checkpoint from
before this change has no `candidate`: its brief says the change list is
unknown and takes the latest attempt with outputs as notes.

Reuse: `garuda/context/brief.py` is session-shaped and HTML-escapes; only its
redaction helper (`_redacted`) is reused. Fencing and rendering are
`prompting.fence`/`render_findings`, so the brief shares the prompt's marker.

## 2026-11-27: Flows hold up for 10-12 hour steps (#837)

Six bounds were sized for short steps.

The ACP trail (`acp-events.jsonl`) was appended per event and never rotated. The
adapter now writes through `garuda.observability.event_log.append`, which renames
the active file to `acp-events.NNNNNN.jsonl` (the next number) when the next line
would pass `ROTATE_BYTES` (64 MiB) and deletes rotated parts beyond
`KEEP_ROTATED` (8), oldest first. The active name is unchanged, so liveness by
mtime and every legacy single-file session read as before. Readers walk
`part_paths` / `iter_lines` in order: the trajectory and `flow export` (one
16 MiB / 5,000-event budget across all parts; the summary gains `parts` and
`pruned` only when there is more than one part or early parts were deleted),
lanes (projected to `kind` and `segment_id` so a large trail is not held whole),
the conversation view behind `sessions show`, `garuda run --trajectory`
(concatenated) and the dashboard trail (`interfaces/web/reads.py`
`external_trail`, one line through `event_log.open_trail`). The bounded
failure-evidence and support readers still read the active file only, within
their 4 MiB source bound, and now mark coverage `clipped` when rotated parts
exist (`acp_trail_coverage`). `pruned` is "lowest kept number is not 1", which
the predictable names make cheap.

A heartbeat that raised ended `race`. `WorkspaceLeaseGuard._renew` retries a
storage failure (`OSError`, or a plain `LeaseError` caused by `OSError` /
`StorageError`, which is what `_locked` and `_read_all` raise) up to
`HEARTBEAT_RETRIES` (3) times, `ttl / 12` apart, and never past
`last success + ttl`; the first attempt is at `ttl / 3`, so the last retry lands
at 7/12 of the TTL. `LeaseConflictError` and a missing record are never retried.
Ownership is not extended by retrying: the record's `heartbeat_at` moves only on a
successful write.

The owned worker's result was cut to its last 32 KB while an artifact may be
64,000 characters, so the tail lost the opening tag and extraction refused.
`MAX_RESULT_OUTPUT` is 262,144 bytes (above 64,000 four-byte characters). The
socket reader's line limit is `RESULT_REQUEST_LIMIT` (6x that plus 64 KiB, the
worst case of JSON `\u` escaping); every request other than `result` is still
refused above `CONTROL_LIMIT`, and nonce, sequence, peer credential and result
shape checks are unchanged. `role_worker.py` is untouched; it already calls
`bounded_output`.

Check limits are a top-level `check_limits: {timeout_sec, phase_timeout_sec}`
(the `checks` key is a list): 1..14,400 and 1..43,200, defaults 900 and 3,600.
`resolve` lets the user set any value; a project value above what the project
would otherwise get is `config.project_widening`, not a silent clamp (a project
that needs more should hear that it did not get it). `freeze_resolved_checks`
passes them into `CheckLimits`, whose maxima (`LIMIT_MAXIMA`, also used by the
durable record check) are now 4 h / 12 h, and `REQUEST_LIMITS["acceptance"]`
allows 4 h. Default requests are byte-identical, so saved request identities and
resume comparisons are unchanged. `garuda run --check` passes `timeout_sec` to
`run_check`.

`REQUEST_LIMITS["role"]` capped the owned worker at 3,600 s, so a checked step
with `deadline_min` above 50 (backstop deadline + 600 s) was refused at
activation; it is now 7 days + 600 s, the `deadline_min` maximum. Without a
deadline the backstop stays 3,600 s; a worker it kills now raises
`StepBackstopExceeded(CleanupUncertain)` carrying a `stop` record
(`flow.step_backstop`, the step, a message naming `limits.deadline_min`). The
engine's crash path writes it as `flow_stop` beside the unchanged `quarantined`
state, so `flow show` prints it through `_flow_stop_line`, and the CLI's
cleanup-unproved error uses it.

An approval now records `coverage` (`rv.packet_coverage`: `partial` when the
packet's changed list or diff excerpts say `complete: false`, `complete` when
both are true, else `unknown`) and `flow show` prints one line per approval. It
is read from the packet after the digest is taken and `_review_approved` does not
look at it, so digests and approval rules are unchanged.

## 2026-11-27: Each flow step attempt records what it cost and how much context it used (#832)

Cost and context changes to flows must be measured. The ledger kept only the
last `usage_update` per segment, so a session's peak context was lost, and a
receipt kept no split of its prompt. A live baseline (`pair2`, two rounds, Claude)
showed a fresh Claude session starts at about 22k tokens of context before any
work and Garuda's prompt is 1-7% of it: the count of sessions is the lever.

`record_turn_acp_usage` now also folds all of a turn's reports into the
session's `usage_summary` (per segment: `reports`, `first_context_used`,
`peak_context_used`, `last_context_used`, `context_size`, `cost_usd`, `model`;
at most 16 segments; never the raw reports), read by `usage.usage_summary`.
The ledger rows and `reported_usage` are unchanged.

`prompting.assemble(sizes=[...])` returns the prompt's parts in order with their
chars (they add up to the prompt's length). The engine adds a receipt field
`measure` (new `garuda/flows/measure.py`): prompt chars, `est_tokens` (chars / 4,
labelled an estimate), parts, sessions, turns, tool calls (from each session's
event trail), `duration_ms`, the combined usage summary, the raw harness
`stop_reason`, `approval_denied` (from the turn's closing lifecycle event) and
`liveness` (from `StepResult`, #828), and `per_session`. A parallel group's one
receipt measures every member's session. Additive: receipt status, the two
journal entries per attempt, digests and resume are unchanged; old receipts and
sessions read as `null`. `flow show` prints one measure line per attempt (counts
a later turn loop records on the receipt, `sessions`, `turns`, `rotations`,
`continuations`, `repairs`, show when present) and a total; `--json` and export
carry `measure` and `summary.measure`.

## 2026-11-27: A long step's rotation brief comes from flow memory

The turn loop (#842) shipped a minimal `default_brief` in
`garuda/flows/long_step.py` for a long step's fresh harness session and said
flow memory should replace it. `garuda/flows/memory.py` now has
`rotation_brief()`, and `long_step.memory_brief` (the default brief provider)
renders it; `default_brief` and its own fencing, bounding and reason wording
are gone. The provider interface (`brief(reason, progress) -> str`) stays, so
tests and callers can inject one, and `progress` now also carries the records
the default is built from.

Inputs, all Garuda's records: the attempt's progress records
(`progress/STEP-ATTEMPT.jsonl` as written so far, plus the turn that ended the
session), the declared outputs still missing, the rotation reason and the
turn spec's new `memory` field. That field holds the step's earlier attempts,
taken from its receipts (`memory.earlier_attempts`, at most 32, receipt-shaped
rows), and `review` (`memory.review_context`: round, `max_rounds`, reviewed
candidate attempt) in a review round 2+. Both are computed by the engine
before launch, so an owned worker, which only gets the spec, builds the same
brief. `_valid_spec` checks them strictly.

The rotation brief follows the round brief's rules. Its budget is `BUDGET`
(8,000 characters; `long_step.MAX_BRIEF` is now that value, not 6,000), and it
uses the same `_clean` redaction of every value. The change list is rendered
by the same function, with JSON-quoted paths, so a path is no longer fenced as
agent text. Agent text (the last turn's denied-action descriptions, the last
progress note) goes in `flow-note` fences with their turn, introduced by
`[garuda]` lines. Trimming uses the same `_trim_notes` and order: notes first
(the progress note, then the denials), then the earlier attempts and sessions
(summarised, then dropped; the analogue of older rounds, since a rotation brief
has no findings of its own), then the file list. The marker is chosen by the
caller from `bodies()`, as for `CoderBrief`, so the brief is deterministic for
the same records. `facts()` and the new helpers share `_attempts`, and
`_files_line` and the note rendering are shared with the round brief.

Round consistency, decided: reference, do not repeat. A rotation re-sends the
step prompt first (as #842 shipped), and in a review round 2+ that prompt
already contains the round brief verbatim. The rotation brief names the same
round and `max_rounds + 1` and the candidate attempt that round reviewed, and
says the round brief still holds. It leaves the findings, earlier rounds and
the attempts up to the candidate to the round brief, lists only the attempts
after the candidate (for example a quota-paused one), and labels its file list
"as Garuda measured them after turn N". Restating the round facts would spend
budget twice and could drift when the two are trimmed differently.

## 2026-11-27: A hard-killed checked flow continues on proof; `flow show` shows the live step (#856)

A checked flow whose parent died hard (SIGKILL, OOM, reboot) mid-step had no
way forward: `flow resume` refused `flow.recovery_required`, and after
`garuda runtime recover` it refused `flow.interrupted_unsettled` ("start a new
flow"), although the step ran under the owned worker's Linux subreaper.

Decided: `flow resume` of such a flow (new `garuda/flows/crash.py`, called from
`FlowExecutionService.resume`) continues it only on proof that the attempt's
whole tree is gone. The proof needs facts nothing recorded before, so the
owned launch path now writes a per-attempt **launch record**
(`flow/launches/STEP-ATTEMPT.json`, new `garuda/flows/launches.py`): the step
session id, backend `linux-subreaper`, the supervisor identity once prepared,
`phase: activating` before activation and the worker command identity after,
and the parent lease owner. Proof: the journal ends with the only unsettled
intent; the flow's owner is dead; the record shows the subreaper and a usable
supervisor (and command, when activation began); supervisor, worker and lease
owner are dead by pid and start identity (`owner_liveness`, which also checks
the groups they led); then exactly what `runtime recover` proves (step workers
gone, recorded containers absent, dead-owner leases and slots reclaimed under
the lineage scan); then `descendant_scan` of the lease owner is empty and no
live lease or slot names the flow. Any gap writes nothing and raises
`flow.interrupted_unsettled` (or `flow.recovery_required` while the owner may
live) naming the uncertainty and the next command. A record in
`phase: activating` without a command is refused: the worker may exist with
an unknown identity. A missing record (older Garuda) is refused too.

On proof, `FlowRunner.run(crash=...)` reopens the evidence like a checked
resume, but the trust anchor is the on-disk history, not a stop checkpoint:
the original check request must be unchanged, the journal must be the settled
pairs plus the one intent, and the boundaries must cover exactly the settled
attempts (a parent killed between a boundary and its receipt is refused). The
crashed attempt gets a boundary of the workspace as it was left and a receipt
(`stopped`, `flow.interrupted`, `crash`: the proof; no `closure`, since there
is no ECHILD receipt), so the journal keeps two entries per attempt; the step
runs again as the next attempt. A `long_run` step's next attempt after any
`flow.interrupted` attempt appends `memory.rotation_brief` (reason
`interrupted`) built from that attempt's progress file. Unchecked flows keep
the quarantine; the message now says what is uncertain and to start a new
flow. Quota recovery does not apply (it never runs checked flows).

Live status: one read-only function, `read_model.flow_in_flight`, surfaced as
`flow()["in_flight"]`, printed by `flow show` and as `live` in `--json`, for
the dashboard to reuse. It reads the journal's open intent, the launch record,
the progress file tail, the step session meta and record mtimes; it takes no
lease. To make a step visible before its receipt, unchecked launches also
write the launch record and the step session carries `flow_step` from its
creation, and the progress file gets a `start` line (no `turn`, which readers
already skip) when the attempt starts; turn records gain `at`. All additive.

## 2026-11-27: A flow role may allow-list shell commands (#861)

In a flow nobody answers a harness's `session/request_permission`: a
foreground step's asks are denied, and a background step's park and then time
out. A live Claude coder asked to run `python -m pytest tests/test_textkit.py -q`,
was denied, and still reported a test result. The owner chose an opt-in,
per-role allow-list over a blanket "allow commands" mode.

`roles.NAME.approvals.allow` is a list of shell-glob patterns (at most 32, each
at most 200 characters, no duplicates). A pattern that holds a refused
character could never match and is refused, and so is one whose first word is
not a literal program name (`*` is not a pattern). Layering reuses the
`consult` rule in `_narrow_role`: the user file defines the list, and a project
role may keep a subset or `[]`, or leave the key out and inherit it. Adding a
pattern, or an allow-list on a role the user did not define, is
`config.project_widening`. A shared top-level `approvals.allow` was left out:
the top-level `approvals` block is one a project may lower, and a default for
every role would reach reviewers and planners too. A role without the key keeps
its parse, its role digest and every flow digest (golden test).

Matching (`garuda/acp/allow_list.py`) is fail-closed. Only a request whose
`toolCall.kind` is `execute` and that offers `allow_once` is eligible. The
command comes from `rawInput.command`, never from the title: a string, a
`[sh|bash|zsh|dash, -c|-lc, script]` argv (the script), or a list of plain
words (any quote or space in a word makes it unreadable). A `rawInput.cwd`
outside the workspace refuses. The raw command must not hold `;` `&` `|`
backtick `$` `>` `<` `\` or any control character other than tab (so a newline
cannot hide behind whitespace collapsing), and must be at most 2,000
characters. It is then trimmed, whitespace is collapsed, and the whole text is
matched with `fnmatch.fnmatchcase`.

Where: `ApprovalBroker.allow_list()` builds the decision, and the adapter
(`AcpRuntime.allow_commands`) asks it before the usual handler, after the
plan-mode and consult checks. A match is recorded first, as an `approval:<id>`
record with `via: allow_list`, `decided_by: allow_list`, `pattern`, the
redacted normalized `command` and `tool_kind: execute`. Only then is
`allow_once` sent. A record that cannot be written leaves the ask to the usual
path, and so does a cancelled session. The answer goes through
`permission_response`, so the turn's `_denied` list, the long step's progress
`denied` and `approval_denied` stay truthful. `approval_summary` adds
`allow_listed` only when non-zero, so existing summaries are unchanged.

Who: `run_acp_task(approvals_allow=...)` is passed only by flow launches
(`flows/launch.py` in process, `runtime/role_worker.py` for owned/background
steps), through `roles.step_allow_list`. It returns nothing for a no-edits step
or role and for a read-only (confined) role, and `run_acp_task` also ignores it
whenever the run is read-only or confined. `garuda run --role` does not pass it,
because an attended run asks a person and a headless one denies as before. The
SDK does not pass it either. The role record on a session lists the patterns
(`role.approvals_allow`) when there are any. The dashboard's approvals view
does not yet show `decided_by`.

## 2026-11-27: Redaction keys on credential names and secret-shaped values (#870)

The `credential` pattern in `garuda/context/redact.py` took any word that
ended in `pass`, `secret` or `token` before `:` or `=` as a key, and any next
token as its value. Since #812 flow artifacts are redacted before storage, and
briefs redact again, so a plan line such as `Verification: tests pass: 3
passed` reached the next agent as `tests [REDACTED:credential] passed`,
`def run(bypass: bool = False)` lost its parameter, and a diff excerpt with
such a line was withheld from the reviewer. On main, 37 of the 53 lines of
ordinary prose and code in the new corpus were redacted.

The regex still finds candidates; `_credential_value` now decides. The key is
a whole name (it cannot start inside an identifier) whose last part is a
credential word. Strong words (`password`, `passwd`, `passphrase`, `api_key`,
`access_key[_id]`, `secret_key`, `private_key`, `client_secret`,
`auth/access/refresh_token`) are credentials alone. Weak words (`pass`, `pwd`,
`secret`, `token`) count when they end a compound name (`DB_PASS`,
`GITHUB_TOKEN`, `self.token`, `x-auth-token`, `dbPassword`) or stand alone
before `=` (`token=...`, `PASS=...`). A bare weak word before `:`, a weak word
glued to capitals (`XPASS`, `BYPASS`) and a bare `pwd` (`PWD=/home/me`) need a
quoted value or a high-entropy one (8+ characters with mixed case and a digit,
or 16+ characters at least a fifth digits). `bypass`, `compass`, `passport`
and `password_hash` are never keys.

A value is let through when it is code rather than a literal: a type or literal
keyword (`str`, `Optional`, `None`, `true`), a call or index (`getpass()`,
`os.environ["X"]`, `tokens[0]`), a reference (`$DB_PASSWORD`, `${...}`,
`{{ secrets.X }}`, `%VAR%`, a dotted path such as `settings.SECRET_KEY` or
`process.env.X`, a credential-named identifier such as `password=password`), a
placeholder (`<your-password>`, `xxx`, `***`) or punctuation only. A Python or
TypeScript annotation before `=` is skipped, so `password: str = "x"` is
judged on `"x"` and now redacted. Everything else fails toward redacting: any
quoted literal after a credential key, and `password: <any word>`, so prose
such as `Reset password: the link` is still redacted. `password_hash = ...`
is not redacted, since a hash is not a credential and the old pattern did not
redact it either. A rejected candidate is rescanned from its value, so
`tests pass: token=...` still catches the token.

Two token shapes were tightened as well: `bearer` needs a digit or a dot inside
the token, or 20+ characters (`bearer authentication` is prose), and `npm_`
needs 30+ characters (`npm_lifecycle_event`). The `AssertionError: token:
expected` special case is gone; the weak-key rule covers it. Callers are
unchanged: findings still count one per match, so `artifacts.store`
`redactions` and the JSON-aware review redaction (#835) keep their numbers for
real secrets and now find nothing in ordinary text.
`runtime/selection/explain.py` keeps its own deliberately broad substring
screen. The corpus in `tests/test_context_redact.py` holds 57 true positives
and 53 true negatives, including the live examples from the issue.

## 2026-11-27: An owned step's approval waits for its broker, not the control socket (#869)

An owned step's worker asks its parent for an approval over the role control
socket. That socket had one 10 s timeout for every call, so an approval that
was not answered within 10 s timed out inside the worker. The broker recorded
`via: answerer, outcome: deny` at 10.0 s, and the socket's buffered reader was
then unusable. The worker's `result` call failed, and the step ended as "the
role worker exited without a result (exit code 1)". The parent's dashboard
responder still accepted the later Allow, but nothing was listening for it.
This affected foreground dashboard flow and run starts, whose parent answers
through the dashboard's 300 s queue. Background steps park on the file channel
in the worker and never send an approval over the socket.

The fix keeps the 10 s timeout (`CONTROL_TIMEOUT`) for every lease call
(`acquire`, `check`, `release`, `quarantine`, `result`). It gives `approve` a
separate timeout: the parked request's own `expires_at` plus `APPROVAL_MARGIN`
(30 s), or the default park timeout from now when the request has none. The
margin is there because the parent parks the ask a moment after the worker's
broker does, so the parent's timeout reply lands just after the worker's
deadline. The worker's answerer is now `RoleApproval`
(`RoleControlClient.answerer`). The broker passes it the request through
`ask_request`, as it already does for the terminal approver. The exchange runs
in a thread, so the worker's loop keeps running while the request waits: the
broker's own timeout fires on time, and the harness I/O and the step's
deadline and silence watchdogs keep working. A lock keeps calls in order.

Liveness is the kernel's. The socket has only the parent at its other end, so
a parent that dies closes the socket, and the waiting `recv` returns at once.
A supervisor that dies makes the parent settle the step, which closes the
socket too. `RoleApproval` turns that into
`Unanswered(disconnected)`, and a reply that never comes within the deadline
plus the margin becomes `Unanswered(timeout)`. The broker audits both as
non-answers, and neither one allows. We considered a heartbeat on the socket
and rejected it. It would change the strict one-request, one-reply protocol
that the parent's nonce and sequence check relies on. The only extra case it
would catch is a parent that is alive but wedged, and the deadline already
bounds that case, with the supervisor's backstop behind it. A call whose reply
was lost (a timeout, EOF or a partial line) marks the channel broken. Every
later call then refuses with `LeaseError` instead of reading a stale reply.

The lock held during an approval starves nothing. The worker never renews
the workspace lease: the parent's `WorkspaceLeaseGuard` heartbeat renews it
every TTL/3 on the parent's loop, and the parent awaits the approval without
blocking that loop. The worker's other calls (`acquire`, the one-off `check`
from `start_heartbeat` and before each `race`, `quarantine`, `release`,
`result`) are made between turns, never while a prompt's approval is pending.
A test answers after about 25 lease TTLs. It checks that the lease is never
stale and that no other call reaches the parent during the wait.

What stays the same: an answer after the broker's deadline is recorded as
`via: timeout`. The parent's late reply is then read and discarded within the
margin, so the worker can still report the step's result. Allow-list decisions
(#862) never reach the socket. `decided_by`, `via` and `outcome` records are
unchanged. `RoleControlClient.approve(action)` without a deadline still works
for direct callers.

## 2026-11-27: The live step view judges silence and lists recent turns (#856)

The live status (`read_model.flow_in_flight`) said how long a running step had
been quiet but not whether that was a problem: a long tool call, a parked
approval and a stuck harness all looked alike, and the turn history needed the
whole progress file.

Decided, additively: `flow_in_flight` gains `silence_limit_sec` and
`tool_silence_limit_sec` (the step session's recorded `limits`, from
`limits.silence_min` / `tool_silence_min`, #833; `null` when not set),
`tool_in_flight`, `approval_parked`, `silence_state` (`ok | tool_running |
approval_parked | warn | over`, `warn` from 80% of the limit that applies now,
`null` unless a step is running; a parked approval wins, as it never counts as
silence) and `recent_turns` (the last 10 progress turn records, newest last,
from the existing bounded tail read). `flow show` prints one `silence:` line
for a running step.

The tool and approval facts live only in the adapter's memory, so the flow
persists them for read-only readers: `AcpRuntime.report_status(callback)`
(opt-in, like `watch_silence`) calls `callback(tool_in_flight,
approval_parked)` from the turn's drain loop when the pair changes and
`(False, False)` when the turn ends; it also turns on tool-call tracking
without a silence limit. `run_acp_task(status_report=...)` passes it on. The
engine sets `StepLaunch.status_path` only for an ACP flow step with `limits`
or `long_run`; the in-process launcher and the owned worker (request key
`status_path`, absolute `*.status.json` only) wrap it in
`garuda.flows.live_status.StatusWriter`, which writes
`flow/progress/STEP-ATTEMPT.status.json` (`{tool_in_flight, approval_parked,
updated_at}`) atomically and owner-only, only on change and at most once a
second; a change inside that second is written when it is up. `garuda run`,
the SDK and steps without limits pass nothing, so nothing is tracked or
written and their behaviour is unchanged. A missing or malformed file reads as
unknown (`null`).

## 2026-11-28: A checked flow waits out a Claude usage limit and continues under its checks

Since #834 a Claude limit stops an unchecked flow with `flow.quota_wait`, and quota
recovery's tick continues it 120 s after the reported reset. A checked flow
(`--check`) kept `flow.step_failed` (`_limit_pause` excluded `verification_request`
flows) because `flow.quota_wait` was not in `RESUMABLE_CHECKED_STOPS` (so no resume
checkpoint would be written) and recovery refuses checked flows. The owned worker's
result was never the gap: the step session records `error_code` and the validated
`error_limit` for owned and in-process launches alike, and `_step_cause` already put
`cause.limit` into the checked stop. A long checked run therefore stopped at the
5-hour limit and waited for a person.

Decided: `_limit_pause` no longer excludes checked flows and `flow.quota_wait` is in
`RESUMABLE_CHECKED_STOPS`, so a checked limit stop settles exactly like the other
resumable checked stops: the attempt's tree is proved closed (`_closed_step`) and its
evidence boundary taken before the receipt, the journal keeps two entries per
attempt, and the stop gets its `flow_resume_checkpoint`. Continuation is not done by
the tick (the design rejected a sleeping worker for unchecked recovery because it
loses recovery when the process exits; a checked flow's continuation needs the
original check request that only `flow resume` restores, and the process that ran
the flow is the natural owner). `garuda/flows/checked_quota.py` waits in the CLI's
`flow run --check` / `flow resume` process (`FlowExecutionService.run/resume(...,
wait_for_quota=True)`; other in-process callers are unchanged unless they pass it).
It accepts only a settled stop: stopped, CLI checked (`flow-verification` policy, no
operation/background/check-phase keys), its checkpoint present, no unsettled intent,
the journal ending with the receipt of a `claude` attempt stopped `flow.quota_wait`,
ECHILD closure (`linux-subreaper`, `exited`) and an evidence boundary, a limit cause
with a validated reset in the future. It sleeps until reset +
`CLAUDE_RESET_MARGIN_SEC` (in steps of at most 60 s), then requires the same stop and
checkpoint id before continuing through the unchanged checked resume path
(`_resume_inputs`, the original request and flow definition, `_evidence.resume`),
which refuses any change exactly as a manual resume. The runner's `quota_continued`
gives that continuation the same `QUOTA_NOTE` / `how="quota"` brief as a recovery
continuation. A repeated limit waits again only for a strictly later reset, so a
stale reset cannot loop; no reported reset or a passed one leaves the plain
resumable stop, as an unchecked flow without recovery. There is no maximum wait
beyond the validated `resets_at` range, as for the unchecked path.

While waiting the process publishes `flow_quota_wait` (step, attempt, reset, window,
`resume_at`, checkpoint id, owner) and clears it before continuing or when cancelled.
`read_model.flow_pause` reports `resume: automatic` for a `flow.quota_wait` stop
while that owner is alive, else `manual`; `flow resume` refuses with
`flow.quota_wait` beside a live waiter. Killed while waiting, the stop is still the
settled resumable one: `flow resume` waits for a future reset first, or runs at once
after it. Dashboard-started checked flows record `flow.quota_wait` (no checkpoint,
since they have no CLI checks) and keep the `flow.operation_managed` resume refusal;
nothing waits for them. Codex limits keep `flow.step_failed`. `_limit_failure` stays
for checked limit stops recorded as `flow.step_failed` before this change.

## 2026-11-28: A dashboard-started flow resumes through its owned gateway

A flow the dashboard started resumes only as a version-3 operation of the owned
flow gateway (`POST /api/scenarios/resume`), never through `garuda flow resume`,
which keeps refusing every operation-managed flow (`flow.operation_managed`, now
naming the owned resume; this also covers checked owned flows). The CLI cannot
reach the loop-owned gateway, its approval broker or its ceiling, and calling the
dashboard over HTTP would make the CLI hold its token.

Admission recompiles the start's record (`compile.recompile_recorded`: the
recorded compiled task, sources and inputs; everything that grants authority
resolved again) to the start's exact plan digest, and recomputes the authority
digest under the start's server epoch with the current ceiling; either mismatch
refuses (`flow.resume_definition_changed`, `flow.resume_authority_changed`).
`engine.owned_resume_check`, repeated by the engine under the lease, admits only
a checked flow's resume checkpoint or, without checks, a stop in
`RESUMABLE_CHECKED_STOPS` or an interruption between steps; `flow.quota_wait` only
after its reset plus margin. A per-flow claim (`resume-<session>.json`) admits at
most one unfinished resume while its owner may be alive. The engine publishes
`flow_resume_operation` with the running state after every check and before any
step; the start's `flow_operation` never changes. A failure before that binding
is a proved refusal only when it proves nothing launched: a pre-binding stop
whose cleanup or evidence is unproved (`engine.QUARANTINE_STOPS`, or a raw
`CleanupUncertain`) quarantines the flow and settles the operation quarantined.
After the binding the start's terminal/quarantine/uncertain rules apply and
nothing is replayed. An operation this process ended but could not record is
kept in the gateway's memory and settled by its next request (503 while the store
stays unwritable); another process's unfinished resume whose owner is neither
proved alive nor dead refuses with `flow.resume_owner_unknown`. A retry with the
same operation ID returns the recorded operation before any scope revalidation,
and a start or resume a later resume continued projects its own record only.

To make owned flows resumable at all, owned flow starts now settle a proved-closed
interrupted attempt as `flow.interrupted` (`StepInterrupted`, as checked CLI flows
since #760), record review continuations, and a checked owned start saves its
check selection and stop checkpoint (`verification_cli_checks` is allowed with an
owned flow-kind binding). A parent killed hard mid-step still leaves an unsettled
attempt that refuses: crash continuation proves only CLI checked flows.

## 2026-11-28: A hard-killed dashboard flow continues on the checked crash proof

A dashboard killed hard (SIGKILL, OOM, reboot) while an owned step ran left that
attempt unsettled, the flow `running` and its operation `admitted` under a dead
owner; the owned resume refused it (`flow.recovery_required`, then
`flow.interrupted_unsettled` after `runtime recover`), so the flow was lost.

Owned workers have the same proofs as checked CLI steps: every dashboard flow
step (checked or not) runs through `launch_owned_step` / `execute_owned_role`
under `LinuxProcessSupervisor` (subreaper plus `PDEATHSIG`), which writes the
same per-attempt launch record (supervisor, `activating`, worker command, parent
lease owner); the dashboard process is the flow's owner, the lease owner and the
operation's owner; Docker-confined steps record their containers, which
`runtime recover` proves absent. Decided: `crash.prove(owned=True)` proves
exactly the checked facts for a dashboard flow (`crash.applies(owned=True)`: an
owned or checked-owned policy with a `flow_operation`, not background, not a
role run, before any check phase), with owned refusal text pointing at the owned
resume. Nothing is weakened: a missing record, `activating` without a command,
a live or unknown process, a lineage survivor, or a lease or slot left refuses
`flow.interrupted_unsettled` (or `flow.recovery_required`) and writes nothing.
Non-Linux hosts never reach it (the gateway refuses resume,
`starter.ownership_unavailable`); background (queue) flows and worktree
isolation stay outside the owned resume as before.

Where: only at the owned resume, never on gateway startup and never through
`garuda flow resume` (still `flow.operation_managed`). Admission
(`FlowStartGateway._resumable`) runs a `dry` proof, read only: the process
facts, without reclaiming or checking holdings. Once the version-3 operation
holds the flow's resume claim (prepared, then launch-authorized), `_execute`
runs the full proof, which reclaims the dead dashboard's holdings as
`runtime recover` does, then settles the dead dashboard's admitted operations of
the flow `terminal`/`interrupted` (new `LaunchIntentStore.settle_lost`: only an
`admitted` record bound to that session whose recorded owner is proved dead
under the store lock; the record keeps its owner). `resume_prepared(crash=...)`
passes the proof on; `owned_resume_check(crash=...)` admits exactly the flow
`interrupted` with `flow.owner_lost` whose only unsettled attempt is the proved
one (a checked flow returns its saved request: it has no checkpoint). Under the
lease the engine re-checks that state and that the journal ends with the proved
intent, writes the attempt's receipt (stopped, `flow.interrupted`, `crash` with
`owned: true`; a checked flow's crash path also adds its evidence boundary,
reopening evidence from the on-disk history as for CLI crash continuation), then
publishes `flow_resume_operation` with the running state before any step. A
proof refusal after the claim settles the resume operation `refused` (nothing
launched); a dry proof is never accepted by the engine. One writer: the receipt
is written only under the resume claim and the workspace lease, and
`_write_once` makes a second settle impossible.

The session page (#890) offers Resume from `read_model.resume_check`, which now
answers a dashboard flow still recorded `running` (or `interrupted` with the
crashed attempt unsettled) with the same read-only dry proof: available when it
holds, its typed refusal when a fact is unproved, `None` while the dashboard
may still run it. The page JS is unchanged. A dashboard killed during a resume
(version 3) is handled the same way: the next resume supersedes the dead
resume's claim, proves its crashed attempt, and `settle_lost` settles that
resume's record.

Review follow-ups. Same host: `owner_liveness` reads "pid absent here" as dead
and `descendant_scan` returns nothing for another boot, which is only true of
this kernel and pid namespace. A dashboard on another host, or in another pid
namespace sharing the store, would look dead: two writers. So the launch record
and each gateway owner (`launch-intents/host-<epoch>.json`, written on its first
prepare) now record `ownership.host_identity()` (boot id, pid namespace, machine
id, hostname), and `ownership.same_host_refusal` requires the same pid namespace
and either the same boot or the same machine id and hostname (a reboot of this
host), with every identity under the recorded boot. The crash proof (owned and
CLI) refuses `flow.owner_host_unproved` otherwise, and before any reclaim;
records without a host (older Garuda) refuse too. `settle_lost` applies the same
rule to an operation's owner, plus owner death and an empty lineage scan.
Residual: two cloned machines with the same machine id and hostname, in the
initial pid namespace, after one rebooted, are indistinguishable.

The dry proof now also runs recovery's read-only checks (step workers and
recorded containers gone by `docker container ls` filter, no removal; leases
and slots reclaimable by owner death and no quarantine), so admission and the
page refuse what the full proof would; only a change in between records a
`refused` operation. Malformed journals, launch records or metadata map to
`flow.resume_record_mismatch` (409) at admission and as the resume's refusal
after the claim; an unreadable store stays 503 or uncertain. `settle_lost` also
settles a superseded resume lost in `launch-authorized` as `refused`/`owner.lost`
(it never bound, so no step ran under it) and a bound one with the flow's
outcome. Off Linux `resume_check` says `starter.ownership_unavailable`, as the
gateway does; its dry proof is memoized per flow state and journal size for 5 s.

Not detected (documented): a worker that escapes lineage (`env -i`, `sudo`,
`systemd-run`, a container it starts itself with `docker run -d`).

## 2026-12-04: The opencode builtin manifest discovers its version (#651, #654)

`garuda/acp/builtin/opencode.json` now has the anchored `version_pattern`
`^(?:opencode )?v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)` for `opencode --version`
(accepting `2.3.2`, `v2.3.2` and `opencode 2.3.2`), so `runtime list`,
`role.adapter.version` and host ledger rows carry the discovered version rather
than `unknown`. Unrecognised output still yields `unknown`. No
`PROVEN_OPTIONS[(opencode, *)]` entry is added: opencode roles still refuse
`model_id`/`effort` (`role.options_unproven`), now naming the real version. The
discovery probe timeout stays at 10 s.

## 2026-12-04: Flow run/resume lines name the attempt (#661)

`garuda flow run` and `garuda flow resume` print every receipt of the flow, so a
retried or resumed step printed `build: stopped` and `build: done` with nothing
to tell them apart. Each line is now `[garuda] {step} (attempt {n}): {status}`.
A resume also marks the attempts that existed before it started with
`(earlier run)`. Receipts carry no run id, so the CLI decides this from the
receipts it reads before calling resume, and the receipt schema does not change.
If that read fails, no attempt gets the marker, and resume reports the store
error as before. The final JSON line and `flow show` are unchanged.

## 2026-12-04: A flow's starter result points at its artifacts, not a stored summary (#661)

A flow parent session never stores a `final_message`, yet `starter result`
reported `output.scope: stored-summary` with `text: null`. For `kind == "flow"`
the output is now `{text: null, scope: "artifacts", may_be_clipped: false,
pointer: {field: "artifacts", command: "garuda flow show FLOW_ID"}}`; withheld
output stays `scope: "withheld"` with no text and no pointer. Text is not filled
from the last step's `final_message`: that needs an extra child-session read, is
ambiguous under paging and parallel members, needs per-step withheld handling,
and the step content is already in the same row's validated `artifacts[]`. A
stray `final_message` on a flow parent is never surfaced. Single-session output
is unchanged.

## 2026-12-04: A serve job whose run is unsuccessful ends `failed` (#657)

`JobManager` sets `failed`, not `succeeded`, when the runner returns a result
with `success=False`; `job.result` is kept so `result` still returns
`final_message` and `turns`. `error` is this run's `SESSION_END` reason (with its
error text), else result metadata `error_code` / `spend_limit`, else the first
line of the final message, else a fixed string, so it is never empty. Only
events appended during the run are read, because dashboard chat turns share one
event store. `status` gains `success` (`null` until done). The change applies to
dashboard chat-turn jobs too, which use the same `JobManager`; a chat turn emits no
`SESSION_END` of its own, so its reason comes from result metadata or the final
message. A `SESSION_END` reason is flattened to one line of at most 500 characters.

## 2026-12-04: Restricted-serve launch overrides use `serve.launch_override_refused` (#657)

On a `garuda serve` started with `--allow-agent` or `--permission-ceiling`, a
request whose `workspace`, `workspace_kind`, `docker_host`, `docker_image`,
`mcp_config` or `agents_dir` differs from the configured value is now refused
with `serve.launch_override_refused` instead of `agent.inline_over_http`. It is
still `SelectionRefused`, so still JSON-RPC -32602 with `error.data.code`, and
the message text is unchanged. `agent.inline_over_http` now means only that a
request tried to supply a definition (`agent_file`, `agent_spec`, `definition`
or a non-string `agent`), which every server refuses. `agents_dir` counts as a
launch setting: it sits in the same check, an unrestricted server accepts it,
repeating the configured value is accepted, and the docs already list it among
launch settings. Clients matching the old code for launch overrides must switch.

## 2026-12-04: An inert consult grant is reported, not silent (#655)

When an ACP role has consult targets but the consult tool is not offered (the
adapter identity is unproven, or the run is confined and the host consult socket
is skipped), `run_acp_task` calls `garuda.consult.handshake.record_exposure`
once after start. It prints one stderr notice,
`[garuda] consult not offered: consult.transport_unsupported: <reason>`, and
records `consult_exposure: {exposed, code, reason}` in session meta. It also
records `{exposed: true}` when the tool is offered, so a resumed session's
earlier refusal is replaced. A confined run reuses `consult.transport_unsupported`
and adds its own reason; no new code. The rules for which adapters are exposed
are unchanged. The read model's `consults.line` is unchanged, and the exposure is
a sibling field, `consults.exposure`. `sessions show` appends it to the text line.

## 2026-12-04: Dual-model reports refuse external-harness sessions by name (#659)

`garuda eval dual-model report` reads native sessions only. A session whose
last `runtime_segments` entry has `kind == "acp"` (or, for older metadata with
no segments, whose `model` starts with `acp:`) is refused with "ran on external
harness <id>; dual-model reports read native sessions only". The check runs
before the terminal-status check and applies whatever the status is, so an SDK
ACP session ending in `success` is refused too instead of being read as a
native session without model-call attribution. A session whose last segment is
native (including one reclaimed from ACP) is read as before. Detection mirrors
`garuda/core/session_fork.py`.

## 2026-12-04: Human ACP run output is a batch formatter that never prints tool output

Without `--json`, `garuda run --runtime <acp>` used to print each event as
`[kind tN] {payload repr}`: one line per streamed chunk, and diff bodies on
stdout (#654). `main._acp_events_text` now renders a whole turn's events
(`run_acp_task(format_events=...)`), joining message chunks, printing one line
per tool call and a diff as path plus +/- line counts, and dropping internal
updates. Tool output (`content`) and diff text are never printed on this path.
This is a terminal-output guardrail, not a redaction boundary: `--json`, the
persisted events and the agent's own message text still carry content. The
`--json` path (`format_event=_acp_event_json`) is unchanged, and the
`run_acp_task` library default (neither formatter) keeps the legacy line; no
in-repo caller prints it.

## 2026-12-04: A clean handoff settles the session as the target's turn (#654)

After `garuda runtime handoff --confirm`, a delivered turn and a clean target
close set the session to `status: completed`, `verified: false`,
`state: finished(success=True)`, provided its workspace delta was recorded or
is not attributable; an evidence failure settles `failed` instead (see the
#928 entry). This happens whatever the native source's own
result was. A source that had ended `success` also reads `completed` and
unverified, because the target has acted since any earlier verification. The
source's terminal facts (status, outcome, any stop reason or error code, and
its final message) move into `handoff.source_outcome`; the session's
`final_message` becomes the target's reply, as for `garuda run --runtime`. Top-level error fields the source left are
cleared, so they don't read as the session's error. The status and the
`target_state: closed` record are one meta write (`record_handoff`'s
`session_updates`), so the two are never seen apart. A failed delivery or close
writes no status. Recovery classification (`external`) is unchanged.
Known gap: a source that ended `success` followed by a failed delivery still
reads `success`.

## 2026-12-04: An ACP runtime segment records the adapter's version, not the protocol (#654)

A session's ACP runtime segment `version` (meta `runtime_segments[].version`)
is the adapter's own version: what the agent reported in `agentInfo.version`
at `initialize`, else the version host discovery found, else `"unknown"`. It
is always a string. The ACP protocol int stays only in the causal record's
`protocol_version` and `RuntimeInfo.version`. The direct start path, the
runtime CLI attach path and a handoff to an ACP target all use
`AcpRuntime.adapter_version`. An adapter that builds its own metrics recorder
writes the same value to `metrics.json` `adapter_version`; an injected
recorder is never changed. Confined and fixture launches (`argv_override`) have
no discovered version, because the host catalog never saw that binary. Older
segments that stored the protocol int read as `"unknown"`, never `"1"`, so
the int cannot pose as an adapter version; loading them never fails.

## 2026-12-04: `--resume … --as` without `--role` skips `defaults.role`

`--as` names the continuation's runtime explicitly, so, like legacy `--runtime`
or `--model`, it bypasses the implicit `defaults.role` (#654): no role banner, no
`role` in the new session, and the default role's model/effort options are never
handed to the `--as` harness. It does so through a dedicated
`resolve(..., default_role=False)` flag rather than `cli_runtime`, so `--as`
never enters the "--runtime contradicts role" check. An explicit `--role` with
`--as` behaves as before.

## 2026-12-05: `--resume … --as R --role X` refuses a role on another harness

An explicit `--role` whose harness differs from the `--as` runtime is refused with
`config.conflict` before anything launches, naming both harnesses; previously the
run went to the `--as` runtime while the banner, the session's `role` record and
the role's model/effort options still described the role's own harness. This
supersedes "An explicit `--role` with `--as` behaves as before" above. The check
lives in `_apply_role` rather than the "--runtime contradicts role" check, so an
`--as` alias resolves through the registry before comparison. It applies to
`--as native` too: a `--role` on an ACP harness with `--as native`, which #679
let through, is now refused; use a native role or drop `--role`.
The same refusal applies after the role's fallback choice: a role whose
primary is the `--as` runtime but whose chain takes another harness (the primary
skipped as logged out, say) is refused too, since the run would still go to `--as`.

## 2026-12-05: A confirmed handoff records the session's cumulative workspace delta

`garuda runtime handoff --confirm` runs `finish_session_evidence` after the
target closes cleanly, as `run_acp_task` does after `close()` (#654). It diffs
against the session's start baseline, so `delta_changed` becomes the session's
cumulative delta (native plus target); no per-segment baseline is introduced,
and the native segment's handoff evidence is left alone. The step keeps the
session's `final_workspace_state` as the native segment recorded it rather
than the post-target tree: the native self-check and verification ran on that
tree, so the brief must keep judging them stale, and a native resume after
recovery keeps refusing to carry the baseline over the target's changes.
A successful recording clears an earlier `workspace_delta_error`. A failed delivery or
close raises before this step and claims nothing. Ownership and
`target_state` are already durable, so an evidence failure is reported and
stored as `workspace_delta_error`, never raised. Session `status` settling is
not changed here.

## 2026-12-05: Readable ACP output shows a plan summary and lifecycle detail (#934)

The ACP normalizer used to turn a `plan` update into `{"text": "", "acp_update":
"plan"}` and discard its entries, so no output could show a plan. It now adds a
bounded `plan` summary: counts by status (`total`, `completed`, `in_progress`,
`pending`) and the first in-progress step's text as `current`, whitespace-
collapsed and cut at 300 characters. No other entry text, priority or `_meta` is
kept. The key is additive on the `--json` payload of plan events only; every
other event is byte-identical. It is not persisted, because `evidence_payload`
drops non-usage messages. The readable formatter prints it as one `[plan]` line
and appends a lifecycle `detail` (bounded, one line, skipped when it repeats the
preceding error). Both are terminal guardrails, not a redaction boundary, like
message text.

## 2026-12-05: Per-manifest version-probe timeout; opencode uses 20 s (#932)

A trusted global manifest may set `version_timeout_sec` (a number, greater than 0
and at most `MAX_VERSION_TIMEOUT_SEC` = 60; anything else is a `RegistryError`).
It applies to the version probe only; the auth probe and every other manifest
keep the shared 10 s `PROBE_TIMEOUT` (the issue's "5 s" was really 10 s). The
shipped OpenCode manifest sets 20. A probe that times out yields
`version: unknown` plus a `version probe timed out after Ns (...)` warning,
never an error, and does not change availability or health; `_run_probe`
returns a `ProbeTimedOut` marker for it, distinct from `None` (could not run).
The field is part of the probe cache key. `garuda runtime list` and `inspect`
still bypass the cache (#148), so a hung OpenCode probe can cost them up to
20 s; selection paths keep their 60 s cache, timed-out conclusions included.

## 2026-12-05: A job's `success` is derived from its state; cancelled is `null` (#933)

`success` on a job is `null` while it is queued or running, `true` for
`succeeded`, `false` for `failed` (the runner raised or returned an
unsuccessful result), and `null` for `cancelled`. It is implemented once as
`Job.success` and used by serve `status` and the dashboard's `job_payload`, which
had disagreed. Cancelled is `null` because a cancelled run was stopped before it
produced a verdict: `false` would make it indistinguishable from a failure, and
the dashboard already draws cancelled as an end that is neither success nor
failure. Clients tell an unfinished job from a cancelled one by `state` or `done`.
Two values change: serve `status` now reports `null` (was `false`) for a
cancelled job, refining the #657 entry's "`null` until done", and the dashboard
now reports `false` (was `null`) for a job whose runner raised. Serve `result`
is unchanged and still reports `success: false` for a cancelled job.

## 2026-12-05: An ACP flow step reports its role's inert consult grant (#927)

Flow steps still attach no consult host, so a role's `consult` targets can't be
used there. `plan_role` now carries them as `RolePlan.consult_targets` (outside
`record()`; the digest already hashed `spec.consult`), and both flow launchers
(in-process `_acp` and the owned worker) pass them to `run_acp_task` as the
explicit `consult_unattached` keyword. After start, `run_acp_task` records
`consult_exposure: {exposed: false, code: consult.transport_unsupported, reason:
"flow steps do not attach a consult host"}` through
`handshake.record_unattached`, which reuses `record_exposure`. The reason is
always the flow-step reason, even for a confined step, and nothing is printed
there (an owned worker's stderr stays clean). `flow run` and `flow show` read it
back from each receipt's step session (and parallel members'), so the grant is
reported once per attempt with no receipt schema change. Consulting from flow
steps remains a separate feature; no `AcpConsultHost` is built for a step.

## 2026-12-05: An ACP role accepts an agent that drops its inherited output schema (#929)

The ACP admission check (`role_agent.acp_unsupported`) refuses `output.schema`
only when a schema is in effect (`resolved.output_schema is not None`), not
whenever the leaf is present (#929, follow-up to #656 / PR #911). An agent that
drops an inherited schema with `output: {schema: null}` is accepted on an
external harness. `ResolvedAgent.leaves` still records the null override, since
inheritance, provenance, `garuda agent show` and digests rely on it.

close records no evidence and claims nothing. An evidence failure is reported,
never raised; since #928 it settles the session `failed` (see that entry).

## 2026-12-05: A handoff whose workspace evidence fails settles `failed` (#928)

`garuda runtime handoff --confirm` now records the session's workspace delta
after the target closes cleanly and **before** settling the session, as
`run_acp_task` records its delta before its settle. When recording raises, the
session settles `status: failed`, `verified: false`,
`state: finished(success=False)`, `workspace_delta_error: <ExcType>`, with
final message `Handoff failed: authoritative workspace delta could not be
recorded (<ExcType>).` (the wording native `run`/`chat` use). A
non-attributable delta is not an error, so it settles `completed`, matching
`run --runtime`. The status, the error and `target_state: closed` ride in the
same `record_handoff` write, and `handoff.source_outcome` is kept in both
cases. Ownership and the transaction are unchanged; the failure is printed,
never raised, and the command still exits 0 because the handoff itself is
durable.

## 2026-12-06: Bytecode caches in review packets; interrupted flows; usage settle

- A review packet lists every changed path except Python bytecode caches
  (`*.pyc`, `*.pyo` directly inside `__pycache__/`; a `.pyc` anywhere else is
  importable without its source, so it stays listed): `changed.bytecode_caches.count` counts them, `total` and
  `complete` still account for them, and diff excerpts cover the listed files.
  The block is present only when there are some, so other packets and their
  digests are unchanged; the digest binds the count as shown. Any other file,
  even one inside `__pycache__/`, stays listed. The diff already honours the
  repository's `.gitignore` (`git status` without `--ignored`); this covers a
  workspace that does not ignore its caches.
- A flow stopped on a settled `flow.interrupted` (SIGTERM or Ctrl-C after its
  worker tree was proved closed) is a resumable pause of kind `interrupted` in
  the shared read model, drawn **interrupted**, not failed.
- `usage.settle` reconciles a native session's ledger from its persisted log
  when the run ends and when a resume recovers it, so records an observer
  could not write are not lost. It never raises. `garuda chat` does not call it
  yet.

## 2026-12-06: Structured values under credential keys are redacted whole

`redact_pack`, `validate_pack` and the support bundle judge a string stored
under a mapping key (at any depth) as the text `key: value`: a strong
credential key (`password`, `api_key`, `client_secret`) redacts any literal, a
bare weak key (`token`, `secret`) only a secret-shaped one, and a type,
reference or placeholder never (`field_is_secret`). `validate_pack` now scans
nested frontmatter, not only top-level scalars. The token patterns add Stripe
`sk_/rk_` live and test keys, AWS `ASIA` ids, Slack `xapp-` tokens and Azure
`AccountKey=`; near misses (`pk_live_`, `ASIAPACIFIC...`, `AccountKey=<key>`)
stay readable. An agent definition's `workspace.docker.memory` must be a
positive Docker size: `0` (no limit to Docker) and an empty value are
`agent.invalid_value`, since a definition may only narrow the grant. A project
`harnesses.<id>.max_parallel` lower than yours is not `config.conflict`; only
your own value is compared with `settings.yaml` `capacity`.

## 2026-12-06: Legacy project profiles keep the completion gate; sessions.isolation is read

A legacy project profile (no `version:`) is held to the version 1 project rule
for required completion gates: `enable_verifier: false`, or
`enable_acceptance_contract: false` under `mode: eval`/`rigorous`, refuses with
`agent.required_gate` naming the file and the legacy key. As for version 1,
project trust does not lift it; the user's own agents, packaged agents and the
`--no-verifier` flag still can. garuda.yaml `sessions.isolation` is the default
for an omitted `garuda run --isolation` (not for `--resume`); a run that refuses
the flag refuses the configured value with the same code and names the setting.

## 2026-12-06: A definition file passed by path is judged by where it lives

`--agent-file`, `AgentSpec.from_file`, `load_agent_md`, `garuda agent check
PATH` and `garuda agent migrate PATH` used to label the file `inline`, so a
repository file passed by path escaped the project gate rule
(`agent.required_gate`). Now `resolve.path_authority` decides as the project
ceiling does (`authority.profile_authority`, real paths): a file inside the
workspace, outside the user's Garuda home and the package, is `project`
content; any other file keeps `inline`, unchanged. An explicit
`--agent-file` is not treated as the user's choice, because the threat is a
repository telling its user to pass one of its own files. The refusal says how
to run it anyway: move the file to the user agents directory (it prints it),
or remove the key and pass `--no-verifier`. `agent migrate` gains
`--workspace`; a file refused there is reported (exit 2) and never written,
since its version 1 form is refused the same way.

## 2026-12-06: `mode: docker` checks run in read-only containers

A `checks[]` entry with `mode: docker` used to be recorded `skipped` and never
run. It now runs, for `garuda run` sessions and checked flows alike, through
the C.8a confinement argv (`confined_acp.docker_argv`): the workspace mounted
read-only at `/workspace` (`cwd` inside it), `--network none`, `--pull never`,
no capabilities, writable `/tmp` and `/scratch` only, and only the check's own
`env` (no host environment). The image is `checks[].image` (docker only), else
`python:3.12-slim`, the `garuda sessions merge --image` default. The container
runs as the invoking user's uid/gid (65534 when Garuda runs as root), because
uid 65534 cannot enter an ordinary `0700` workspace. Read-only, not
read-write-then-fingerprint: a docker check can never change the evidence it
judges, and the before/after fingerprint rule still applies unchanged (it
catches a host-side change during the check). A write into the workspace fails
the check rather than voiding it. Before launch Garuda asks Docker for the
image; no Docker or daemon is `refused` with `verification.docker_unavailable`,
an absent image `verification.docker_image_missing`. Refused is an unlaunched
status, so a flow needs no terminal process record for it, and
`verification_from` never counts it: verification can only be `unavailable`
or `failed`, never `passed`. A supervised (flow) check removes its container
by name when the `docker run` client did not exit on its own (timeout,
cancellation, invalidation), since the process supervisor owns the client,
not the daemon's container.

## 2026-12-06: Confined ACP runs and merge checks run as you, not uid 65534

Read-only confined ACP runs (`confined_acp.docker_argv`, and so the preflight
probe, owned role containers and consult targets) and the `garuda sessions
merge` / editing-worker checker (`worktrees._run_check`) ran as uid 65534. That
uid cannot read a `0700` or `0750` bind mount: the worker checker mounts its
`0700` temporary directory itself, so every worker check failed; a merge check
failed under a `077` umask; and a confined harness on a private workspace saw
nothing while the probe still passed (it only tested that writes fail). Both
now run as `confined_acp.container_user()`: the invoking uid and gid, 65534
only when Garuda runs as root, never root (`mode: docker` acceptance checks
already did, and now share the function). The probe also lists `/workspace`,
so a container that cannot read it is refused with
`workspace.readonly_unenforced` instead of launching blind.

Running as your uid does not widen what the container can change: the
workspace and every extra mount are bind-mounted read-only (the kernel refuses
writes whatever the uid, and remounting needs `CAP_SYS_ADMIN`, which
`--cap-drop ALL` and `no-new-privileges` remove), the root filesystem is
`--read-only`, only the tmpfs `/scratch` and `/tmp` are writable, and no Docker
socket, home or credential store is mounted. Docker adds no supplementary
groups, and the container has its own network, IPC and PID namespaces, so the
uid reaches host files only through those read-only mounts. What it does
widen is reading: owner- or group-only files inside the workspace (a `0600`
`.env`, say) were hidden from 65534 and are now readable, and a confined ACP
run has network access to reach its model. Confinement is a write boundary,
not a secrecy one; the harness is there to read the workspace, a host run
reads those files too, and the guide says to keep secrets out of a workspace
reviewed this way. Merge and docker checks have no network. In an image that
names the same uid (1000 is `node` in node images) the container user owns
that user's image files, but the root filesystem is read-only, so that grants
nothing. `snapshot_proto.run_confined_check` (a spike with no product caller)
still uses 65534.

## 2026-12-07: `--web-workspace-kind` is a floor a browser request cannot lower

A dashboard chat took `workspace_kind` from the request body and preferred it to
the operator's `--web-workspace-kind`, so `{"workspace_kind": "local"}` ran a
`docker` dashboard's conversation on the host. The operator's kind is now a
floor, the mirror of the `--max-permission` ceiling (W3 in
`garuda/interfaces/web/live.py`): a request may name that kind or a more
confined one (`local`/`tmux` < `sandbox` < `docker`) and is refused with a 400
otherwise, never silently clamped. `remote` sends work to another Docker daemon
chosen by the environment, not by a rank, so a request may name it only when it
is the operator's kind. Starters and flows take no workspace kind from a
request. `/api/config` publishes `workspace_kind` and `workspace_kinds`.

## 2026-12-07: native models refuse a missing credential before any request; named models resolve through aliases

A native model with no usable credential used to be built and called, so a
dashboard chat or `garuda run` without `OPENROUTER_API_KEY` failed only at its
first turn with a provider 401. `ModelFactory.build_spec` now checks first, for
every transport whose admission record says `auth_kind: api_key_env`
(`garuda/model/credentials.py`): ready when the provider key variable is set or
the spec has an `api_base`; otherwise `MissingCredentialError`
(`model.credential_missing`, a `ConfigError`) names the variable and the ways
out. The rule is a static provider-to-variable table, not
`litellm.validate_environment`, which is not side-effect free (for `chatgpt/` it
starts a device-code login). Providers outside the table read `unknown` and are
not refused, since their credentials (cloud profiles, default credentials) are
invisible to such a check. `chatgpt/` and `github_copilot/` are subscription
logins and are refused: the native loop never uses subscription material. When
an `api_base` is set and the provider key is unset, a fixed non-secret
placeholder key is sent to that endpoint, because LiteLLM's OpenAI client
refuses to send without one. A model named by a flag, environment variable,
role `model_id` or dashboard chat now resolves through the trusted global
`models:` aliases (by alias name, or by a string equal to an alias's `model`),
so an alias's `api_base` applies everywhere; aliases that send one model string
to different endpoints refuse rather than guess. Only global settings can set
`api_base`, so a project still cannot redirect content.

## 2026-12-07: "unspecified" is None at every entry point; a named model is honored exactly

Shared setup used to treat a requested model equal to the built-in default
(`DEFAULT_MODEL`) as "unspecified", because the SDK classes, `ServerConfig` and
the dashboard used that string as their default. An explicit choice of the
built-in was then silently replaced by `GARUDA_MODEL` or a binding: with a local
default binding and no OpenRouter key, a dashboard chat that named the built-in
was accepted and answered by the local model. Now every entry point passes None
for "no model chosen" (`SoftwareAgent`, `Conversation`, `ServerConfig.model`,
`LiveRuns.default_model`, and the CLI flags, which already did), and
`plan_agent_run` treats any named model as explicit. The precedence is unchanged
(explicit > env > bindings > built-in). The dashboard records the resolved model
(`safe_model_identity(session.model)`, as `garuda run` and `garuda chat` do), not
the request, so the chat API, chat list and session meta name the model called.

## 2026-12-07: `garuda.sdk.Flows` is the public Python flow API (#996)

Python programs ran flows by shelling out to `garuda flow run/show/resume`.
`Flows` now starts, follows, reads and resumes flows in-process through the
CLI's own owners: `FlowExecutionService` (with `wait_for_quota=True`, as the
CLI) and `flows/lookup.py` (flow resolution, listing and the `flow show --json`
document, moved out of `interfaces/main.py` unchanged). It adds no flow logic
and no side effects: step events are read from the flow journal, results from
the recorded receipts and metadata. Refusals keep the CLI's codes as typed
`FlowRefused` subclasses. One deliberate difference: `Flows.resume` of a
completed flow raises `FlowNotResumable` (`flow.already_completed`), where
`garuda flow resume` reports it completed and runs nothing. The engine's
classes stay internal.

## 2026-12-07: delegate steps run unconfined under a kind-policy guardrail

A flow step kind `delegate` (a lead writes a task list, one worker session runs
per task in parallel, the lead loops or summarizes) is for web research, which
Docker confinement cannot serve without network and which the read-only
`parallel:` path never allowed. Its sessions therefore launch with
`no_edits=False` and no lease capability, each in an empty scratch directory
under the flow directory, with the harness's ask-before-change mode forced
(`default` on Claude) and the role's `approvals.allow` removed. The lead's permission asks are all denied; a worker's are denied except
ACP tool kind `fetch` with an allow-once option and either no URL (a search) or a
public http(s) URL (`garuda.acp.fetch_policy`: no userinfo, no non-global IP
literal in any form, no local or single-label name; names are not resolved),
approved and recorded by `ApprovalBroker.allow_kinds` (`decided_by:
delegate_policy`; a refusal is recorded with its reason). Only `claude` roles with
`permissions: smart` qualify. Codex is refused: its read-only mode runs read-only
commands in its own sandbox without asking. `readonly`/`no-edits` roles
promise confinement this step does not give, and `auto`/`yolo` modes may approve
before Garuda's policy sees an ask. The workspace is compared before and after
the step and each scratch directory must stay empty. This is a guardrail, not a
sandbox: a harness process could still write elsewhere on the host, and the
harness's own user-level permission settings (for example a Claude Code
`settings.json` allow rule) are outside Garuda's view. `parallel:` groups,
no-edits steps and read-only roles keep requiring Docker confinement; checked
and dashboard-owned flows refuse a delegate step
(`flow.delegate_verification_unavailable`).

## 2026-12-11: ATIF totals count every model call; only controller turns are steps (#1007)

`events_to_atif` prices each call at `payload["model"]` (falling back to the
session model) and adds auxiliary `model_response`, `model_call_failed` and
collection `attempt_metrics` usage to `final_metrics`, matching what
`aggregate_model_metrics` counts. Auxiliary and failed calls emit no ATIF step
and do not detach later tool results from the controller's step; a collection
attempt's own `cost_usd` is used when present. Caller-supplied totals still win.

## 2026-12-11: starter readiness decides ACP confinement per step (#1006)

Readiness used to treat an ACP role as confined when any of its flow steps was
`no-edits`, and then skipped the host CLI check for the whole role, so a flow
whose editing step needed a missing harness CLI read as ready. It now mirrors
the engine: each `role` step and `parallel:` member counts with its step's write
policy, and each delegate lead/worker/citer counts as unconfined (delegate
sessions are never confined). A role with an unconfined use needs its host CLI
(`harness.cli_missing` otherwise); one with a confined use needs the image and
Docker (`workspace.readonly_unenforced` otherwise); a role with both needs both.
A role with no step use (a role run, a reviewer) keeps the earlier single check.

## 2026-12-11 — Price keys match the full model id or a path suffix, not a substring

#1008. The pricing snapshot and `GARUDA_TOKEN_PRICES` matched keys as
substrings, so a variant (`gemini-2.5-flash-lite`, `o4-mini-deep-research`,
`gpt-4o-mini-realtime-preview`) was priced at its base model's rates.
`pricing.match_price_key` now accepts a key only when it equals the model id or
the id ends with `/` + key (longest key wins), and both tables use it. No
date/version suffix is accepted: a dated id such as `gpt-4o-mini-2024-07-18`
falls through to litellm's bundled table or gets no figure, which is preferred
to a wrong one. Family-wide override keys (`minimax`) no longer match.

## 2026-12-11: A `null` collection budget in a profile or project overlay inherits the global value (#1009)

`narrow_collection_policy` treats an overlay budget key set to `null` the same
as an absent key: the value from the policy being narrowed stays. Before this,
`null` skipped the ceiling comparison and replaced the global
`max_cost_usd_per_run` or `max_total_tokens_per_run`, so a workspace
`.agent/settings.yaml` could make a run's collection budget unlimited. We chose
inherit over refusing with `ConfigError` because `null` reads as "not set" in
YAML, and inheriting can only keep the user's ceiling, never widen it. A `null`
where the global value is itself unset stays unset. The same rule covers the
always-numeric budget fields, which used to be refused as "must be positive"
and now inherit too.

## 2026-12-11: forced compaction keeps the summary its condenser wrote (#1010)

`ContextManager.force_compact` still always runs the recent-window fallback after
the configured condenser, but when the condenser wrote a new summary, that summary
and the inherited compaction summaries it carried are re-inserted after the task,
ahead of the halved recent window. Before, the window pass discarded the summary the
run had just paid for. A prune-only pass is unchanged, `RecentWindowCondenser`
itself is unchanged, and `last_compaction["action"]` still reports `window`.

## 2026-12-11: A project consult limit compares against the user's value or the default (#1011)

`resolve` took the first `consults:` value from any layer, so a project file
(which needs no trust for `consults`) could raise limits above the built-in
defaults when the user set none. A project value is now kept only when it is
below the user's value, else below `garuda.consult.limits.DEFAULTS`; a higher
value is ignored rather than refused, as the configuration reference already
promised and as `approvals.park_timeout_sec` does. The user file may still
raise any limit up to the schema maximum.

## 2026-12-11: the permission engine refuses malformed screened arguments (#1013)

`PermissionEngine.decide` and `decide_acceptance` run before a tool validates
its own arguments, and a model-sent non-string `command`/`cwd`/`path` or a NUL
byte used to raise out of the screen and end the run. The engine now checks
those arguments first and returns DENY with a reason naming the argument, in
every mode (fail closed; `auto`/`yolo` crashed too, and such a call cannot run).
`null` `command`/`cwd` keep meaning absent; a present `path: null` is refused.
Search-tool arguments keep their `str()` cast and only a NUL is refused.
`path_forms` is total: a path `realpath` cannot resolve keeps its lexical
absolute form, so deny rules still match it. No catch-all was added around
`ToolRunner._authorize`.

## 2026-12-11: a bash launch is any unquoted single `&`, not only a trailing one (#1014)

`side_effects.is_backgrounding` — the one gate for launch instrumentation, the
side-effect sweep and the action memo's `untracked_writer` (which the repeat
guard's `volatile` check and collection's `background_writer` read) — now walks
the command with `shell_syntax.scan_shell` and counts any `&` outside quotes,
escapes and comments that is not part of `&&`, `&>`, `>&`, `<&`, `|&` or a `case`
terminator. Heredoc bodies are blanked first, both for this check and for the
#1015 pattern lexer, so writing a script with `cat <<EOF` neither counts as a
launch nor gives the name sweep a pattern for a process the run never started.
The detacher/daemoniser checks are unchanged. Known limits, both lexical: an
unquoted `&` in `$((a & b))` counts (errs toward instrumenting; the group handle
is exact), and a shell fed a heredoc (`bash <<EOF … & … EOF`) is not seen as a
launch, as before. With several `&` launches in one command the name fallback
covers only the last; the others share the launching shell's process group,
which is the primary handle.

## 2026-12-11: the sweep's fallback pattern is the literal argv prefix

For a launch that leaves its process group (`setsid`, `nohup`, a daemoniser),
`process_pattern` is the sweep's only handle. It used to join the program with
its first non-flag argument, so `python3 -m http.server 8000` became
`python3 http.server`, which no argv contains (#1015). The pattern is now every
literal word of the command left running, flags included, from the program
basename up to the first redirection, pipe or shell-expanded word. Words are
split quote-aware and escaped for POSIX ERE only. `re.escape` was not used,
because it also escapes space and `-`, which ERE (what `pgrep` uses) leaves
undefined. The whole prefix is used, not just the first operand, so that
`http.server 8000` does not also match an unrelated server on another port. A
launch that no probe ever saw is rendered "not found", not "already stopped",
because a pattern that cannot match looks the same as an exited process.
The launch is the last command sent to the background with `&` (commands end
at `;`, `&&`, `||`, `&` and an unquoted newline), so a foreground command after
it (`... & echo started`) is never taken for the server. Reports
(`processes_killed`, `processes_surviving`, the transcript) show the launch's
command words (`process_label`, shell-quoted), never the escaped pattern; the
escaped form is only ever handed to `pgrep`.

## 2026-12-11: Path rules screen values attached to options and keys (#1016)

`command_path_tokens` keeps skipping flag tokens but now also yields attached
values as extra candidates: the text after every `=` in a token (`--file=PATH`,
`if=PATH`, `--mount=type=bind,source=PATH` tails) and, for a single-dash token,
each suffix after a leading run of option letters (`-aPATH`, `-rfPATH`). The
suffixes start after the first option letter so `-name` does not yield `name`.
Extra candidates only make deny and ask rules stricter, and the screen stays a
guardrail, not a shell parser: comma- or colon-separated value lists and expanded
wildcards or variables are still not screened.
Attached tails longer than PATH_MAX (4096) or with a component longer than
NAME_MAX (255) are dropped: no OS opens such a path, and keeping them made a
long `=`- or letter-heavy token cost quadratic time and memory.

## 2026-12-11: the end of background work re-arms the repeat guard (#1017)

`RepeatFailureGuard` keeps counting identical failures while live background
work or the detached-launch window suspends blocking, but it treats the end of
that suspension as a workspace change: the first `check` or `observe` that sees
it re-arms every recorded failure, resets the blocked count and cancels a
pending stop, exactly as a successful mutating call does. Counts are kept
rather than skipped, so a call that fails identically again after the re-arm is
blocked on the next attempt; the bound is one extra attempt per suspension
episode. While suspended, a call that is not itself time-dependent gets its own
steer note: it is not refused for now, the model should wait once with
`task_output`, and after the work ends one attempt is left before refusal. It
does not reuse the poll note, which says the call is never refused.

## 2026-12-11: code-cell nested calls get memo hits verbatim (#1018)

A `tool()` call from inside a `code_cell` still goes through the action memo, but
`ActionMemo.lookup_result(..., annotate=False)` returns the cached body as-is: no
`[unchanged]` pointer, no `[cached]` note, no context probe. A program cannot look
"above" and has no way to tell harness prose from tool output (`is_error` is false).
Counts, hits and invalidation are unchanged, and a nested hit never becomes the
entry's live copy, since it never enters the transcript. The model-facing memo
behaviour is unchanged.

## 2026-12-11: `buffer_list` is never answered from the action memo (#1019)

Oversized results of read-only tools, the completion gate's feedback and
archived context are spilled to new buffers without passing through the memo,
so a memoized `buffer_list` hid buffers created after it first ran. It is now
outside `CACHEABLE_TOOLS` and always executes (a cheap local call). It stays in
`NON_MUTATING_TOOLS`, so running it does not invalidate cached reads. The
id-keyed buffer reads (`buffer_grep`, `buffer_slice`, `buffer_query`) keep their
cache, since a buffer's stored content never changes. Invalidating the memo on
every `buffer.store` was rejected: it needs wiring at each store site.

## 2026-12-11: zombie-only process groups count as finished background tasks (#1020)

In a container whose PID 1 does not reap, the orphaned capture owner of a
`bash_background` task stays a zombie, `killpg(pid, 0)` keeps succeeding, and
the task read as running forever. The probe now scans `/proc` when `killpg`
succeeds and treats the group as gone only when it is visible and every member
is `Z`/`X` on two consecutive scans; the completion receipt then yields
`EXITED`. The receipt alone is never trusted (a group mate with redirected
output may still run), and any ambiguity (no procfs, unreadable entry, no
visible member) keeps `RUNNING`. Owned `docker` and `remote` containers also
start with `--init` so orphans are reaped.

## 2026-12-11: local exec returns on shell exit, not pipe EOF (#1021)

`LocalEnvironment.execute` waited on `Process.wait()`, which also waits for the
pipes to reach EOF, so `cmd &` without a redirect blocked to the timeout and then
killed the background process it had just started. It now polls the shell's
`returncode` beside `wait()`, drains both pipes under one shared 5 s bound (the
existing `_PIPE_DRAIN_TIMEOUT`, not a shorter one for this path) into sinks that
keep partial output, and does not kill the group after a clean shell exit; the
launch record and pre-completion sweep own surviving processes. The parent keeps
the read ends open after returning, as it already did after a drain timeout.

## 2026-12-11: persistent-shell commands cannot read the control stream (#1022)

The persistent shell's stdin is Garuda's control channel, so a command that
read stdin (`tee`, `cat`, `read`) swallowed the end marker and every later
command. Each command is now `eval`'d as one shell-quoted word with stdin at
`/dev/null` (state still persists; a malformed command is a contained syntax
error), and completion is accepted only as a whole `<marker> <int>` line, so
echoed framing text is output, not completion. This is framing integrity, not a
sandbox boundary.

## 2026-12-11: consult request ids are validated, not hashed (#1024)

A consult `request_id` names its receipt file (`receipts/<request_id>.json`), so a
model-supplied `../state` could overwrite files outside the receipts directory.
`ConsultService.consult` now refuses any id that is not 1-128 letters, digits,
`.`, `_` or `-` starting with a letter or digit (`consult.invalid`), after
authorization and before admission, so nothing is reserved or written; this one
check covers the tool and the ACP broker. `_write_receipt` repeats the check as
defence in depth. The file name stays `<request_id>.json` rather than a digest:
validation already confines it, and existing receipts and tests use the id as the
name.

## 2026-12-11: a malformed hook guard refuses the run (#1025)

A wrong-shaped `hooks:` section used to raise mid-load, and
`build_hook_registry` logged it and carried on, so guards after the bad entry
were dropped and the tool calls they blocked ran. The file is now parsed and
checked before anything is registered. A malformed `hooks` mapping,
`before_tool` list or guard entry (non-mapping, missing or non-string
`command`, non-string `match`) raises `HookConfigError` (a `ConfigError`)
naming the file and entry, and `run`, `chat` and `recipe run` refuse to start.
Malformed `after_tool` and session entries cannot block, so they are skipped
with a warning and the rest of the file still loads. Unparseable or unreadable
settings files keep the earlier warn-and-skip behaviour (pinned by the
reminders tests); a settings document that is not a mapping declares no hooks
and is ignored with a warning.

## 2026-12-11: an unreadable skill file is skipped and reported, not raised (#1026)

Skills are third-party Markdown, so one `SKILL.md` whose front matter is invalid
YAML, is not a mapping, or has a non-string `name` used to raise out of skill
discovery and break `garuda agent check`, `garuda agent prompt` and every run in
the workspace. `skill_from_text` (`garuda/skills/loader.py`) now refuses such a
file with `SkillFormatError`. `sources.select` logs a warning naming the file,
skips it and lists it in `Selection.invalid`, and `garuda agent check` reports
it as the warning `skill.invalid_frontmatter`. An absent or empty `name` still
falls back to the directory name. Any other non-string `name` is refused rather
than coerced, so `123` does not quietly become a skill called `"123"`. A
non-string `description` is coerced to text. `load_skill` raises
`SkillFormatError` naming the path (its `-> Skill` contract stays), and
`discover_skills` skips such a file with the same warning.

## 2026-12-11: legacy profile fields are type-checked like version 1 (#1027)

A legacy profile (no `version:`) used to be translated to version 1 paths
without the field table check, so a wrong-typed value crashed prompt assembly
with a traceback, sometimes after `agent check` had reported `agent.ok`.
`translate_legacy` now runs each value through `spec._check_value` with the
field it maps to and reports the legacy key (`agent.invalid_value: <file>:
max_context_tokens: ...`). Leniencies kept on purpose: a null for a
non-nullable field drops the leaf (the default applies; nullable fields keep
their null, as migration expects); a single string for `tools`, `skills`,
`skills_dirs` and `mcp_servers` is a one-item list; an empty `system_prompt`
is unset. Permission rules stay with `_validate_security_fields`, which knows
the legacy rule spelling.

## 2026-12-11: approval allow-lists refuse parentheses (#1028)

The allow-list's refused characters were bash metacharacters, but the command
text reaches whatever shell the harness uses. zsh runs a command from one word
with `=(cmd)` and the glob qualifier `*(e:'cmd':)`, and fish with `(cmd)`, so
`python -m pytest =(touch x)` matched `python -m pytest*`. `(` and `)` now join
`FORBIDDEN`, without quote parsing: quoted parentheses (`-k "a and (b or c)"`,
node ids like `t[a(b)]`) are denied too, and a pattern holding one is a config
error. A leading `=` (zsh path lookup), braces and brackets were left allowed:
they expand to words or file names without running a command, and refusing `[`
would deny ordinary pytest node ids. Removing `zsh` from `SHELLS` would not help,
since a plain string command reaches the same shell.

## 2026-12-11: an ACP exit is read from the exit status, not pipe closure (#1029)

A harness that exits while a process it started still holds its stderr used to
leave calls and turns waiting forever: the exit error waited for stderr EOF
without a bound, and the stdout-EOF path used asyncio's `process.wait()`, which
also waits for the pipes. The client now decides "exited" from the child's exit
status, and waits for stderr after an exit for at most `PIPE_DRAIN_TIMEOUT`
(or the call's own shorter deadline). The reported stderr tail may then be
incomplete; `close()` still reaps the leftover child through the process group.

## 2026-12-11: ACP incomplete frames have their own signal (#1030)

`decode_frame` used a bare `ValueError` to mean "no complete line yet", and
`json.loads` also raises a plain `ValueError` (an integer past Python's
4300-digit limit), so one such line wedged the client and server readers. The
incomplete case now raises `AcpIncompleteFrame` (a `ValueError` subclass, so
older `except ValueError` callers keep working), and readers catch only that.
Any failure to decode a complete line, including `ValueError` and
`RecursionError`, is an `AcpProtocolError`: the client fails pending calls and
`garuda.acp.server` exits 2 at once (fail closed).

## 2026-12-11: ACP cancel() and close() are bounded when the harness stops reading stdin (#1031)

`AcpRuntime.cancel()` used to await `session/cancel` with no bound. With a
large prompt still queued in the harness's stdin, the drain never finished, so
`cancel()` and `close()` (which cancels a running turn first) hung with the
child alive. `cancel()` now sends the notice through the 2 s bounded
`_notify_cancel()`, as the deadline, silence and task-cancellation paths do.
When the notice is not delivered during a running turn, `cancel()` reaps the
process group itself: the in-flight prompt is stuck writing to stdin, so
failing its pending call cannot end it, but closing the pipe does. Answering
open permission requests on cancel is bounded the same way. A `session/prompt`
whose write breaks after the caller cancelled it raises the cancellation, so
the turn ends `cancelled`/CLOSED rather than FAILED.

## 2026-12-11: artifact text that is not valid Unicode is a malformed block (#1032)

A block with a lone surrogate made `artifacts.store` raise `UnicodeEncodeError`
after the attempt's intent was journalled, so the flow ended `interrupted` and
resume quarantined it. `store` now refuses such text with `ArtifactError`
(`flow.artifact_malformed`, already retryable and resumable), so every caller
(plain, reviewed and parallel member steps) settles it as a stop with a
receipt, and `long_step.output_problem` reports it so an ACP step's repair turn
asks for the block again. The check is not in `extract`: the delegate step
relies on `extract` succeeding and keeps its own stop codes for such text.

## 2026-12-11: rollback saves an ignored file the checkpoint replaces (#1033)

`flow rollback` left ignored files out of its "before" checkpoint, so a file
the target checkpoint holds but a later `.gitignore` ignores was overwritten
and then deleted by the undo, its content in no checkpoint. Before the switch,
rollback now lists the ignored files the target would replace (paths it adds,
files under a directory it makes a file, a file where it needs a directory)
and force-adds just those to the "before" checkpoint and the scratch index, so
the undo restores them. Saving was chosen over refusing
(`flow.rollback_would_overwrite_ignored`): nothing is lost and rollback stays
usable for `dist/` or `.env` that became ignored. Other ignored files stay out
of every checkpoint and untouched. This amends "ignored files stay" in the
2026-11-27 checkpoints entry.

## 2026-12-11: SDK flow async `on_event` is delivered in order and drained before the result (#1034)

`FlowRun` chains each async `on_event` call after the previous one, so events
arrive one at a time in event order, and a flow that ends awaits every pending
delivery (`finished` included) before `wait()` / `Flows.run()` return. There is
no timeout: delivery is the promise, a blocking sync callback already holds the
flow the same way, and cancelling `wait()` still breaks out. The drain runs only
on the normal end of a flow; a refusal or a cancelled flow is not held by its
consumer. A callback that raises is detached; deliveries queued behind it are
dropped.

## 2026-12-11: cancelling `Flows.start()` cancels the flow it was starting (#1035)

`Flows.start()`, `run()` and `resume()` cancelled before they return (an
`asyncio.wait_for` timeout, a cancelled handler) cancel the flow task and wait
for it to settle before re-raising. The caller has no `FlowRun` to cancel it with
later, so it must not run on. This applies even if admission finished in the same
loop tick: the flow is then recorded `interrupted`. A `FlowRun` dropped after
`start()` returned keeps running. The engine now also records a flow session
cancelled right after `_begin` created it as `interrupted`, not left `running`.
That window applied equally to `garuda flow run` under SIGTERM.

## 2026-12-11: runtime recover, reclaim and handoff refuse an unreadable session record up front

`garuda runtime recover|reclaim|handoff` load the session's `meta.json` and
validate it as a unified record before doing anything (#1037). A missing,
torn or non-record file refuses with one `Error: session.unreadable: ...` line on
stderr and exit 2, instead of a traceback. The check runs before the command
rather than as a broad `except` around it, so an OS or lease error raised
mid-recovery is not mislabelled as an unreadable record. Genuine
`recovery refused` / `reclaim refused` refusals keep exit 1 but now print on
stderr, so `runtime recover --json` stdout is only ever the JSON report.

## 2026-12-11: handoff target refusals are typed errors, in the preview and `--confirm` (#1038)

`cmd_handoff_confirm` returned its two target refusals as ordinary output, so the
CLI exited 0 and JSON-RPC answered `acknowledged: true` for a handoff that never
happened; the preview never checked the target at all. Both now go through
`_require_external_target`: `native` raises `HandoffRefused`
(`runtime.handoff_native_target`), an unknown or disabled id raises the
registry's `RegistryError`, and a resolved non-ACP runtime raises
`runtime.handoff_not_external`. The CLI exits 2 with the reason on stderr; the
server returns an error with `data.code`. The preview resolves the target
through the configured catalog (the `--workspace` given, else the session's
absolute workspace, else `.`) but does not discover the executable; a missing
binary is still refused by `--confirm` before anything moves.

## 2026-12-11: `config migrate` reads settings.yaml strictly; the lenient loader warns once

`garuda config migrate` now reads `settings.yaml` with the strict
`load_trusted_runtime_settings` loader, so an unparseable or non-mapping file
(or `runtimes` that is not a list) is a `config.invalid` refusal with exit 2
and nothing written, instead of migrating from an empty mapping. `garuda init`
refuses the same file like `garuda run` (`runtime selection refused`, exit 2).
The lenient `agent_home._load_global_settings` still returns defaults for
read-only consumers, but logs one line per process per file (no traceback),
pointing at `garuda doctor`; it no longer repeats a traceback per consumer.

## 2026-12-11: flow notifications are global-only, claimed before sending, identifiers only (#1048)

`notify` (a command and/or a webhook) is read only from the global
`settings.yaml`, refused in `garuda.yaml` (`LEGACY_KEYS`) and ignored in a
project settings file, so a repository cannot point notifications elsewhere.
The read is plain, outside `config_sources` capture, so a checked flow's
recorded configuration is the same with notify on or off. Each event is
claimed by exclusively creating `<flow>/flow/notify/<event>--<digest>.json`
before delivery, keyed by flow, event, step, attempt, stop code (approval id for
a parked approval) and the number of launched attempts, so a resume or restart
that republishes the same state sends nothing: at most once, a failed delivery
is recorded and not retried. Delivery runs on a non-daemon thread bounded by
`timeout_sec` per sink and never changes the flow. Payloads carry identifiers
only (the usage ledger's rule); the webhook URL is a secret and is never
written to records, payloads or logs. Interrupted flows are sent as
`flow.stopped` with `flow.interrupted`; "waiting for a person" stops are the
`WAITING_STOPS` set (today `flow.quota_wait`).

## 2026-12-11: review independence can use the model the harness reported (#1049)

`review.verify_reported_model` (off by default) lets a reviewer whose harness
reported a model that an attempt of the reviewed step also reported, on the same
runtime, make the review `not_independent`. "Reported" is the per-segment model
of the session's `usage_summary` plus `read_model.reported_model`. Unknown never
matches or blocks. One normalisation rule, `review.same_model` (token-run
containment), errs toward "same" so a match fails closed and an alias is never a
`model_mismatch`. The facts live on the review independence record
(`review.independence.reported`), not the write-once step receipts, and are
recorded with the flag off; the flag stays out of the packet and its digest.

## 2026-12-11: flows.keep_awake is a global, best-effort sleep inhibitor (#1050)

`flows.keep_awake` (off by default) lives in the global `settings.yaml`, not
`garuda.yaml` (where `flows` is the map of flow definitions): it is a machine
preference, and a repository cannot turn it on. It is held at three points
only: `FlowRunner.run` (every flow run and resume, whatever started it),
`FlowRunner.rerun_checks` (a resume that re-runs an interrupted check phase),
and the in-process checked usage-limit wait (its timer needs the machine awake).
Every public `FlowRunner` coroutine must hold it; a test enforces that. One
refcounted inhibitor per process (`caffeinate -i -w PID`, or `systemd-inhibit`
around a pid-watching shell loop), released on every exit path. A missing tool
or an invalid setting is never a flow failure. It is a convenience, not a
guarantee: lid close and polkit refusals are not handled. Step time limits use
the monotonic clock, which does not count sleep, so no limit was changed.

## 2026-12-11: infrastructure waits are a per-flow key, waited out in-process, capped from receipts (#1051)

`flows.<name>.infra_wait: true` (off by default, emitted only when written so
other flows keep their digest), not a literal `flows.infra_wait`, which would
name a flow in the named-flows map. With it, a failed session whose recorded
cause is `AcpExitError`, or `AcpRemoteError` whose detail matches the long
step's `_TRANSIENT` text, stops with the resumable `flow.infra_wait` (listed in
`RESUMABLE_CHECKED_STOPS`, not in `RETRYABLE_STOPS`); anything unclear keeps
today's stop, and quarantine is unchanged. A group or delegate round converts
only when every failed member failed so (one shared wait). The wait plan is in
the receipt's `stop.wait` and the cap is derived from the step's trailing
`flow.infra_wait` receipts, so it survives a restarted process; a capped
receipt ends the run, so a person's `flow resume` gets a fresh budget. The
CLI/SDK process waits in-process (`FlowExecutionService._quota_waits`), for
checked flows only on a settled stop with the closure proof, as for usage
limits; quota recovery's tick does not continue it. Attempts that waited do not
count against `retries`. Unchecked review steps publish `flow_continuation`
with the key on, so the reviewer reruns in the same round on resume.

## 2026-12-11: guarantee tests carry a planted-bug run (#1052)

`tests/planted_bugs.py` (`Fault`, `assert_catches`) runs a guarantee scenario
healthy, then with a named fault planted through a `pytest.MonkeyPatch` that is
undone afterwards. The planted run counts as caught only when it fails with an
`AssertionError` matching the fault's expected text; still passing is a test
failure, and any other exception propagates. Each run gets a fresh root. No
fault switch ships in `garuda/` or `garuda/acp/fake_agent.py`. The rule is a
documented review rule (docs/development/development.md), not a CI check.

## 2026-12-11: sign-off steps are records beside the flow, off by default (#1053)

A `signoff` flow step waits for a person to approve an artifact. The setting is
`approvals.signoff_steps`, not the issue's example `flows.signoff_steps`:
`flows` maps user-chosen flow names, so `signoff_steps` would be a flow name.
It is off by default. A project file may turn it off, never on
(`config.project_widening`), because a sign-off changes when a flow stops and
which text reaches a producing step. A flow with a sign-off step is refused at
load while the setting is off.

The request, the answer and the "note returned" mark are write-once files
named by step and artifact sha256 under `<flow>/flow/signoffs/`. They are not
receipts or journal entries, so checked-flow evidence coverage and resume
checkpoints are unchanged. The checked flow's definition digest still covers
the step's settings. The gate reads only the answer for the producer's current
digest, which makes an answer for any other version stale. A rejection note is
redacted, bounded and fenced as untrusted text. A time limit only ever stops
the flow. `by` is an unauthenticated label, and a sign-off never counts as a
review. Deferred: the dashboard inbox and dashboard-started flows,
workspace-bound artifacts (patch, review, findings), a producer other than the
step just before it, a live expiry clock, quota recovery and an authenticated
`by`.

## 2026-12-11 — Flow steps branch on Garuda's own results, behind a global flag (#1054)

A step's `on_result` maps a result to a step id; results are only `done` and
the stop codes `retries` would retry (`flow.step_failed`, `flow.output_missing`,
`flow.artifact_malformed`, `flow.artifact_too_large`) of an attempt that
launched and settled, never anything the agent claims and never a refusal.
`max_hops` is per routing step (routes taken from it in one flow, 1 to 10);
load-time validation requires every cycle to pass through a step with it and
the end to be reachable along `done` results. Targets of non-`done` routes are
branch steps the main line skips. Every visit is a new attempt through the
ordinary `_run_step` (two journal entries each); the cursor, hop counts and
path are the flow-session meta `flow_branch`, published after each decision
and before the next intent, so resume keeps the counts and decides an attempt
that settled before its decision was recorded instead of re-running it. The
flag is `flows.branching` in the user-level `settings.yaml` only (a project
cannot turn it on); off, `FlowRunner` refuses a flow using `on_result` with
`flow.branching_disabled` before any session or lease, while `garuda.yaml`
still parses it. First version refuses branching in checked, owned/dashboard,
run-parent and quota-recovered runs (`flow.branching_unsupported`), with
parallel or delegate steps, with `retries` on the routing step, and on reviewed
steps; routing on a review verdict and a Garuda-run command check step are
deferred. A route back into a reviewed step runs its whole review loop, so the
approval is bound to the new candidate.

## 2026-12-11: optional process-tree cleanup at ACP close is a guardrail (#1055)

`runtime.tree_cleanup` in the global `settings.yaml` (off by default) makes
`AcpProcess.close` walk the harness root's descendants by parent pid, SIGSTOP
the whole tree (re-reading up to three passes), SIGKILL only the processes
outside the owned process group, and confirm within two seconds. The owned
group is frozen too, then resumed with SIGTERM already pending so its existing
SIGTERM/grace/SIGKILL/verify path is unchanged. Identity is pid plus start time
(`recovery._process_identity`): a changed identity is never signalled, an
unreadable one is never signalled nor counted as gone. Survivors do not fail
the step; they go on the receipt (via the step session's meta) and into an
owner-only record beside the global settings that `garuda doctor` re-checks.
It is not platform-gated, and checked-flow closure and crash continuation do
not read it. If the recorded harness pid now names another process, its group id may be
foreign, so nothing is signalled (fail closed). Survivor records keep a
session's earlier survivors that may still run.

## 2026-12-11: managed harness versions are opt-in, flow-admitted and fail closed (#1056)

`harnesses.managed_versions` lives in the global `settings.yaml` only (the
runtime trust anchor; `garuda.yaml`'s `harnesses:` is keyed by harness id), off
by default; off, launch resolution is exactly `_resolve_executable`. The pin is
the store's `<id>/current` file, written only by the explicit user command
`garuda runtime install` (Garuda's first `npm install`; discovery still never
installs, and no login is touched). A new flow snapshots every pin into its
`harness_admission` and a hold file; its launches resolve admitted copy, then
(only for a harness with no admitted pin) `PATH`. A gone admitted copy refuses;
nothing else is substituted. Holds end only when the flow completes or its
session is gone; stopped and paused flows keep theirs. The Codex quota version
check is unchanged: recording the pinned `codex-cli` path is what keeps it
passing.

## 2026-12-11: recursive `rm` approval is decided from tokenized argv (#1084)

In `smart` mode a recursive `rm` asks wherever its flag sits (`rm ./build -r`,
`rm dir1 -rf`, `rm -v dir1 --recursive`), because GNU `rm` permutes options.
`check_command` now asks when the shared `_rm_invocations` token walk (also used
by the root/home deny) finds a recursive option before `--`. The check runs at
ask-pattern precedence, after allow prefixes, so a user's `allow_prefixes` entry
still wins as documented. The old text pattern stays on as an additive,
fail-closed fallback for text the walk cannot see (`bash -c 'rm -r x'`), which
also keeps `rm -- -r` at ask. A flag after an operand inside a nested shell
string (`bash -c 'rm ./b -r'`) is still not detected.

## 2026-12-11: download-to-interpreter ask rule resolves the pipe target by token (#1085)

`smart` asked for `curl x | sh` only when the bare interpreter name followed the
pipe, so `| /bin/sh`, `| env sh` and `bash <(curl x)` ran unasked. The rule now
tokenizes pipelines: once a stage runs curl/wget, any later stage of the same
pipeline whose command (basename, past `NAME=value` and the wrappers `sudo`,
`env`, `command`, `exec`, `nohup` with their options) is sh, bash, zsh, dash,
ksh, fish or python[2|3][.N] asks. An interpreter whose arguments run curl/wget
through `<(…)`, `$(…)` or backticks asks too, matched on raw text, so
`python3 s.py "$(curl x)"` asks although the download is data (fail-closed).
The old regexes stay as a fallback. `eval`, `source`/`.`, `xargs`, `time`,
`nice` and `busybox sh` are not covered. A guardrail heuristic, not a sandbox.

## 2026-12-11: format-disk deny matches the command word (#1086)

The built-in deny for formatting a disk was the literal `mkfs\.`, so only the
`mkfs.<type>` spelling was refused and `mkfs -t ext4 /dev/sda`, `/sbin/mkfs` and
`mke2fs` were allowed in `smart`. The pattern now matches `mkfs` and `mke2fs` as a
word (not preceded or followed by a word character or `-`; any other neighbour,
such as `=`, `{`, an operator, a quote or `/`, is a word edge) and keeps the old
`mkfs.` match anywhere, so it is a strict superset of the previous deny. It sits
in place at the same deny index. `mkswap` and `wipefs` are a new ask pattern, not a deny: a swap file
and a listing-only `wipefs` are legitimate. It stays a text match on purpose so
`bash -c 'mkfs …'` and `xargs mkfs` are caught; the accepted cost is that a
mention such as `man mkfs` or `echo mkfs` is refused too.

## 2026-12-11: indentation-flexible edits keep per-line endings (#1087)

The indentation-flexible layer of `resolve_edit` used to re-serialize the whole
file with one "dominant" ending, so a small edit to a mixed-EOL file rewrote
every line. It now splits the file keeping each line's terminator and splices
only the matched window. Replacement lines take the first matched line's
terminator (or the nearest preceding one); the last replacement line keeps the
last matched line's terminator, including its absence at end of file. The
ending typed in `new_string` is not honoured, matching the EOL-normalized layer.

## 2026-12-11: edit's line-number-prefix recovery is anchored to the named lines (#1088)

`resolve_edit` used to strip any leading `<digits><TAB>` from `old_string` and
match the rest anywhere, so a TSV row that did not exist edited a different row
that held the remaining text. The layer now accepts a paste only when every line
carries a `read_file`-style prefix (space padding, digits, TAB), the numbers are
consecutive, and the stripped text starts at the beginning of the file line the
first number names. It replaces that one occurrence (also under `replace_all`)
and strips `new_string` only on that match; anything else falls through to the
later layers or the not-found error. In `multi_edit`, a pasted later edit whose
numbers were shifted by an earlier edit fails closed and atomically.

## 2026-12-11: one exec-wait helper for every container backend (#1089)

`DockerEnvironment`, `RemoteEnvironment` and (by inheritance)
`AttachedContainerEnvironment` finish a `bash` exec through
`garuda/workspace/exec_wait.py:wait_for_exec`, so a timeout reads the same on
every backend: exit 124, `truncated=True`, a `Command timed out after Ns` note,
and the output printed before the kill. A 124/137 exit is relabelled a timeout
only when Garuda's in-container coreutils `timeout` wrapped the command and it
ran for its whole budget; under the busybox pidfile path only the client
timeout (after the process-group kill) counts. Remote/attached execs now also
kill the local client on cancellation, as Docker already did; cancellation does
not run the in-container group kill.

## 2026-12-11: JSON-RPC `events` cursor is strictly validated (#1090)

`params.cursor` must be an `int` >= 0; absent or `null` means 0. Strings
(including numeric ones), floats (including `3.0`), bools and negatives are
refused with `-32602` / `params.invalid` instead of being coerced or clamped.
Clamping hid a mismatch between the start index used and the returned cursor,
so a client re-polling with it received events twice. `EventStore.get_since`
still clamps negatives for its internal callers.

## 2026-12-11: JSON-RPC vets launch-field types; `sessions` skips damaged records (#1091)

`_vet` now refuses a wrong-typed `agents_dir`, `mcp_config`, `docker_host`
(each a non-empty string or null) or `docker_image` (a non-empty string) with
`-32602 params.invalid`, before a job is queued. An empty string is refused too,
not read as "unset"; null is how a request leaves an optional field unset. The
check runs after the restricted-server override check, so a restricted server
still answers `serve.launch_override_refused` first. The `sessions` method keeps
its raw meta rows and adds `unreadable_sessions: {count, ids}`, the shape
`garuda sessions --json` prints; a damaged record is skipped, never fatal.

## 2026-12-11: a session record with no `session_id` is left out of listings (#1092)

`garuda sessions` showed a `meta.json` of `{}` as a row with a blank ID. Display
callers of `SessionStore.list_sessions` (those passing `unreadable=`: the CLI,
JSON-RPC `sessions`, the web lists) now skip a record whose `session_id` is not a
non-empty string and count it as unreadable. Strict callers (`latest`, recovery)
are unchanged, so existing records without an id keep their old treatment there.
`config show --flow NAME --json` prints `{"name", "source", "roles", "flow"}`.

## 2026-12-11: an unusable incremental summary falls back to a compact transcript (#1093)

`summarize_incremental` raises `SummaryUnusable` when the model reply is cut off
(`finish_reason: length`) or empty, instead of returning the prior state, which
was `""` on a first compaction and erased the dropped history. The microcompact
condenser then uses `compact_summary` of the segment, after the earlier notes
when there are any. The running notes are not advanced on that path: a partial
or empty reply is never stored as state.

## 2026-12-11: a judged credential is redacted whole, and `-u user:pass` is a credential (#1094)

`redact_text` still judges a `credential` match on the prefix its pattern cuts
(so every #870 negative and the rejected-match rescan are unchanged), then
`_credential_end` redacts the rest of an unquoted value: `=` tails (base64
padding, generated passwords) and `,`/`;` segments that do not start a new
`key=` pair. A value holding `&` is a query string, so its next `=` is a new
pair. Only `password`/`passwd`/`passphrase` keys with `:` redact to the end of
the line (a passphrase); other strong words stay single-token so evidence such as
`OPENAI_API_KEY: x pytest ...` keeps its command (#483). A `-u`/`--user
user:pass` flag redacts the part after the first `:` as `basic-auth`; a numeric
`uid:gid`, a `$` reference and an already-redacted value are left alone. Known
gaps: a secret containing brackets or quotes, an attached `-uuser:pass`, and a
weak-word value whose cut prefix is not secret-shaped.

## 2026-12-11: orchestration scalars are type-checked, not coerced (#1095)

`collection.enabled` used `bool()`, so a quoted `"false"` turned collection on;
it now must be a YAML boolean, and an explicit `null` is refused too (an absent
key keeps the default or the global value). `collection.profile`, `handoff` and
`fallback.*` must be strings. A profile/project budget value is type-checked
before the global-ceiling comparison, so a quoted number is a `ConfigError`, not
a `TypeError`. `ModelSpec.validate` refuses bools; token counts and
`max_attempts` are ints, `timeout_sec` a finite positive number (an
integer-valued float token count such as `1000.0` is now refused), `api_base` a
non-empty string, and `reasoning_effort` any string — not restricted to the
four documented efforts, so a provider-specific value in an existing global
file keeps loading.

## 2026-12-11: identifier validators anchor with `\Z`, not `$` (#1096)

In Python `$` also matches before a final `\n`, so `^[A-Za-z0-9._-]+$` with
`.match` accepted `abc\n` and `..\n` as session ids and wrote a second session
directory beside the real one. Regexes that validate an id or file name (session
refs, static asset names, dashboard route patterns, approval ids and digests,
ledger tokens, agent and project names, tag session UUIDs, transport test
nodeids) now end in `\Z`, so the anchor holds at every call site, including
imports of the pattern. Line parsers that read multi-line text keep `$`.

## 2026-12-11: detachers and daemonisers count only in command position (#1097)

`is_backgrounding` used to search the raw command for `nohup|setsid|disown` and
daemon names, so `cat nohup.out` or `git commit -m "... nohup ..."` was
recorded as a launch, swept, and made read caching volatile for the session.
It now splits the command into shell segments (unquoted operators, comments,
heredoc bodies and backticks respected) and checks only the command word after
`VAR=` assignments, compound keywords, leading redirections and non-detaching
wrappers (`sudo`, `env`, `nice`, `timeout`, ...; value-taking options such as
`sudo -u www`/`sudo --user www` are skipped). A backslash-newline joins lines,
and the `&`/`|` of `>&`, `<&`, `>|` does not start a command. `systemctl [opts]
start` and `service x start` still count. To avoid failing open, the `-c` string
of `sh`/`bash`/`zsh`/`su`/... and the arguments of `eval` are checked
recursively. The `&` detection is unchanged.
Accepted misses (all matched by the old word search): a substitution inside
double quotes (`echo "$(nohup x)"`); launchers run by a command outside the
wrapper and shell lists, such as `xargs nohup x` and `find -exec nohup x`; and
launches in another host or container (`ssh host 'setsid x'`,
`docker exec c nginx`), which the local sweep could not find or signal anyway.

## 2026-12-11: buffer ids are unique per stored output, not per call id (#1098)

Tool-call ids are passed through from providers and are not unique across turns
for all of them (per-response numbering such as `call_0`, replayed scripts).
`buffer_id_for` (in `garuda/core/buffer.py`) keeps `buf_<sha1(call id)[:10]>`
for the first use and, when the buffer already `holds` that id (in memory or on
disk, so it also covers resumed sessions), probes `sha1("<id>:1")`,
`sha1("<id>:2")`, ... until one is free. The tool runner's stubs and the
condenser's prune-time archives both use it. `ToolOutputBuffer.store` keeps its
replace-with-rollback semantics; callers that mint ids avoid collisions instead.
A buffer whose files were removed by retention counts as free again.

## 2026-12-11: `FlowNotResumable` covers every never-resumed flow (#1099)

`Flows.resume` raises `FlowNotResumable` for `flow.already_completed`,
`flow.stop_not_resumable`, `flow.quarantined` and `flow.interrupted_unsettled`:
a launched step that never settled is never replayed, so a program following
the documented `except FlowNotResumable` starts a new flow instead of dying on
a bare `FlowRefused`. Transient or actionable refusals
(`flow.resume_quota_wait`, `flow.recovery_required`, `flow.operation_managed`)
stay plain `FlowRefused`. The one `flow.interrupted_unsettled` that names a
still-running step process (wait, then resume) keeps that code and type; its
message says what to do.

## 2026-12-11: library code does not write the worktree choice to the host's terminal (#1100)

`choose_workspace` logged its routine "Session … works in worktree …" notice at
WARNING. Garuda configures no logging, so in a host that had not configured it
either (an SDK embedder, and the CLI) Python's last-resort handler wrote it to
stderr. The record is now INFO. CLI surfaces print their own end-of-run
`[garuda] worked in worktree …` / `[garuda] flow worked in worktree …` note from
session meta (including the dirty-source line); SDK callers read the worktree
from the flow result and session meta. No package-level `NullHandler` was added:
it would also hide every other `garuda.*` warning the CLI shows on stderr today.

## 2026-12-11: ACP server refuses a non-string method as Invalid Request (#1101)

`AcpServer.handle` checks that `method` is a string before the dispatch lookup.
A request with a non-string method (list, object, number, null) gets JSON-RPC
-32600 "invalid request: method must be a string" for its id, and the server keeps
serving. A notification with one is ignored. Before this, a list or object method
raised `TypeError` outside the handler's `try` and killed the server with a
traceback. Numbers and null used to get -32000 "unsupported method ..."; they
now get -32600 too. Unknown string methods keep -32000, so that behaviour does not change.

## 2026-12-11: MCP config shape validation (#1103)

An unreadable MCP config (missing, not UTF-8, other `OSError`) is a
`ConfigError` like an unparseable one, so `mcp list`/`mcp trust` exit 2. A list
`command` is split (first item is the command, the rest precede `args`) rather
than refused, matching Claude Desktop / VS Code configs; any other non-string
command is a malformed entry. A `null` `env`/`headers` value drops that key with
a warning rather than becoming `"None"`; a nested value is malformed. A
non-string server name (YAML `on:`, `123:`) is malformed. The bearer shorthand
never overrides an explicit `Authorization` header in any letter case.

## 2026-12-11: an opt-in separated read-only tier without Docker (#1137)

`harnesses.<id>.readonly_without_docker: copy` (user file only; a project file is
`config.project_widening`) lets a read-only flow step, terminal reviewer or
`parallel:` member on Claude Code or Codex run without a confinement image. It is
separation, not confinement, and is never a silent fallback: unset, every refusal is
unchanged; with an image configured the setting has no effect; checked and
dashboard-owned flows (`require_owned`) keep requiring Docker and the owned launcher
still refuses. The step runs on the host against a throwaway detached copy of the
workspace snapshot (`snapshot_proto.detached_repository`; a group's members share the
group's snapshot), with no lease capability, in the harness's readonly mode
(`default` on Claude, `read-only` on Codex) confirmed with `confined=False` (so the
mode itself must classify as readonly), with every ask denied (`deny_all`), no
allow-list and no consult host. The real workspace is always compared afterwards,
even for a `permissions: readonly` role without `no-edits`; a change stops with
`flow.no_edits_changed` and withholds the output. A change to the step's own copy
also fails closed (`flow.no_edits_changed`; a group's stays `flow.parallel_changed`)
rather than being accepted because the copy is thrown away. The copy is deleted
afterwards. Records say `readonly_tier: separated` (session: `{kind: separated,
method: copy, mode}`) and never write `confinement`. Codex is accepted although its
read-only mode runs read-only commands without asking (the reason the delegate step
refuses it): here the guarantee is the copy plus the workspace comparison, not the
asks. OpenCode is refused: none of its modes classifies as readonly, so denied asks
enforce nothing. The adapters' sources were checked (2026-12-11, re-checked
2026-12-12). claude-agent-acp 0.110.1 spreads `_meta.claudeCode.options` from
`session/new` and `session/load` into the Claude Agent SDK options and appends
its `disallowedTools` (v1 `acp-agent.js` `createSession`, v2 `setup.js`
`clientOptions`), so a separated Claude session sends
`_meta.claudeCode.options.disallowedTools: [Bash, PowerShell, Write, Edit,
MultiEdit, NotebookEdit]` (`SEPARATED_DISALLOWED_TOOLS`). Only that session sends
`_meta`; every other `session/new` and `session/load` is byte-identical. The adapter
does not echo the request, so the session records the tools asked
(`readonly_tier.disallowed_tools`) and the copy plus comparison stay the
guarantee. `readonly_tier.mode` is the mode the agent confirmed. Codex's
`read-only` mode is its own OS sandbox and is already used; codex-acp has no
option that removes its shell or `apply_patch` tools.
OpenCode has no read-only mode or OS sandbox. `garuda run`, consults and
scenarios still require Docker for read-only ACP runs.

## 2026-12-11: check steps are branching steps with a measured result (#1138)

A `check` step runs a command from the flow definition and launches no agent.
A flow with one is always a branching flow, so it needs `flows.branching` and
`flows.check_steps` (user `settings.yaml`, both off by default) and inherits
the #1054 refusals: no checked, dashboard, owned, run-parent or quota-recovered
start, no parallel, delegate or sign-off steps; and no reviewed flow yet. A
check step therefore never meets verification and never writes a verdict. An
attempt that reached an exit settles `done` for both results, with the routed
result in `receipt.check.result`, so its `findings` (Garuda's redacted,
line-prefixed record) reach the fix step and resume needs no new rule; a
timeout, a command that could not start (spawn error, missing cwd, exit 126 or
127) and a cancellation settle `stopped` and never route. A check that changes
the workspace is recorded (`workspace_changed`), not refused. The command runs
on the host in the flow's workspace in its own process group (a guardrail, not
a sandbox). In a project `garuda.yaml` a flow with a check step needs trust
and is withheld whole until trusted. The output is redacted before its tail
is cut (a window of the last 128,000 bytes, its partial first line and any
orphan private-key body dropped), so a cut never leaves an unmatchable piece
of a secret. Deferred: docker mode, reviewed flows, processes that leave the
group, a cap on the output file while the command runs.

## 2026-12-11: publishing a flow is a command a person runs, bound to its approval (#1139)

`garuda flow publish` and `garuda flow follow` are the first outward-facing
actions: a push and a pull request others can see. Both are off unless the
user-level `publish.enabled` is `true` (a project file can never turn it on),
each is run by a person for one flow, neither is ever a flow step, and Garuda
never merges. Every push re-derives its tree from the flow id: the flow
completed, a valid review approval's workspace version is the worktree's
fingerprint now, and a checked flow's checks passed; otherwise it refuses and
pushes nothing. Pushes are fast-forward only, as `garuda/<flow id>`, with the
user's own `gh` login, credential helper and hooks; no token is read or stored.
A follow round is a new flow linked to the first (`flow_follow`), run in the
same worktree, so review, packet, checks and approval are the ordinary engine's
and a completed flow's journal is never reopened. CI logs and comments are
untrusted: filtered by author, bounded, redacted and fenced to the reviewed
step's first attempt only; the reviewer never sees them. Rounds are capped and
each must change the pushed tree. This is a guardrail, not a sandbox.

## 2026-12-26: a trigger starts work with nobody watching, at most once per event (#1279)

`triggers:` is read from the user's global `settings.yaml` only and does nothing
until `garuda triggers enable`; until then `garuda triggers run` refuses too. One bad
entry refuses the whole block. **At most once, not at least once:** an event is
claimed on disk before anything starts, a launched process must take it over under
the trigger's lock before it touches the flow, and nothing moves an event back. So a
crash before the launch loses nothing, an event nobody took over is a proved
`start_failed`, and a dead process whose flow session does not say how it ended is
`uncertain`; neither is started again by itself. All of a trigger's state is one
document, so claim and cursor cannot disagree; a document that cannot be read holds
its trigger, because it may hold a claim, and no other trigger. The flow runs through
`garuda flow run`'s own parser and `run_flow`, so it has the same checks and
permissions, and a trigger approves nothing. Event data from outside is redacted and
cut before it is stored and fenced after the user's task. Sources are one file each
behind `garuda/triggers/sources/__init__.py` and only find events. `missed` belongs to
the schedule source, because no other source can miss a time. A completed run resets
the failure count; `stopped`, `start_failed` and `uncertain` count, a flow that waits
for a person or a limit does not; three in a row pause the trigger. On macOS the
default timer is a LaunchAgent, since cron cannot use the login keychain the
harnesses' logins live in. The timer code is shared with quota recovery
(`garuda/runtime/user_timer.py`), whose files, messages and behavior did not change.

## 2026-12-26: a pull request starts a flow only for a listed author, and a fork only in Docker (#1280)

GitHub triggers poll through the user's `gh` login; Garuda reads no token and posts
nothing back. `authors` is required and means the author of the pull request or issue,
not who pushed or labelled. Everything GitHub sends except ids, numbers and commits is a
stranger's text: it goes only into the fenced event data, never into a command, a
summary or a path. Unlisted authors, forks, and labels or pull requests that were gone
again are recorded as skipped events, without their text. `forks: true` is not a
promise in the docs but a refusal in the flow service: the flow starts, and resumes,
only when each step is a read-only external role with a confinement image that passed the
preflight, and no check runs on the host (`flow.docker_required`). So fork flows cannot
edit files. The commit in the event is what is checked out, by its id, in a detached
worktree of the user's clone; no ref moves, and hooks and filter commands are off. Its
checkouts are removed after 7 days when nothing changed in them, never with work in them.
`opened` has no commit in its key, since a pull request is opened once; `updated` has the
head commit and `labeled` the id of the label event. A trigger that was just turned on
takes GitHub's own clock as its start, so a wrong local clock starts nothing old.

## 2026-12-26: webhooks are received on a local address, and proved before they are read (#1281)

`garuda triggers serve` binds a loopback address only; a tunnel is the user's choice.
So the peer address and `Host` prove nothing (every request comes through the tunnel)
and are not checked: the trigger's secret is the whole gate, and `Origin` is refused.
A secret is random, made by `garuda triggers webhook NAME`, shown once, and kept in one
owner-only file for all triggers, outside settings and trigger records. One file, so that
looking a name up takes as long whether or not it exists. `--new-secret` replaces it at
once, with no time in which both work: a leaked secret must stop now, and a sender that
is refused meanwhile can send again. Without proof every request gets one answer after
the same work, and shares one count for all names; a proved sender has 60 requests a
minute for each trigger, refused ones included. The limits are kept in memory, the
repeats on disk. A delivery id is part of the event's key, so it is scoped to its
trigger; a body without one is keyed by its hash and the time it first came, written
before the event, not by a clock window that a repeat could straddle. A request that
does not match `when`, and GitHub's `ping`, are answered and not recorded. Known limit
of GitHub's format: the signature covers the body, not the delivery id or a time, so
someone who can read a signed request could send it again under a new id. Hence HTTPS.

## 2026-12-26: real ACP turns are recorded once and replayed in CI (#1277)

`scripts/record_acp_session.py` (opt-in, a real login, never CI) saves both sides of
one small turn; `garuda/acp/replay_agent.py` plays the harness's side back and
`garuda/acp/session_replay.py` compares what `AcpRuntime` made of it with a stored
result. Both live in the package, like `fake_agent.py` and `conformance.py`, because
the recorder and the tests share them. The replay is strict about what Garuda sends:
a different message stops it, and only a listed difference with a reason passes; an
unused entry fails. Order is replayed, time is not, and two frames whose order was
chance (an answer to an approval, anything after a turn's end or a cancel) are put in
one fixed order. The prompt is taken from the recording, so rewording a scenario never
spoils an old one.

Privacy: a real `session/new` is followed by the account's e-mail address,
organization and plan (`auth/status_update`), the user's own commands and skills, and
models only some accounts see. These are blanked by field, not by pattern, before the
pattern rules of `capture_acp_capabilities.py` run; the file is then refused if any
secret pattern, home path, user name or computer name is left, and a person reads it
before it is committed. Unredacted messages exist only in a temporary directory that
is removed at the end, also after a refusal.

## 2026-12-26: a drafted flow is untrusted text and a person's yes is the only way in (#1278)

`garuda flow new` asks one of the user's roles for a flow and treats the answer
as untrusted. Only one flow and new roles are read from it. A new role may name
only a harness and model the user's `garuda.yaml` already has, may not have more
permission than the user's own roles on that harness, and may not set approvals,
a fallback, consult or an agent. The real loader, the `config check` role rows
and `FlowRunner.check_roles` (the engine's own start refusals, without a launch)
must all pass; one repair gets the exact errors. The flow goes to the user file
only, a name in use (user, project or packaged) is refused, and there is no
`--yes`: without a terminal nothing is written. A yes covers exactly what was
shown, so the file is read again before the write and any change refuses. A yes
may turn on `approvals.signoff_steps` or `approvals.parallel_edits` (shown
first, refused when the user set it to false); `settings.yaml` is never written.
The preview's powers come from Garuda's role rules, and a role it cannot judge
"can do everything". The session gets an empty folder, so it may use the
separated read-only tier without the user's opt-in, which exists for steps that
read a workspace; a native role gets no tools. The skill is package data of
`garuda/flow_authoring`, not a default skill, so ordinary runs do not carry it.
The eval (`evals/flow-authoring`) judges a flow by running it with the fake
agent, never by a model or by reading the YAML's style, and never runs a command
an answer names. Models are measured by hand; CI grades stored answers.

## 2026-12-26: `garuda flow new` writes the flow, the user sets up its start (#1278, #1279)

A request such as "every night, ..." gets a flow for one run and a sentence that
the user still has to set up a trigger. It is not refused, and the command never
writes a `triggers` block: that block is in `settings.yaml`, which it never
writes, and starting work with nobody watching is a separate choice. The guide
also says that a second agent is a role that did no part of the work, counting
the lead, worker and citer of a `delegate` step. The eval's `nightly-commits`
case follows `inputs` back from the summary to a step that may run commands,
because a flow that reads the commits and does not hand them on also completes.
