---
search:
  boost: 0.1
---

# Garuda — Architecture

Garuda is a coding-agent harness: it puts a model in a loop with tools, an
environment, and a completion gate, and runs a task to done. This document is the
orientation for someone about to change the code. For the file-by-file map see
[MODULES.md](MODULES.md); for what is knowingly unfinished see
[BACKLOG.md](BACKLOG.md).

Historical design documents and closed review ledgers live in
[archive](archive/index.md). They are kept for provenance and are **not** maintained —
do not read them as current behavior.

## The two things to understand first

**1. One selector decides native run posture.** `AgentConfig` has dozens of independent
switches, which is right for ablation and wrong as an interface. `mode` implies a
coherent set of them (`garuda/core/modes.py`):

| Mode | Gates | Use |
|---|---|---|
| `interactive` (default) | none that cost a model call | day-to-day runs |
| `eval` | LLM judge, acceptance contract, discriminating + stable evidence, side-effect sweep | graded benchmark runs |
| `rigorous` | `eval` gates plus a plan → execute → critic agent | maximum scrutiny |
| `readonly` | `interactive` gates, permissions forced read-only — over the profile too, and `bash` limited to screened inspection commands | inspection |

`standard` is a back-compat alias for `interactive`. The default is deliberately
cheap: a bare `garuda run` pays for the work and the local checks, nothing else.
`eval` costs roughly two extra model calls per completion attempt plus a re-run of
each verification command — that is the posture benchmark numbers come from, and
it is opt-in.

Precedence, widest to narrowest: `AgentConfig` defaults → mode preset → fields the
profile YAML declared explicitly → explicit CLI flags.

ACP launch authority uses the strictest of the run mode, permission flag, role
permissions and no-edits policy. A readonly request requires the user-configured
Docker image and a passing preflight before any ACP adapter starts. Foreground
and queued runs, continuations, and starters share the permission decision.

**2. Trust boundaries are not all equal.** Three mechanisms limit what a run can
do, and only one is a real boundary:

| Mechanism | What it is |
|---|---|
| Docker workspace | **A confinement boundary.** The real answer for untrusted work. |
| macOS Seatbelt | A blast-radius reducer. Writes are confined to the workspace; **reads are not** — Seatbelt has no working allow-then-deny-subpath override for `file-read*`, so a sandboxed command can read host files. Documented in `workspace/sandbox_policy.py` and surfaced at runtime. |
| Permission rules | Guardrails. Path and command rules screen a call's *arguments*, never its results, so a broad read can still surface denied content. Deny regexes lose to shell expansion and indirection. |

If a change depends on one of these holding, check which one you actually have.

Opt-in `code_cell` tools run short Python cells in a scratch-only confinement.
`SandboxEnvironment` admits Linux/bwrap with a private PID/network/mount namespace
and runtime read mounts; Seatbelt and unsandboxed fallbacks refuse. The check is
made on the backend under the loop's health monitor, as for the debug tools. Docker and
remote Docker owners first check the existing workspace container, then create a
separate, resource-limited, network-disabled container with no workspace mounts.
The preinstalled `python:3.12-slim` cell image supplies Python independently of the
workspace image; execution never pulls or installs dependencies. The environment
owns launch, namespace/container teardown and cancellation, including descendants.
The worker has no host filesystem or socket bridge. JSON `tool(name, arguments)`
requests return through the active `ToolRunner`'s ordinary target resolution,
permissions, hooks, memo, effects ledger, output capture and event recording.
Nested results stay out of the model transcript; the cell selects its result.
Cell and nested events carry `cell_id` and `nested_index` (zero for the cell).
Cells are mutating, excluded from defaults and broad presets, and denied in
read-only mode. Code/input bytes, the cell's own time, output and nested requests
are bounded; death or interruption never authorizes automatic replay. The time budget
covers admission, launch, the cell's own code and delivery but pauses during each
nested call, which its own tool timeout and approval path govern; the run deadline
still caps the remaining budget. Bounded teardown is additional to execution time.

Smart command screening checks original and continuation-joined text. Raw path
tokens and raw root/home-removal refusals remain authoritative even if a comment
view disagrees. Denied paths mentioned in comments can therefore refuse a call.
Only literal newlines split fallback shell lines. Incomplete tokenization still
requires approval when no hard refusal was detected. `core/shell_syntax.py` shares
quote, escape and Bash separator handling across permissions, evidence segments
and read-only inspection; these lexical views are not a complete shell parser.
Path rules compare normalized workspace-relative paths, including physical aliases
of the workspace root and operands relative to a command's explicit `cwd`.
Relative patterns never match ancestor directories above an in-workspace path;
absolute patterns still match absolute paths, and outside paths retain literal
and absolute screening. `core/path_identity.py` always normalizes operands and
rules to NFC and then casefolds them. There is no filesystem case probe; distinct
case-sensitive files may be over-denied. Operand forms are computed once before
matching rules. Read, write, search, ls and shell checks share this comparison.
The active root is scoped to each async run and restored on exit, so concurrent
runs can share a policy without changing each other's path decisions.

Project MCP trust binds the raw configuration and identified repository launch
files: positional paths, attached option values, path-taking flag values, local
Python `-m` modules/packages, and the containing directory trees of scripts.
`mcp/launch_files.py` discovers these without importing project code;
`mcp/trust.py` hashes and persists the grant. All trees use the same 4,096-entry
limit; enumeration/hash errors and oversized trees refuse trust. Launch trees
exclude `.git` entries, Git's resolved separate administrative directories,
`__pycache__`, `.pyc` and `.pyo`. Explicit Git metadata operands and aliases
are marked unpinned. An unresolved checkout pointer refuses launch-file binding.
A resolved Git or common directory inside the project other than the root `.git`
remains excluded and marks code unpinned, with its relative path as a reason:
that directory could also contain imported project code. Binding version 4
requires earlier grants to be reviewed once.
Project Python servers launch with `PYTHONDONTWRITEBYTECODE=1` and a
`PYTHONPYCACHEPREFIX` in an owner-only Garuda cache outside the repository, so
planted repository bytecode is not selected.
Sourceless bytecode in selected trees and interpreter flags that bypass the
cache controls refuse launch rather than execute unbound bytes.
Stdio servers use the workspace root as `cwd`, matching trust resolution.

Code-loading environment variables (`NODE_OPTIONS`, `PYTHONPATH`,
`PYTHONSTARTUP`, `PYTHONHOME`, `LD_PRELOAD`, `LD_LIBRARY_PATH`, `DYLD_*`,
`RUBYOPT`, `PERL5OPT`, `JAVA_TOOL_OPTIONS`), unresolved code/path operands and
package runners produce `code_pinned: false` with reasons before consent and
at trust checks. Consent names the bound trees and exclusions. Ordinary scalar
arguments such as `stdio` or `--port 8080` do not imply unpinned code. Installed
code and dependencies outside the selected trees remain outside this static
binding. Older grants say "trust needs review after the binding update";
users must review and trust them again. The trust command reports each server
and continues after a binding failure, returning a failure status if any fail.

Generated context redaction covers credential identifiers such as `DB_PASSWORD`,
`AWS_SECRET_ACCESS_KEY`, `OPENAI_API_KEY` and `HF_TOKEN`, including `=` and `:`
assignments, plus standalone `hf_` and `sk-ant-` token shapes. Both current-task
and handoff writers redact check evidence and failures before publishing.
The key must be a whole credential name (`bypass` or `compass` is not one) and
the value must not be a type, call, reference or placeholder; a bare `pass`,
`secret`, `token` or `pwd` key, which is also ordinary English or the working
directory, needs a quoted or high-entropy value (#870).
This is best-effort pattern redaction, not a guarantee for unknown secret forms.
Images, PDFs and spreadsheets use `Environment.read_bytes`, which follows the
backend's file-path policy instead of reading through an unchecked shell command.
`WorkspaceAccessDenied` marks workspace-policy refusals; ordinary OS access errors
remain tool errors and are not counted as policy denials.
Local full-text reads retain original line endings, and bounded read digests
identify that same UTF-8 content. Local writes encode before touching the target,
stage in its directory, flush and fsync, then replace atomically while preserving
the existing file mode and following file symlinks. If staging creation fails
with EACCES, EPERM or EROFS for an existing writable regular file, the write falls
back to truncating and writing the already-encoded bytes in place. This permits
edits in non-writable directories but can lose data on mid-write I/O failure.
Other staging or replacement failures leave the destination unchanged. Staging
files named `.garuda-write-<hex>.tmp` are visible to watchers and Git and may
remain after SIGKILL. Symlink resolution loops return ELOOP tool errors.
Cancellation waits for the write thread to settle but does not promise rollback.
This is single-file publication, without a
compare-and-write lock or directory-fsync crash guarantee. Docker/remote uploads
validate UTF-8 before staging and always clean up host staging files; their
`docker cp` destination writes do not acquire the local atomicity guarantee.
File-writing tools report encoding and OS write failures as tool errors.
Glob carries find/sort/filter failures and these utilities' own stderr through
its shell pipeline's status channel. Diagnostics fail closed even with a zero
utility exit status; unrelated login-shell startup stderr does not fail a
successful search.
Traversal completeness still depends on the host utilities reporting failures;
macOS find can silently ignore symlink cycles.
Lazy `use_tool` calls resolve into the shared runner before target hooks, required
arguments, memo, ledger and event handling. Resolved tools remain bound to that
call instead of expanding the run's direct tool map. Null lazy arguments retain
the no-argument-call behavior. The parallel runner reclassifies calls
after hooks; a batch containing a rewritten mutation runs sequentially.
Stateless local cancellation settles readers and retains cleanup failures as the
original cancellation's cause rather than replacing the cancellation outcome.
Stateless local execution returns when the shell exits, not when its pipes reach
EOF: a background process that kept stdout/stderr (`server &` without a redirect)
costs at most the 5 s drain bound, keeps the output already read, and is left
running for the launch record and pre-completion sweep. Only a real timeout kills
the process group.
Persistent-shell cancellation signals the live process group while holding the
command lock, reaps the shell, closes its pipes and discards the interrupted
frame. The next call starts a new shell.
Cleanup retries before another command when exit is unproved. A reaped shell
with retained pipes releases those pipes after the drain deadline. Process groups
are signaled only while the shell has no recorded exit status. Repeated cancellation settles through
`workspace/settlement.py` in both local execution modes.
Managed tmux panes launch Bash without startup profiles or rc files, with history
expansion disabled and no user history file. The completion marker runs outside a
safely quoted `eval` argument, so a command's trailing comment cannot swallow it
while shell state remains persistent. Because a framed command reaches the pane
single-quoted, it needs no history approval. Raw-key requests
(`marker_polling: false`) go to whatever runs in the pane, so in smart mode their
unquoted or double-quoted history references require approval, even behind an
allow prefix. Pane start refuses a reported tmux older than 3.2
(`new-session -e`); an unparsable version such as `tmux master` is accepted.
An explicit relative tmux working directory is interpreted from the workspace
root. The directory change and command run in one pane operation. If the pane
cannot enter the directory, Garuda returns that failure without running the command.
A JSON-RPC server with an explicit agent allowlist or permission ceiling refuses
request overrides of workspace, backend, Docker host/image, agent directory and
MCP configuration before activation. These settings remain operator-owned.

HTTP transports validate declared body bounds before allocation and apply their
header security gates before reading bodies. Dashboard Host/Origin/token rules
and JSON-RPC's bearer/no-Origin policy remain distinct. JSON-RPC permits 32
authenticated body reads and ordinary dispatches; excess requests receive 503.
Long synchronous `run` dispatches use a separate 32-slot limit so status/cancel
remain available. Headers have a separate 128-read cap and five-second deadline;
a fresh connection replaces the oldest pending header read when full. Completion,
read failure and cancellation release only the capacity that request acquired.
The dashboard requires decimal Content-Length values, rejects differing duplicate
lengths and any Transfer-Encoding with 400, and closes on header refusals. Its
body limit is 12 MiB, versus JSON-RPC's 32 MiB; body reads use 30-second timeouts.

Inbound ACP retains partial NDJSON across reads up to the codec's 16 MiB frame
bound, ignores blank lines and refuses unfinished records at EOF. The package
exports `AcpServer` lazily so module execution does not preload its entry point.
The output queue holds up to 32 frames and applies backpressure without a
timeout while stdin remains open. Input reads continue during an ordered
dispatch, buffering at most the frame bound plus one read chunk, so EOF can be
observed while output is blocked. Only after input EOF (or teardown begins) do
output queue waits, the prompt grace period and output drain share one cleanup
deadline. The deadline bounds output waits after EOF, not an in-flight ordered
handler such as session creation or runtime startup. Expiry during an output
wait stops the writer and marks output as failed. Nonblocking
writes let the server stop an unfinished drain at that deadline. A terminal
writer failure wakes the nonblocking input loop
and starts session teardown even if the client keeps stdin open.
Dashboard tail and SSE readers share bounded window scanning: complete event
lines over 4 MiB are skipped at a newline, counted in the tail's `malformed` field
and SSE `skipped` events (`data: {"malformed": count}`). Torn final lines retain
their cursor. SSE ends a finished session when a poll delivers no records and
leaves the cursor unchanged, including when a crash left a torn final append.
A poll that skips an oversized record advances the cursor and continues streaming.

## Child live deltas

The SDK's `SoftwareAgent.run` and `Conversation.run` accept
`subagent_deltas=True` with `on_delta`. It is off by default.
`AgentConfig.stream_subagent_deltas` carries this choice into `prepare_run`,
which sets `SubagentRunner.parent_delta_consumer` only on runners it constructs;
caller-supplied runners retain their own consumer policy. Ordinary child calls
stream through that consumer with `LiveDelta.source` (child session id), `agent`
(resolved child profile) and `depth`. The run's own calls retain `None` labels
and depth zero. Editing workers use their candidate id as the source.

Each child uses its own config and enables forwarding to nested runners. Labels
are added only when `source is None`, preserving the innermost child's identity.
A labelled `discard` invalidates only that source's current call. Concurrent
editing workers forward as fragments arrive: order is preserved within each
source, while sources interleave by scheduling. Consumers must group by source.
Consumer errors detach for that model call and are recorded in the child's log;
observation does not alter child context or parent messages. Native terminal
run/chat enable forwarding wherever the parent preview is enabled and TERM is
usable; dashboard chat enables it for each turn. The SDK default stays unchanged.
Terminal child tails share a single transient Rich Live with the parent (three
visible child lines, eight tracked sources, 512 characters per tail); the plain
backend gives the parent priority on one erasable line. Inherited event observers
synchronously retire child calls before tool dispatch and clear all child tails
on parent response/tool/user/session events. Approval prompts suspend previews
process-wide so sibling streams cannot overwrite a prompt.

Dashboard `child_previews` is null or `{after, items: [{source, agent, depth, text}]}`:
four bounded 1,000-character tails, anchored to the parent event cursor. The client
rejects stale anchors and displays escaped, collapsible rows with expansion
preserved across polls. Admission, stop, job cancel and settlement reset state.
Child deltas never enter event logs. Streamed child responses gain the existing
`live_coverage` and error metadata. Consults do not forward because their answers
can be withheld after a workspace guard; collection calls are auxiliary and also
excluded.

## Held native conversations

SDK and dashboard conversations share `session_service.ConversationRecord` for
message/working-state checkpoints and final outcomes. A new user turn is
checkpointed before it updates the live conversation or starts queued work.
If that checkpoint fails, the dashboard retains the pending attachments for
retry. Loop progress and settlement update the same shared history.
One outer session span covers all turns, allowing strict
recovery audit and resume. Closing persists the actual last result, failure or
cancellation. The SDK and dashboard cancel and await the active turn before
session or workspace teardown and lease release.

## The run path

A task flows through these in order. Following this list top to bottom is the
fastest way to learn the system.

1. **Entry** — `interfaces/main.py` (CLI), `interfaces/server.py` + `jobs.py`
   (job-queue server), `sdk/software_agent.py` (library), `triggers/runner.py` (a
   flow nobody is watching, through `garuda flow run`'s own path). Task-running entries
   resolve a task, a model, and a workspace. The `eval dual-model report` CLI
   is deliberately different: it is a read-only consumer of completed native
   session evidence and never constructs a model or provider client.
2. **Profile + posture** — `agents/setup.py::prepare_agent_run` is the shared
   chokepoint: it loads the profile (`agents/loader.py`), turns it into an
   `AgentConfig`, applies the mode preset, builds the toolkit and the permission
   engine, and resolves the reasoning and optional collection clients. New wiring
   belongs here, not in each entry point.
   ACP role planning uses `agents/role_agent.py::bind` for definitions from the
   role or an explicit CLI selection. Queue admission also uses this binding
   and checks the admitted definition digest again before execution.
3. **Environment** — `workspace/factory.py` picks local, Docker, remote, tmux,
   or an attached running container (kind `container`, never owned).
   Everything the agent runs goes through the `Environment` protocol
   (`workspace/protocol.py`), which is what makes the same loop work in a
   container and on the host.
4. **Loop** — `core/loop.py::DefaultAgent.run` drives turns: call the model,
   execute tool calls, feed results back. It delegates the rest to four
   collaborators assembled by `core/run_state.py::prepare_run` — `run_state.py`
   (setup and carried state), `steering.py` (what the harness tells the model
   between turns), `tool_runner.py` (executing calls), `completion.py` (the gate).
   Stuck runs escalate rather than only nudge: `repeat_guard.py` names a call
   that keeps failing identically, then refuses it before execution (only when a
   repeat cannot change the outcome; time- or state-dependent calls are only
   steered), then winds
   the run down (`repeated_failure`); `steering.py` does the same for responses
   that call no tool (`no_tool_calls`), through the ordinary final-turn path.
   `core/rigorous.py` wraps the whole thing with plan/execute/critic when the mode
   asks for it. The packaged read-only planner selects from the caller's
   admitted tool instances and enforces the caller's permissions, tool-effect
   ceiling, and per-tool limits.
   `core/spend.py::SpendGate` shares a token/dollar budget across the native run
   tree. With a token cap, `model/accounting.py::admit_call` counts the complete
   request and obtains the model's output bounds. Admission clamps the output
   ceiling to the remaining tokens under the gate lock and reserves prompt plus
   exactly the ceiling sent on main, streaming and auxiliary calls. LiteLLM's
   `output_token_bounds` shares thinking requirements with request building and
   every model wrapper, and clamps to LiteLLM's known `max_output_tokens` limit
   (unknown limits keep the requested ceiling). Main calls require the smaller
   of their ceiling and 1,024 tokens, adding the thinking budget plus one when
   enabled, up to the ceiling. Auxiliary calls require their entire requested
   output (4,096 when unset). Admission refuses when the minimum cannot fit.
   Without a token cap, an unset output ceiling stays unset. Prompt counts are
   estimates. Stream fallback can make a second full non-streaming call inside
   one reservation, roughly doubling that call's spend; transport retries also
   re-send requests. Actual usage is retained even above the reservation.
   Forced final-submission refusals use the same `spend_limit` result, event and
   cause metadata as ordinary turns.
   The root runner writes an initial `spend_gate` checkpoint after resume
   inheritance, then checkpoints each admission under the gate lock before the
   request is sent and each settlement after usage is charged. A checkpoint
   write failure at admission refuses the call with cause `checkpoint` and reports
   `Run stopped fail-closed: run-tree spend could not be recorded (<detail>)`.
   The native loop and rigorous critic share the refusal formatter in
   `core/spend.py`; session-end reason `spend_limit` and cause metadata are unchanged.
   A settlement write failure warns and retains the previous reservation record.
   The root runner clears its checkpoint sink on exit so a reused gate can
   checkpoint to the next session. Final snapshot write failures warn.
   Resume charges crash-interrupted reservations at their token estimate with
   unknown cost, retaining interrupted-call provenance through later resumes.
   Failed calls without usage release their reservation only for definite
   rejections (context overflow or integer HTTP 4xx except 408); a retried call
   is a rejection only if every failed attempt was a definite rejection. A 4xx
   after any streamed chunk or delta is an unknown outcome, not a definite rejection.
   Interruptions keep reported partial usage and known dollars with unknown cost,
   charging no less than the reservation estimate as interrupted calls. Other
   exceptions without usage charge the estimate as unknown-outcome calls with unknown cost.
   Calls with reported usage or a successful completion sum tokens per attempt.
   Each attempt without usage, except a definite failed rejection, adds the
   largest positive reported prompt size in the call, or the reservation estimate if unavailable,
   with unknown cost. This lower bound excludes unreported generated output;
   `unreported_failed_attempts` survives checkpoints and resume. Unknown cost
   and estimated-token calls count once per call, without duplicating the
   whole-call failure estimate.
   A trailing interrupted active attempt charges the larger of its reported tokens
   and its own reservation, on top of earlier attempts' reported tokens and
   missing-attempt estimates. An increase over the active attempt's reported tokens
   counts as estimated. The whole-call reservation floor still applies after this sum.
   Dollar-only admission refuses that unknown cost; dollar caps remain stops
   based on reported spend. Legacy missing snapshots retain unknown prior spend.
   `core/read_model.py` projects persisted spend limits, scope, settled/reserved
   tokens, unknown-cost provenance and resume inheritance into session rows for
   CLI inspection and the dashboard's run page and Usage page. It validates snapshots
   without mutation: absent spend is `null`, malformed spend is `unreadable`,
   and unknown cost retains known settled dollars only as a labelled lower bound.
   An opt-in `core/advisor.py` reuses consult admission and between-turn steering.
   Definitions select repeated-failure (the default), first-plan and
   first-candidate checkpoints. Notes require literal evidence citations and are
   capped and deduplicated. A candidate note may defer completion once within
   existing budgets; it never counts as verification or independent review.
   Awaited consults recheck run liveness before delivery, including cancellation
   during cleanup. Native consults, including advisor calls, receive the active
   run-tree spend gate by reference through the consult service. Their own loop
   and auxiliary accounting admit and settle against it while retaining child
   events and receipts. Only the asker persists the shared `spend_gate` snapshot
   for resume; consult child metadata does not claim the tree's spend as its own.
   A refused call fails the consult; failed advice never changes the parent's
   authority. Capped runs refuse ACP consult targets with
   `consult.spend_unsupported` before dispatch because their model calls cannot
   be metered; uncapped ACP consults retain separate, potentially unknown usage.
   Optional declarative reminders (`plugins/reminders.py`) observe completed
   tool results through the existing after-tool hook point, including parallel
   and discovered calls. Only global settings and project settings enabled by
   the existing global `trust_project_hooks: true` opt-in supply rules. The
   matcher reads complete, bounded arguments or the observed result outcome;
   rules cannot supply regexes, callables or commands. Per-run state queues
   source-labelled advisory text for `steering.flush`, with pending and repeated
   trigger deduplication, per-rule limits and a shared injection ceiling. It
   survives compaction, adds no turns, and never changes permissions, schemas or
   completion gates. Bounded text-free audit snapshots retain trigger, injection
   and suppression counts for trajectory inspection. No rules is the default.
   The loop calls `Model.complete()` unless the run was given a
   `model_delta_consumer`. Then `_timed_complete` makes the call through
   `model/streaming.py`: text and reasoning deltas reach the consumer, the
   stream is assembled into the same `ModelResponse` before any tool is
   dispatched, a stream that fails before its terminal chunk falls back once to
   `complete()` (the consumer is told to discard what it showed), overflow
   propagates to the shrink-and-retry path, and cancellation propagates with
   nothing assembled or replayed. Reported partial usage survives cancellation,
   including during fallback, as `model_call_failed` with `outcome: interrupted`
   and live coverage metadata; the spend gate charges it as a lower bound with
   unknown cost, charging the interrupted active attempt at least its own reservation
   on top of earlier attempts. The `model_response` event records `live_coverage`
   (`streamed`, `fallback`, `not_streamed`) and `stream_error` apart from the
   call outcome. Native `garuda run` attaches the consumer through the shared
   runner when stdout is a TTY, unless `--no-stream`, `--quiet`, `--json` or
   output-withholding `--no-edits` is selected. Its existing CLI event renderer
   replaces the transient text preview on discard or response assembly and
   closes it on failure/cancellation. Preview storage and rendering are bounded
   to a terminal tail and refreshed at most ten times per second; dumb/unset
   terminals suppress previews and child forwarding. Labelled subagent tails
   share the region; child event observers retire them before tools, and approval
   prompts suspend every renderer inside `TerminalApprover`'s presentation lock,
   including withdrawn-input draining and re-prompts. Exiting suspension redraws
   retained tails or resumes the spinner even with `--no-stream`. Completed
   responses render in full, and final output is deduplicated against all rendered
   responses of the run.
   Native `garuda chat` attaches the same consumer on a TTY unless `--json` or
   `--no-stream` is selected, using its existing renderer and event drain. Its
   thinking status spinner yields to the preview and resumes when it is cleared
   or replaced, covering tool execution and waits for the next model call. The
   thinking context stops the status on exit, and every turn exit clears
   that preview after draining events, including failure and cancellation.
   Chat retains its existing final done panel.
   Tool arguments and reasoning are never
   displayed as live text. The SDK exposes the same consumer as `on_delta` on
   `SoftwareAgent.run` and `Conversation.run`. Dashboard chat attaches the same
   consumer and exposes only a transient 4,000-character text tail in its live
   chat state. The browser matches that preview's event anchor to the persisted
   tail to suppress stale previews after completion or fallback. Reasoning and
   partial tool calls stay outside this preview; no delta events are persisted.
   Turn admission, accepted chat stop or job-cancel requests, and the owning
   job's settlement clear the preview, including before a new turn waits in the
   job queue. Both cancellation routes clear matching chats on the event loop
   before returning; the chat stays busy until its job settles.
   ACP does not attach it; external harness streaming is separate.
   Standalone ACP runs can use explicit post-run acceptance checks even though
   the native completion gate does not run inside the external harness.
   Native edit/write/multi-edit tools return bounded advisory syntax/lint state
   in `ToolResult.metadata["diagnostics"]`. Each checker reports availability,
   execution, a source digest, status and timing; observed content changes
   invalidate the result. Known pre-edit content permits conservative attribution
   through the same fixed checkers, only when a violation needs comparison.
   Missing, failed or ambiguous checks never imply clean or introduced findings.
   This tool metadata does not enter acceptance verification or authorize project
   commands; the existing acceptance owners remain authoritative.
   `Model.complete()` and LiteLLM's `complete_streaming()` preserve the
   provider's finish reason and status in `ModelResponse.raw`. The lower-level
   `stream()` helper carries observed values on `StreamDelta`, including empty
   terminal chunks; absent metadata remains `None`, and content or tool calls
   never imply a reason. Usage-only trailing chunks cannot clear an observed
   value. This is model-helper behavior, not native loop streaming.
   An enabled collection client does not own this loop: the reasoning model must
   call `delegate_collection`. `prepare_run` then constructs a bounded
   `CollectionCoordinator` from the live environment, parent context, buffer,
   permissions, events, and deadline. Its child reuses `DefaultAgent` with a
   separate model context, read-only toolkit, sibling trace, and
   `submit_collection` terminal strategy; that terminal can never complete the
   parent run.
   Each collection attempt, including a reasoning-model fallback, inherits the
   active root spend gate before binding its child event store. Collection job
   limits remain additional limits; they cannot reset the tree's remaining spend.
   The shared gate tracks refusals within each attempt's async scope, including
   those caught by the worker's auxiliary callers. A worker refusal fails the job
   with a structured `spend_cause` and suppresses reasoning-model fallback.
   The delegation tool propagates that refusal to the parent's `spend_limit`
   exit. Refusals by concurrent callers leave the attempt's outcome intact.
   Ordinary native `invoke_subagent` calls preserve an accepted schema result
   through `core/child_result.py`. The tool keeps its human summary and adds a
   versioned `child_result` metadata envelope; deterministic JSON in the tool
   message gives the next parent request the same value. Values up to 8 KiB
   (or the smaller current output budget) are inline. Larger values are
   atomically published to the parent's existing output buffer and carry a
   byte-counted, SHA-256 reference retrievable in character ranges. If parent
   storage or `buffer_slice` is absent, delivery says `unavailable` and exposes
   neither a clipped value nor a reference. `ToolRunner` retains only this
   validated metadata contract, rather than arbitrary tool metadata.
   Schema validation remains separate from task verification: only a child
   accepted by every configured completion gate gets an output. A child-scoped
   workspace baseline/delta supplies changed paths where the actual backend is
   host-backed; non-repository, non-local and unreadable workspaces remain
   explicit attribution states. Docker attribution additionally requires the
   environment's proved host bind root; container `/workspace` is never treated
   as a host evidence path when that identity is absent. Long paths are omitted
   with counts rather than presented as truncated filenames.
   A trusted caller may supply `AgentConfig.editing_workers` (or the runner's
   `editing_workers`) with a `LocalEditingWorkers` service bound to its held
   mutating parent lease. Only then does `invoke_subagent` offer
   `editing_worker: true` and shared run assembly add
   `integrate_editing_worker`. `LocalEditingWorkers(max_concurrent=1)` defaults
   to sequential execution and accepts integer limits from 1 through 8.
   With the default limit, a second run or integration during a live run returns
   `worker.busy`, replacing the previous `worker.uncertain` after receipt publication.
   Each editing child gets a detached snapshot repository, a unique session,
   mutating workspace lease and native
   capacity reservation with its own holder, lease identity and heartbeat under
   the same `DelegationBudget`. Admission reserves against the configured native
   ceiling, or `max_concurrent` when none is configured; a parent native slot
   counts against that ceiling. Capacity-full still settles as
   `worker.capacity_unavailable`. Children require schema-bound output, inherit
   the model and narrowed turn/output/deadline allowances, and receive only admitted stateless built-in
   tools; nested delegation, MCP, tmux and parent-bound services are excluded.
   After recovery settles, admission exempts only this service instance's live
   candidate IDs whose receipts remain `admitted` or `running`. Uncertain
   siblings, other instances' live workers and exited runs with stale running
   receipts still block admission and integration. Integration is exclusive and
   serialized: no integration overlaps a live run or another integration.
   `SubagentRunner.run_editing_workers(requests)` is a programmatic batch API.
   Before any launch it refuses the whole batch for missing service, busy runner,
   empty/oversized batch, disallowed profiles, depth, launch budget or deadline.
   It charges all launches together, uses `asyncio.TaskGroup`, and returns results
   in request order. Child exceptions propagate as `BaseExceptionGroup` after
   siblings are cancelled and each settles through its quarantine path; caller
   cancellation likewise quarantines each live child independently. Ordinary
   `run()` and model-driven `invoke_subagent` remain sequential. A trusted caller
   can also set `AgentConfig.editing_worker_fanout=True` to admit the run-scoped
   `fan_out_editing_workers` tool. Shared assembly requires a service, admitted
   `invoke_subagent`, local workspace, unrestricted effects, effective tool
   permission outside readonly, no denial of `invoke_subagent` or
   `integrate_editing_worker`, no explicit removal, a nonempty allowlist when
   configured, and another delegation level. Profiles, settings, CLI and ACP
   cannot set the opt-in; delegated children never inherit the tool. The tool
   validates the whole request and refuses exhausted run-tree spend before
   delegating unchanged bounds to `run_editing_workers`. Each task resolves the
   parent's `invoke_subagent` permission, including ASK, before any launch;
   integration resolves `integrate_editing_worker` permission per candidate through
   the same engine and session broker. Typed receipts follow request order and fit
   the smaller of the live output budget and buffer threshold; insufficient receipt space
   refuses before launch. Optional `in_order` integration only calls the existing
   checked `integrate` after all children settle and stops at quarantine. Entries
   omit the pre-integration `state` after an attempt; `outcome` and
   `integration.state` describe its result. Integration receipts pass through
   the service's `rebase` evidence when present. Spend refusals preserve their cause.
   Ordinary escaped exception groups map to `worker.batch_failed`; cancellation
   propagates. Permission checks remain guardrails, not a sandbox.
   Every child inherits the parent's approval handler through relocated permission
   checks; screening workspace state is task-local through a context variable.
   The root approval broker presents attached answerers one at a time in park
   order, labels child requests and withdraws settled asks; queued time counts
   toward expiry. Fan-out worker asks use the candidate ID; in-order integration
   asks retain the parent identity. Requester identity and its effective ceiling
   are digest-bound, and an allow rechecks both root and requester ceilings. The shared root
   `SpendGate` and `DelegationBudget` remain unchanged.
   Integration binds a retained binary patch, base snapshot/HEAD/index and
   typed-output provenance by SHA-256. The existing confined integration checker
   checks the exact candidate tree before destination revalidation and checked
   patch application. It never merges, stages or advances parent refs. Dirty
   parent content is captured and preserved. Stale siblings rebase only over
   successful integrations recorded in memory by this same service, with
   unchanged parent HEAD, symbolic ref and index. Changed paths must be disjoint
   by exact spelling, NFC/casefold and directory ancestry. The combined tree must
   introduce no ambiguous normalized spellings of files or directory prefixes,
   including collisions with unchanged parent paths. Git metadata basenames are
   excluded after NFC/casefold normalization; symlinks and gitlinks refuse.
   Candidate preimages remain identical by disjointness, and a
   scratch parent index proves the rebuilt tree and patch paths. Checks run on
   that combined tree, then apply revalidates against the captured current
   snapshot. Outside drift, overlap and restarts stay closed; there is no content
   merge. After integration is recorded, a best-effort parent capture must match
   the checked tree before a new lineage edge is recorded. Capture failure or
   mismatch adds no edge and does not change the completed integration state.
   This does not isolate publication from concurrent external writers.
   Rebase never changes the worker repository or candidate provenance.
   Receipts and `editing_worker` events record admission through integration or
   refusal, with `rebase` checked-tree/path evidence or a stale refusal's `rebase.reason`.
   Capacity-full admission is a settled refusal only when real capacity and
   lease store reads and workspace absence prove ownership was never acquired.
   Its receipt records the repository as removed for pruning on a later cleanup
   run; ambiguous acquisition still quarantines ownership. Quarantine clears
   completed-removal markers, and pruning skips uncertain receipts even if an
   older receipt still claims removal.
   Active-child cancellation and uncertain child cleanup retain the repository,
   lease and capacity and block further editing dispatch. The editing service
   closes its child environment's optional services on interrupted exits as well
   as normal returns, waiting through repeated cancellation before unwinding.
   Every close failure records `environment_close: failed` on the receipt and
   event without exception details. Cancellation during close takes precedence
   over an earlier child exception and retains any close-failure cause.
   This does not prove descendant settlement or release quarantined ownership.
   Cancelled integration
   settles its checker and retains an uncertain candidate. Durable receipts
   prevent a fresh service from bypassing retained uncertainty for that parent.
   Local worker receipts also bind parent ownership, repository identity and
   child settlement for bounded inventory and conservative recovery through
   `workspace/editing_workers.py`. Admission validates the source before any
   worker directory exists, stages under a non-`worker-` name, writes the
   admission receipt, and publishes by atomic rename, so every `worker-*` entry
   carries a receipt. Inventory's 128-entry bound counts only entries that can
   belong to the inspected session; valid receipts of other sessions do not
   make it unknown. Discovery work scales with the shared store. Receipt-less
   empty directories and unpublished admission metadata are reported as
   removable orphans; unknown non-empty leftovers remain retained. Settled
   integrated or unchanged terminal repositories retire automatically. Content proof runs before the global
   lease/capacity locks; those locks cover only the released recheck, intent
   write and atomic repository rename, and deletion runs after they are
   dropped. Receipts and patches for retained workers remain; a later cleanup
   run prunes fully retired receipt directories. Session ownership views expose
   uncertainty without executing Git or repairing it.
   Operator orphan discard requires positive lease/capacity release evidence
   and waives only the content check. Unknown descendants, absent records and
   incomplete legacy receipts remain retained. This supports local native
   execution only, with no restart integration or parallel latency claim;
   ordinary subagents and read-only parallel flows keep their existing paths.
   Native sequential and parallel flow activation consumes the role’s admitted
   immutable AgentSpec through the shared role source selector, retaining source
   identity across named definition changes and snapshot workspace execution.
   Existing flow lease, no-edits, model and completion owners remain in control.
   `flows/service.py::FlowExecutionService` provides shared asynchronous
   `run(name, task, workspace, checks=...)`, `run_prepared(...)`, and
   `resume(flow_session)` orchestration. It
   resolves the effective flow and missing-role preflight, then delegates to
   `FlowRunner`; the CLI renders the returned outcome and recorded review/state
   evidence, and `sdk/flows.py::Flows` returns it as typed results. Both resolve,
   list and show flow sessions through `flows/lookup.py`. Lease ownership, typed artifacts and recovery stay in the engine.
   Quota recovery is an opt-in operator service around this same flow owner,
   never a second execution engine. `flows/quota_recovery.py` captures
   configuration/source facts at admission, checkpoints receipts, review-loop
   state and workspace content at settled boundaries under the flow's retained
   lease, and enrolls only future sequential CLI flows with eligible Codex or
   Claude steps (only Codex has an account limit read; a Claude-only flow is
   never probed). The hourly `runtime/recovery_schedule.py` wrapper (user cron by
   default, or an opt-in macOS LaunchAgent) invokes
   `-m garuda.interfaces.main recovery tick` outside any workspace, using the
   absolute current interpreter path without resolving away a virtualenv
   entrypoint. One tick can reserve and dispatch at most one continuation
   through `FlowExecutionService.resume`. Existing
   workspace, capacity, role, lease, review-budget, receipt and operation-owner
   guards remain authoritative. Completed steps are not replayed, a pending
   reviewer does not rerun its completed coder, and continuation supplies saved
   flow/workspace context rather than claiming restoration of hidden model state.
   A lost dispatch owner is `uncertain`, never replay authority.
   Checked CLI flows are never enrolled. A checked Claude limit stop is the
   resumable checked stop `flow.quota_wait`; `flows/checked_quota.py` lets the
   `flow run --check` (or `flow resume`) process wait for the reported reset
   and then continue through the same checked resume path, under the original
   checks, without a second execution engine. A flow with `infra_wait: true`
   (#1051) stops a step that failed on a network, provider or harness-crash
   error with the resumable `flow.infra_wait`; `flows/infra_wait.py` bounds the
   wait from the step's receipts and the same CLI/SDK process waits and resumes
   (checked or not), without counting the attempt against `retries`.

   Scheduler installation is established by reading back the exact managed
   cron entry for the selected private root and checking its owner-only regular
   executable wrapper. Marker presence alone is insufficient. Enablement is
   published only after that check; disablement precedes verified cron removal.
   Status reports persisted `enabled` separately from observed `installed` and
   supplies a `reason` when installation is missing or mismatched. These local
   checks do not execute the wrapper or probe provider quota.

   `recovery enable --backend launchd` installs a root-derived label under
   `~/Library/LaunchAgents` with an owner-only `0600` plist. It uses the same
   private wrapper, interpreter and Codex binding. Exact plist bytes, private
   wrapper content and launchctl's loaded identity/state must read back before
   enablement. Launchctl operations use the current user's GUI domain, never
   the system domain. Disable publishes disabled first, unloads only that exact
   label, verifies absence and removes only its matching plist. Ambiguous OS
   errors and unrecognized launchctl diagnostics fail closed; unavailable job
   counts remain unknown. Switching backends requires verified prior removal.
   Off macOS the launchd backend is refused before it is saved, and a saved
   launchd backend there counts as nothing loaded, so disable resets it to cron.
   No wake, login/reboot catch-up or runtime-success guarantee follows from
   installation; recorded tick health remains the evidence of execution.

   Runtime health is recorded separately from installation. Each tick writes a
   bounded `tick-health.json` in the private recovery root: a `last_attempt`
   (tick id, start time, owner) before any work, then its own `last_result`
   with an outcome of `disabled`, `zero-pending`, `probe-unavailable`,
   `quota-waiting`, `dispatch-in-progress`, `dispatched`, `attention` or
   `failed`, a redacted reason and the pending count. A dispatch is credited
   (`last_dispatch`) only to the tick whose own claim the flow service advanced
   to running; a tick that lost the claim reports the other owner. Status reads
   this file and derives `running` or `uncertain` for an attempt without its own
   result. A flow left blocked or uncertain keeps later ticks at `attention`.
   Health is evidence, never dispatch authority: account, version, workspace,
   receipt and exclusive-claim gates still decide every dispatch, and an
   unreadable health file neither stops a tick (it reports `health_error`) nor
   hides status (`tick_health.state` is `unknown`).

   Recovery records and version-1 scheduler settings live in a strict private
   user store. `GARUDA_RECOVERY_ROOT` selects a custom store consistently for
   flow enrollment and controls; a CLI `--root` selects only that control
   invocation, while the installed wrapper preserves the environment override
   and passes its absolute root explicitly. Automatic dispatch requires fresh
   evidence from the proved official Codex interface for the exact enrolled
   version and account, with every reported window below exhaustion; changed
   authentication, configuration, source, workspace, receipt or ownership
   evidence fails closed. Schedule disablement prevents
   future automatic dispatch but does not signal running work. Status, flow
   show, and the web flow detail project persisted state, reason and next-check
   evidence without probing quota or launching a continuation.
   Missing or temporarily unavailable quota evidence is not permanent authority
   failure: the record stays `waiting-for-quota` with a future check. Admission
   probes again after the durable dispatch claim; a quota race takes the typed
   wait transition and returns the same record to waiting without running the
   step. Changed account/version, configuration/source identity, workspace,
   receipts, or ownership instead blocks. Shared session cancellation revokes a
   pending recovery record through the same store; it cannot cancel a claimed or
   running continuation. When recovery is enabled, owned/check-protected,
   dashboard-owned, and parallel flow owners publish `unsupported` status rather
   than silently omitting recovery state.
   The facade accepts public `flow run --check` selections: it freezes the effective
   configured and explicit checks with their parsed source identities before
   admission. The `build-review` starter automatically selects authorized configured checks;
    planning starters do not. The engine revalidates those sources under the
    retained lease before any step and owns the check phase.
    New flows acquire the engine's workspace lease before creating their parent
    session and refuse every pre-existing parent ID, including an incomplete
    directory without metadata. Admission checks configured confinement images
    for statically resolved ACP steps that need confinement. Launch still proves
    confinement on the step's workspace. If that proof is refused, the engine
    settles the step intent and records a stopped flow.
    The private launch-intent store reserves one
    operation identity under a strict cross-process lock; the dashboard gateway
    described below is the only component that may turn that intent into a run.
    `core/acceptance_runner.py` accepts already-frozen
   authorized checks and a candidate/evidence context from a retained parent
   lease owner. A dedicated Linux subreaper owns each check and each fixed
   filesystem/probe helper. Authorization is durable before command delivery;
   terminal receipts require actual descendant closure. Lost publication or
   cleanup evidence stops the parent's heartbeat and retains quarantine.
   For a `mode: docker` check the same Linux owner supervises the `docker run`
   client, and Garuda removes the container; check execution on macOS remains
   unavailable at this boundary;
   synchronous acceptance APIs retain their existing behavior. A private flow
   evidence store can now retain full parent-baseline deltas at supplied settled
   attempt boundaries, including paths later restored and both rename paths.
   Its manifest reader checks every referenced segment. A check-enabled flow
   reconciles step intents and boundary commitments, then writes
   a candidate-bound check phase with original source identities and a
   verification commit before strict parent metadata publication. A completed
   protected flow can be read back only after the private commit, terminal
   check receipts, and published parent receipt metadata reconcile. A settled
   CLI step failure, missing output, or confinement refusal before phase intent
   can resume under a new mutating lease. The engine binds the saved command
   selection to the original check request, verifies source bytes, workspace
   identity and candidate, and reuses the original baseline and settled attempt
   boundaries. The cumulative manifest includes settled failed attempts. Once
   a phase intent exists, resume only classifies records. Uncertain or incomplete
   publication is a typed refusal. Linux host checks can publish user-visible
   flow verification.
   Unsupported supervisors refuse check-enabled admission as unavailable without
   running a step or check command.
   The internal owned role service (#330) reuses that Linux
   process owner around the actual native or ACP facade. The parent retains its
   issued capability and capacity through ECHILD; child release is logical only.
   Frozen role values and an actual-PID-bound private control channel avoid
   constructing authority from copied lease records. Owned ACP read-only or
   no-edits roles run in a Docker container whose lifetime `DockerRoleOwner`
   owns alongside the supervised process tree. Preparation refuses with
   `workspace.readonly_unenforced` when no confinement image is configured.
   After the ordinary or owned confinement proof, the readonly ACP launch
   enables audited, one-time approvals for execute, read, search and fetch.
   The container mount enforces workspace protection, and the harness keeps
   its selected mode.
   Container absence must be proved before workspace/capacity release; ambiguous
   cleanup retains quarantine. Closure evidence feeds the cumulative flow
   manifest and final check eligibility decision.
   Starter task-file digests are validated under the parent lease before the
   first step. Configuration digests remain bound through role preparation,
   closure and acceptance checks; task files may change during the work and
   remain available to later steps. A file read as configuration keeps that
   immutable requirement even when it is also named as a task source.
   Review independence uses the terminal attempt's recorded reviewer plan,
   including its selected fallback; missing reviewer identity refuses approval.
   The selected reviewer is checked before its prompt is dispatched, then
   checked again against the completed receipt and consulted identities.
   Post-execution configuration drift rejects the result without undoing proved
   child closure: capacity and workspace ownership release once the process and
   any separately owned containers are closed. Unproved cleanup still quarantines.
   A flow without effective checks skips the bounded check request entirely.
   The shared SessionStore now supports an opt-in strict publication policy.
   Its external registry and durable metadata head prevent local marker loss
   or metadata replacement from downgrading a protected flow to legacy writes;
   every writer uses the same `meta.json.lock`. Check-enabled flows use this
   policy through terminal verification publication and read-back reconciliation.
   Dashboard-owned flows use the same policy from their operation binding through
   terminal publication, so every child and final writer must retain the admitted
   parent identity.
   `scenarios/compile.py` compiles installed starter data into bounded labelled
   tasks and exact existing CLI commands. It resolves effective flows and
   configured role plans through the non-executing catalog; it never calls
   Setup discovery or performs admission. File sources are contained references
   with digests, not pasted documents. Session sources reuse the existing tag
   authorization with read-only project-ID lookup and bounded brief rendering;
   unavailable identity evidence refuses without allocating a key or probing Git.
   `scenarios/handoff.py` resolves an explicitly selected `FLOW:STEP:ATTEMPT`
   in the same project through existing tag authorization. It validates the
   sequential producer's receipt, journal ordering, completed child linkage and
   exactly one versioned plan via the existing artifact loader. The full redacted
   plan and recorded source-approved fields are escaped into task data; later
   feedback cannot discard earlier constraints by replacing a current field.
   Missing legacy constraints require explicit text. The compiler's digest covers
   the source artifact, recorded inputs and exact delivered envelope; it must be
   called again at execution, never replaced with a cached task.
   `StarterService.start` recompiles and checks the digest/readiness before
   delegating to `FlowExecutionService` or `agents/requests.py`. The role bridge
   shares the existing parser and `interfaces/role_execution.py` setup sequence,
   preserving native/ACP, queue, worktree, no-edits and acceptance owners.
   Authoritative root/child sessions retain starter inputs/source digests.
   `starter result` extends the shared read model with bounded selected-record
   coverage and historical artifact validation, without active-process or Git
   probes. Missing evidence remains unknown; review never becomes verification.
   A flow's output points at its artifacts instead of claiming a stored summary.
   Work can continue only through an explicit validated launch command.
   `scenarios/service.py` projects starter readiness from that same static
   resolution, using `setup_view.configuration` and the existing review predicate.
   It discloses unprobed runtime facts, visible user-authored waivers, and the
   single-harness Build and check remedy through the existing role-run mechanism.
   It does not call the full Setup view, which performs discovery probes.
   The dashboard's `interfaces/web/scenarios.py` is a transport over these same
   catalog/compiler/service/read-model owners. Library, detail, POST preview and
   result reads remain pure.
   Requests select an installed starter and bounded fields, with an operator's
   workspace index; token, Host, Origin, body limits and source authorization
   remain enforced. The allowlist exists in read-only contexts without activating
   `LiveRuns`. On Linux, a write-mode dashboard constructs one loop-owned
   `FlowStartGateway`. It returns a server-authority envelope with flow previews,
   durably reserves one UUIDv4 operation before dispatch, recompiles and validates
   every captured source plus the authority ceiling, and enters the existing flow
   engine through `run_prepared`. Duplicate HTTP requests project the same intent;
   a restart or ambiguous interruption never replays it. Operation status points
   at the authoritative flow session for progress and approvals, while shutdown
   stops admission and drains owned work before shared live services close.
   Run-kind plans enter `agents/role_runs.py::RoleRunService.run_prepared`, which
   executes one owned parent with exactly one role step through the same engine
   path (`FlowExecutionService._run_owned`): the child gets the exact task through
   the owned native/ACP role executor, never `LiveChat`. Run parents select
   worktree/auto isolation before leasing, keep source and execution identities
   separate, and pass parent-owned workspace metadata to the child. Unchecked
   native asks use issued read-only lifetime ownership; acceptance snapshots
   remain mutating-only. Read-only ACP uses parent-owned Docker containers with
   private pre-launch resource intents and verified absence receipts. Worker
   exit alone cannot release daemon resources. Fallback candidates are frozen
   with compiler source facts and checked against the ceiling; supervised status
   probes close before selection is published and passed to the child, avoiding
   a second discovery at startup. Background run starts bind a v2 intent to the
   existing queue and reserve the same parent session before enqueue. The detached
   worker revalidates the frozen plan/sources after waiting, adopts its genuine
   queue ticket and executes that owned parent. `runtime/queue_capacity.py` lends
   the activated slot to one issued role child without a second admission;
   the queue coordinator releases only after child and parent closure. Fallbacks
   to another harness obtain that harness's separate capacity. Worker/session/
   queue evidence projects progress independently of the dashboard server; v2
   intents remain authorization records rather than a second progress store.
   Background requests use the durable session approval channel and the existing
   identity-checked Stop. Server shutdown does not cancel the detached worker.
   Unsupported hosts and read-only dashboards expose no Start capability. Starters forms retain exact copy commands and selected historical
   evidence; the gateway creates no second queue, progress store, cross-project
   grant or verification owner.
   Read-only ACP roles also require a configured confinement image and a Docker
   executable in static readiness; launch still performs the existing Docker
   preflight and never substitutes host no-edits for confinement.
   `scenarios/examples.py` copies installed reconnect project resources into an
   exclusively new user-selected directory and initializes local Git without
   inheriting repository-directed environment or global Git hooks/config.
   Native consult quiescence normalizes ordinary synchronous/asynchronous
   failures to a typed snapshot refusal before capture; existing predispatch
   settlement refunds admission and releases that reservation. Typed refusals,
   cancellation and unknown-live-child retention keep their existing owners.
   Asynchronous quiescence shares child deadline/cancellation supervision and
   bounded reap grace. Expiration refuses capture and dispatch; a callback that
   cannot be confirmed stopped retains admission and capacity in quarantine.
   Synchronous preparation is checked between phases, not physically interrupted.
   Native consult receipts count structured permission refusals and explicit
   file-access denial results, not error prose. Tool results persist only the
   denial boolean from metadata, and denied file accesses bypass memo storage
   so each attempt retains its own evidence. ACP consult receipts count persisted
   broker `deny` outcomes; child failure or answer prose alone never counts.
   Native and confined ACP children borrow the already issued admission capacity through
   `runtime/capacity_loan.py`, using their planned child id. The workspace guard
   validates that live owner/store/epoch and takes only the snapshot lease.
   A durable loan marker remains until the issuing owner publishes the receipt
   and releases admission; foreign/forked callers and fresh stores cannot drop
   it. Unknown borrower cleanup quarantines the root and retains the slot.
5. **Tools** — `tools/` registered through `tools/registry.py` and assembled by
   `build_toolkit`. Every tool takes a `ToolContext` and returns a `ToolResult`.
   `web_fetch` (`tools/web.py`) connects only through the vetted opener: the
   pre-flight SSRF check, every redirect re-vetted, every connect pinned to the
   address it vetted. Its provenance is read off the response actually
   delivered: requested and final URL (userinfo removed, length bounded),
   status, declared content type, charset with its source (byte-order mark,
   header, HTML `<meta>`, or UTF-8 default; an unsupported declaration falls
   back and is named), lossy decoding, retrieval time, `Last-Modified` or
   `None`, received body bytes and SHA-256, and completeness. Dates that overflow
   during UTC conversion stay unknown. Decoded surrogates are replaced and marked
   lossy. HTML charset hints require a `charset` attribute or a `content-type`
   http-equiv declaration; meta-declared UTF-16/32 selects UTF-8. A body past the
   raw read limit or shorter than its `Content-Length` is `partial` with an
   in-text marker and an unknown omitted size; a `max_bytes` cut is `partial`
   with an exact omitted count. The same facts reach the artifact read model
   as the result's `artifact_source` (identity = final URL). `web_search`
   uses exactly one provider (SerpAPI with a key, else DuckDuckGo) and reports
   an outage as unavailable rather than blending in the other.

   Page sections use zero-based, half-open character ranges into the rendered
   body, before output markers or the source header. Each heading starts a flat
   section; introductory text gets an untitled section. At most 128 sections
   and 300 title characters per section are indexed; omitted sections and
   clipped titles are counted/flagged without dropping body text. Returned and
   omitted characters are recorded per section. The final section's end and
   omitted size stay unknown when the source body is incomplete. Redirect
   provenance records every vetted source URL/status and the terminal response,
   capped at five redirects; the existing domain, SSRF, and pinned-connect
   checks still apply to every hop.

   `retain: true` opts into `tools/web_store.py`'s session-keyed, process-local
   LRU. The content-addressed reference binds the rendered body and its source
   record, including retrieval time. Limits are 64 entries / 16 MB globally,
   16 entries / 8 MB per session, and 5 MB per snapshot (UTF-8 body plus JSON
   provenance bytes). Oversized snapshots are reported unavailable. Evictions
   are recorded with at most 128 tombstones; older misses remain unknown.
   `web_fetch(ref=..., section=..., offset=...)` pages the stored extraction
   and recalculates delivery evidence without refetching. The visible header
   lists up to 16 section titles/ranges; reference reads accept `sections_from`
   (default zero) to page that inventory independently of the body selection,
   with a visible next cursor until all indexed sections are discoverable.
   The current domain allowlist must still admit every recorded URL. Unknown redirect evidence or
   clipped URLs refuse allowlist admission. References expire on eviction or
   process exit and are unavailable in another session. Dashboard grounding
   uses `_fetch_page` and the shared header renderer, preserving its `Source`
   return type with additive `web_source` metadata. No workspace execution or
   new interpreter dependency is involved.

   MCP servers start behind one bounded barrier in `build_toolkit`, before the
   agent is created: a `required` server that is not ready refuses the run, and
   optional failures stay visible in `McpClientManager.server_states()`. One
   owner task per server holds its connection until `close()`, so late startup
   or a reconnect cannot outlive teardown. Only a stdio process exit is treated
   as a proved loss and relaunched (bounded per run, same unchanged and still-trusted
   entry); in-flight calls fail rather than replay, and the admitted tool list,
   effects and trust never widen.
   The global MCP entry can opt into `context_access: [resources, prompts]`.
   This adds a read-only `mcp__<server>__context` tool through the same toolkit,
   effect provenance and lazy dispatch; project entries cannot grant it or
   inherit it when overriding a global entry. Lists and text retrieval use
   the existing owner's current session, check its advertised capabilities,
   and refuse immediately while not ready. Reads accept only exact identifiers
   in the first bounded listing page; URIs are sent to the MCP session, never
   fetched or opened by Garuda. Results carry server, connection and calling
   session provenance in a bounded untrusted-data envelope, with source facts
   for the existing artifact capture owner. No resource or prompt text enters
   the system prompt. Templates, subscriptions, pagination and binary delivery
   remain unsupported.


   The opt-in `python_codemod` keeps immutable, versioned previews in that context;
   only declarative host-parsed import renames are admitted. Environment reads
   are byte-bounded. Apply uses current per-path permissions and source digests,
   verifies writes and attempts restoration on failure; restoration uncertainty
   is explicit and no cross-file isolation or crash transaction is claimed.

   Optional Python DAP tools require explicit names (`tools.add`); neither the
   default toolkit nor tool presets enable them. Launch is mutating and enters
   the ordinary bash command/path permission screen with a derived Python argv.
   Stepping/continue and variable rendering are mutating; basic inspection
   exposes bounded observations with session identity and stop-scoped handles.
   Debugpy can invoke Python `repr` while rendering values, so variables require
   separate `debug_variables` authority. Inspection is not an execution isolation
   boundary. Arbitrary object expansion, explicit getters, evaluate, attach,
   writes, memory and raw requests refuse. Only local workspaces are supported;
   tools unwrap the loop's health monitor before checking the exact backend.
   Adapter reply/stop timeouts retain sessions with running or unknown state;
   a launch stop timeout includes the debug session identity for later inspection
   or disconnect. Cancellation and the tool's run deadline reap the agent's
   owned debug sessions.
   The local environment owns adapter launch and a private POSIX session spanning
   debugpy's process groups. Cleanup kills and observes live session membership;
   inability to verify retains “cleanup unproved” and quarantines the lease.
   Descendants that detach into another POSIX session remain outside this cleanup
   guardrail. Debug evidence never substitutes for independent acceptance checks.
6. **Context** — `context/manager.py` holds the conversation; `shaper.py` caps
   output, `condenser.py` compacts when the window fills, `summarizer.py` produces
   the summaries. Compacted history is archived to session buffers
   (`core/buffer.py`), not destroyed. The window comes from the agent definition
   or, unset, from the model's metadata (`window.py`); the prune and summarize
   thresholds are fractions of it. `prepare_run` leaves out built-in tools the
   posture cannot use (`contract` without the acceptance contract, the
   `buffer_*` readers without a buffer), so their schemas are not sent on every
   call; subagents still delegate from the full set.
   New buffer captures become discoverable only after a complete UTF-8 write
   and atomic replacement; interrupted staging files stay out of discovery.
   Publication validates and holds no-follow descriptors for the selected session,
   payload and record directories before replacing either member. Payload/record
   backups and rollback use those same descriptors; changed directory bindings
   refuse publication without following a replacement link. Resume copies use
   this destination boundary too. Failed restoration retains the original backup
   for reconciliation and never returns an available capture.
   The payload owner then publishes a versioned descriptor in the session's
   sibling `buffer-records/` directory. It records the producer and storage
   sessions, source kind, media type, recorded size and SHA-256, redaction,
   completeness, omitted source bytes and the existing 14-day best-effort
   retention policy. Because descriptors are outside `buffers/`, retention can
   mark a known reference unavailable before removing its payload. Missing,
   same-size changed and symlinked payloads are never rendered as available.
   A symlinked, nonregular or unstable capture-record path refuses the affected
   payload; an unsafe record cannot be downgraded to an absent legacy sidecar.
   Every candidate payload's exact sibling record is checked through the shared
   bounded reader even when directory discovery clips. An incomplete check keeps
   availability unknown, and discovered commitments cannot become observed legacy
   digests. These checks spend the existing source allowance.
   Retained and stored known commitments are reconciled before replacement:
   disagreement in identity, producer or size/digest leaves the retained reference
   unavailable with failed integrity. Authorized resume refuses conflicting
   present sidecars instead of accepting their replacement commitments.
   Skipped payload verification preserves owner-confirmed retention pruning;
   an exhausted allowance does not erase that known unavailability.
   Legacy `.txt` files remain readable with observed size/digest and explicitly
   unknown historical completeness and producer provenance.
   Validated version-1 typed child references retain their recorded size/digest
   even without nested artifact metadata. The shared child adapter supplies those
   commitments to inspection and authorized resume; unrecorded capture, omission,
   redaction and retention facts stay unknown. Changed bytes cannot replace an
   original commitment with a newly observed digest.
   `core/artifact_read_model.py` is the bounded read-only projection over these
   owner records and validated flow artifacts (128 references, 64 KiB metadata,
   4 MiB verification shared by summary, inline, buffer and flow owners).
   Malformed flow/step declarations leave flow coverage unknown without hiding
   independently retained buffers, summaries or failure causes.
   CLI/API flow detail uses the same declaration validator and reports that
   coverage separately from receipt evidence. Invalid summary runtime identities
   are withheld locally with field coverage; independent owners still adapt.
   Inline child-envelope checks reserve their serialized payload bytes through
   the existing child validator before hashing, including rejected digests and
   repeated message/event copies.
   Compatible records preserve known producer, size and digest commitments when
   another record has unknown fields. Retained deduplication and buffer adaptation
   merge these facts before verification. Authorized resume restores the merged
   commitments into compatible destination sidecars so ordinary reads retain
   their checks; inspection never rewrites a source sidecar.
   Standalone projection reads share an 8 MiB source allowance; callers with an existing
   allowance lend that same reader. Metadata and failed reads consume it too.
   The bounded reader remembers the authorized store/session directory identities.
   Projection holds their no-follow descriptors across discovery and payload reads;
   each access and final return rechecks the path bindings. Replacing either regular
   directory refuses before replacement payload bytes can be read, including when
   the caller has already cached metadata. Scoped descriptors close on every exit.
   Inline availability is checked against retained transcript content; another
   storage owner cannot be attested by a transcript metadata claim. Failed
   compaction publications retain unavailable capture records on surviving
   messages; hooks preserve independent capture facts and unknown rendering loss.
   Typed child envelopes are snapshotted before post-tool hooks in both delivery
   paths. Hooks may render summaries within the existing budget; changing the
   validated output, delivery, schema or producer identity refuses delivery.
   Canonical-content checks remain independent, and hooks cannot mint capture
   facts where the byte owner supplied none.
   Failed source captures, including missing background logs, remain failed and
   unavailable through ordinary delivery regardless of buffering policy.
   Background capture monitors drain inherited stdout to EOF, wait for their
   command, and atomically publish a completion receipt. Polling requires a valid
   receipt and a gone process group before claiming complete capture or dropping
   the task; absent receipts or unknown settlement remain incomplete. This is
   capture-channel evidence, not process confinement.
   The receipt binds the log's identity, size, timestamps and SHA-256. Local and
   portable launches create private logs through no-follow directory descriptors.
   Both retain the directory/file device and inode identities captured at open;
   polling validates them before reading any bytes, including before an EOF receipt
   exists. Unbound legacy task records cannot supply launch authority by restatting
   whatever currently occupies the path.
   Polling reads a bounded tail from one stable regular-file descriptor, validates
   the settled commitment, and refuses unsafe or replaced logs before retiring
   the task. Receipt metadata is bounded to 1 KiB; tail reads retain their
   20,000-byte ceiling.
   Pruning with buffering disabled preserves validated capture facts on the
   surviving message. Discarded inline payloads become unavailable with unknown
   integrity and cumulative view loss; they are not relabelled as corrupt.
   Valid inline/failed owners take precedence over buffer-looking payload text.
   Verified character frames and receipt-error bypasses also retain an inline
   capture contract while keeping their exact content and delivery byte ceiling;
   literal buffer references inside those observations grant no parent-buffer access.
   Both delivery paths snapshot their content, status and full contracts before
   hooks. Changed bytes, offsets, hashes or contracts refuse with bounded feedback,
   including when a hook recomputes a hash; the live ceiling is checked afterward.
   Delivery also annotates previously unannotated runner-generated errors before
   post-tool hooks and persistence. Lookup/argument/exception feedback stays inline
   and within its live error budget; unavailable earlier capture/loss facts remain
   unknown. Existing valid capture contracts keep their owners.
   The same feedback owner serves permission/hook/dispatch refusals and native
   argument-parse feedback before their tool messages enter the context.
   Unconfirmed buffer bindings downgrade availability and the rendered retrieval
   claim without erasing validated historical completeness or omission counts.
   Pruning publishes unverified buffer-reference claims and metadata even when
   identities match; it does not read buffer payloads merely to shorten a message.
   Typed child pruning removes prose through the existing handoff renderer while
   retaining its canonical envelope within the original delivery byte limit, so
   native resume keeps its canonical/parent/producer/nonce/digest checks.
   Brief handoffs and collection grants share capture-owner-aware reference
   discovery. Known inline, failed, malformed child and foreign-session captures
   cannot turn literal buffer-looking text into access. Typed child references
   retain their existing owner validation; only legacy observations with no capture
   contract use text-based compatibility discovery. Rejected and null descriptors
   grant no buffers. Collection still checks the
   selected buffer owner before exposing a reference.
   Archive completeness also accounts for shortened argument renderings,
   previously pruned arguments and omitted images; unknown omission counts stay
   unknown even when the retained tool observations were complete.
   The shared retained-capture reader treats missing inheritance on a resumed
   source as unknown discovery, so subsequent resumes cannot drop that gap or
   expose migrated legacy bytes without retained commitments.
   Commitment lookup pairs each canonical payload basename with its exact sibling
   record, then validates the original reference mapping; it never rehashes an
   already sanitized stem.
   Native resume resolves and authorizes selected metadata through the retained
   no-follow reader before workspace selection and lease acquisition. Existing
   project/name owners retain reference semantics; scoped selection checks the
   selected metadata identity/project, and exhausted selection budgets refuse.
   Workspace selection uses that same reader and resolved id. Early workspace,
   runtime, capacity or lease refusal closes the source scope.
   Native resume retains a scoped source/store directory binding from selection
   through recovery, replay, discovery and copying. Recovery metadata, trail and
   checkpoint reads use the retained reader, while signals and metadata mutations
   keep their existing owners. Cancellation waits for the recovery worker to settle
   before closing source descriptors or releasing the workspace lease.
   `core/session_artifact_resume.py` passes
   that binding through the buffer owner's source-directory protocol; copying
   cannot reopen a replacement source after discovery. Changed regular directory
   bindings refuse before replacement payload reads. Descriptors close after
   inheritance or on startup failure, while the workspace lease still releases.
   The buffer owner
   streams regular payloads and validated records without following links,
   bounding each payload copy by its observed size plus one growth-check byte
   and retaining the final stability check. Growth or truncation prevents
   publication. Copied owner-confirmed pruning takes precedence over older retained
   message/event availability. Exact sibling reconciliation after a clipped scan also
   preserves pruning before verification limits; unconfirmed loss stays unknown
   when unverified. Copies rebind storage identity while preserving producer lineage
   and recorded commitments. Validated commitments retained only in messages/events also
   restore missing retrieval sidecars; changed payloads cannot fall back to
   unchecked legacy reads. Corrupt bytes remain corrupt; malformed or symlinked migration
   inputs refuse startup. SessionStore publishes a bounded version-1
   `artifact-inheritance.json` (128 references, 64 KiB) so failed/pruned facts
   retained only in events survive without payloads. Its source id grants no read
   authority, and clipped inheritance stays unknown. Incomplete commitment
   discovery requires recorded size/digest commitments for every copied payload;
   unchecked legacy fallbacks refuse startup. Saved transcript replay uses the
   shared no-follow regular-file snapshot reader, bounded by the observed file
   size rather than a new fixed replay limit. Public projections retain their
   existing source ceilings. Typed child handoffs retain
   failed publication as a bounded unavailable capture attempt with unknown
   payload size/digest, including legacy envelopes without capture metadata and
   event-only inheritance. Live delivery and inspection share the child adapter;
   its stable evidence identity is not a payload reference. Handoffs retain
   producer/nonce and canonical-content checks while their authorized parent
   storage binding is updated. The original session is not rewritten.
   Diagnostic metadata withholds unsafe identities with per-field coverage; its
   payload redaction state remains separate. Long provider keys retain their
   supported lookup while metadata uses the existing canonical payload key.
   Session CLI/API/dashboard reads,
   failure evidence and typed child handoffs consume that descriptor. A selected
   session/project remains the authority: ids, paths and digests grant no read.
   Flow execution still delegates bytes to `flows/artifacts.py`, whose corruption
   and workspace-staleness checks refuse the input rather than annotate it.
   `buffer_slice` retains its line-range API and also supports bounded exact
   character ranges with continuation offsets, so a referenced one-line JSON
   value can be reconstructed without line rendering changing its contents.
   Supplying `child_result_reference` makes that ordinary tool path verify the
   parent/producer/buffer binding, byte count, digest and canonical JSON from
   the same read snapshot. Buffer-id-only retrieval remains the legacy path.
   This publication contract does not establish power-loss durability or turn
   a retention duration into a retrievability guarantee.
7. **Completion gate** — `task_complete` does not end a run by itself.
   `core/verifier.py` decides, consulting `core/evidence.py`,
   `core/contract.py`, and `core/side_effects.py` per the mode's gates. A
   rejection returns to the loop with what was not shown. The judge excludes
   fork-inherited messages from conversation evidence; historical checks never
   verify the new candidate. Commands run by the gate observe the current environment.
   A summary claiming a named file was written is refused, before any verification
   command runs, when the file does not exist and neither the session's event log
   (`completion.session_writes`) nor the workspace delta shows it being written
   (#1220); it is an unexamined rejection.
   Refusals that never judge the commands use `record_unexamined_rejection`:
   unresolved acceptance criteria, invalid summaries, unavailable workspace baselines,
   policy denials, raised `answer_check` hooks, and unreachable or unparseable LLM
   verdicts. These still reject and count the attempt, but permit the same commands
   on a later attempt, even when they already ran. Failed checks and explicit judge
   `REJECTED` verdicts record the command set and require new evidence.
8. **Record** — `core/events.py` appends an event log; `core/sessions.py`
   persists `meta.json` / `messages.json` / `events.jsonl` so a killed run is
   resumable. `observability/tracing.py` emits spans.

`garuda sessions fork-preview` uses the context-fork preparation owner and
bounded selected-source reader to validate a checkpoint and recheck its digests
without launching execution. Metadata selection, snapshot preparation and final
revalidation share one 8 MiB read allowance; oversize or aggregate exhaustion
refuses without validating a partial source. The plan retains the bounded-read
policy for its recheck, while native execution keeps full-checkpoint reads.
The shared list owner refuses non-string timestamps before sorting `latest`;
absent legacy timestamps retain empty-string ordering.
Its metadata explicitly leaves admission and artifact inheritance unchecked.
Preview does not build resumed context or inherit artifacts; either step can
still refuse after ordinary workspace/capacity admission, even if preview succeeds.
Preview selection uses the shared project/name resolver in read-only mode,
loading only an existing identity key and retaining the selected directory
binding. Opt-in `--all-projects` forwards the run's cross-project selection policy.
Preview and resume read name markers through the shared no-follow regular-file
reader with a 256-byte limit. Unsafe markers refuse before ID-prefix fallback;
missing markers still permit that fallback. Text and JSON expose any checkpoint
adjustment reason and the retained message count. Native launch keeps its
allocation policy. The fork
preparation owner validates nested source shapes before deserialization; the CLI
renders identity and record failures as exit-2 refusals.
Retained messages carry `context_fork_inherited` metadata naming the immediate
source session and keeping earlier sources in sorted `source_session_ids` when
forking again, along with any `derived_from` marker and stale evidence.
The marker survives checkpoints and resume,
stays out of provider payloads, and excludes those messages from the completion
judge's evidence with a count and source-session notice. Source bytes and digests
are unchanged. Compaction splits inherited and current inputs into separate
summaries: inherited summaries retain stale source provenance and
`derived_from: compaction_summary`, while current summaries use only untagged
inputs. The judge excludes derived summaries and reports their count. Only
inherited messages dropped by the rebuild are summarized; system, task and
recent-window messages retain their original markers. When only previous
inherited summaries remain, they carry forward unchanged without a model call.
Microcompact maintains separate running notes for each provenance segment.
Current inputs retain a summary header even when the model returns empty text;
an empty current summary is omitted only when there are no current inputs.
Archive pointers attach to a new untagged summary, or are inserted after the
task, and warn how many archived messages were inherited and from which sessions.
Agent-initiated `buffer_grep`/`buffer_slice` reads of archived inherited text
remain fresh observations of historical text; the pointer warns about this limit.

Failure inspection is a separate read boundary. `core/failure_evidence.py`
combines bounded native events, allowlisted ACP causal records, flow receipts,
approval records, review and acceptance summaries through
`core/session_records.py` descriptor reads. The version-1 projection labels
each field `present`, `unavailable`, `clipped`, or `withheld`; it never recovers
missing transcripts or substitutes current runtime/configuration identity.
CLI, JSON-RPC and dashboard session views call this one reader. Inspection does
not construct setup, probe a provider, open a stored workspace reference, run
Git, authorize recovery or launch work. Selected diagnostic capture is an
explicit digest-confirmed write of sanitized session-local evidence, bounded to
eight snapshots and 2 MiB for seven days. Directory scans stop at 64 entries;
capture reconciles abandoned private staging files under the same lock. A sparse
native failed outcome remains separate from an unavailable original explanation.
Partial runtime/workspace references keep per-field coverage, and JSON reads
reject nonfinite numbers, including overflowing exponents.
Flow detail and consult-session discovery share the bounded selected receipt
reader in `core/starter_evidence.py`. Malformed nested references, member/session
identities, receipt containers and statuses skip the affected record while valid
siblings, buffers and causes remain visible. `flow.coverage.receipts` reports
unknown coverage on skipped/unreadable records; journal coverage stays separate
and neither field is an integrity, approval or verification verdict.
One aggregate source-read allowance includes linked children, approvals and
snapshot metadata. The failure reader reserves the observed initial metadata
size plus a growth-detection chunk from that same allowance for its final
metadata recheck. Optional artifact reads can exhaust their remaining share
without discarding retained causes; artifact coverage stays unknown. Changed
or grown metadata still refuses the projection. Capture holds a session-directory lock across preview
revalidation and retention, and publishes through no-follow directory descriptors;
changed session/directory identity refuses publication. Cleanup uncertainty keeps
the original process handle and prepared ownership available for reconciliation.
The legacy support summary also uses bounded no-follow reads and a 1 MiB output
limit. Its summary sources and failure projection each have a 16 MiB aggregate
allowance; unavailable/partial sources retain explicit coverage labels. Lane
projection shares the existing pure builder rather than reopening source files.
Reported identities that are withheld or too large retain those states on disk;
partial names are not published as exact identities. Snapshot coverage checks the
stored preview byte count, digest, format and expiry before counting a capture.
CLI diagnostic reference selection has its own 16 MiB/10,000-entry allowance and
skips symlinked sessions. Exported references are redacted while capture ownership
is bound to an opaque session-reference digest. Confirmation commits that digest,
the selected categories and the exact diagnostic JSON together. The reference
digest includes the actual store and session directory identities, preventing
cross-session/store confirmation when redaction makes two previews identical.

## Orchestrate steps

An `orchestrate` step (`flows/orchestrate.py`, off unless the user sets
`flows.orchestrate`) lets a lead session decide turn by turn which agent does what.
The agents edit, and the workspace still has one writer: every session works in its own
copy, Garuda captures and proves each change, combines the accepted ones in an
integration copy, and applies the result to the workspace once at the end. A copy
separates edits; it is not confinement. `orchestrate_owned.py` runs the same step with
owned workers in checked and dashboard flows, `orchestrate_native.py` holds what a
native-loop session needs, and `orchestrate_review.py` binds the step to a reviewer.

## Flows that start by themselves

`triggers/` starts a flow on a schedule, a GitHub pull request or issue, or a webhook.
Triggers are defined only in the user's own `settings.yaml`; a project file cannot add
one. A source finds events and starts nothing. `dispatch.py` claims each event on disk
before anything launches, applies the limits and starts the flow at most once; an event
whose fate cannot be proved ends `uncertain` and is not started again. `tick.py` runs
every minute from a timer in the user's crontab or LaunchAgents
(`runtime/user_timer.py`, shared with quota recovery). `listener.py` receives webhooks
on a local address only, and `webhooks.py` proves a request before parsing it. The flow
itself runs through `garuda flow run`'s own path, so a trigger grants no permission and
approves nothing.

## Flows drafted from a description

`garuda flow new` asks one of the user's roles, without edits or approvals, for a flow
(`flow_authoring/`). The answer is untrusted text: Garuda takes only one flow and new
roles within the user's harnesses, models and permissions, checks them with the real
loader, shows what each step can do, and writes `garuda.yaml` only after a yes.

## The dashboard

`garuda web` is a set of pages over the read models the CLI uses. The server
(`interfaces/web/`) is the standard library's HTTP server with pure route functions; the
pages (`interfaces/web/static/`) are plain scripts without a build step. The navigation
has five places: Home, Start, Activity, Usage and Connections. A run has one page,
whichever link opened it. A page reads recorded facts and shows an unknown as unknown;
metered cost and the cost a harness reported are never added together. Starting work,
answering an approval, logging in and recovering are separate requests that the server
checks again and refuses on a read-only dashboard.

## Recorded harness sessions

`acp/session_replay.py` replays short, real Claude Code and Codex turns through
`AcpRuntime` with `acp/replay_agent.py` in the harness's place, and compares what Garuda
made of them with a stored result. CI therefore needs no harness, login or model. See
[Session recordings](development/session-recordings.md).

## Where to change what

| Goal | Start here |
|---|---|
| Add a tool | `tools/`, register in `tools/__init__.py`, add to profile YAML |
| Change what a profile can do | `garuda/agents/defaults/*.yaml` |
| Change gate posture | `core/modes.py` (a preset), not the individual booleans |
| Add a config field | `types.py`, then decide whether a mode should own it |
| Support a new environment | implement `workspace/protocol.py`, register in `factory.py` |
| Change eval behavior | `eval/harbor_adapter.py` — note it pins `mode="eval"` on purpose |
| Wire something for every entry point | `agents/setup.py` |
| Change the dashboard | `interfaces/web/` for the routes and reads, `interfaces/web/static/` for the pages ([design](development/dashboard-design.md)) |
| Change what a drafted flow may contain | `flow_authoring/draft.py` |
| Start flows on a new kind of event | one file in `triggers/sources/` ([the interface](MODULES.md#adding-a-source)) |

Setup resolves unsupported definitions for structural field names/provenance
only. It serves fixed diagnostic codes/messages and omits values and prompt
measurements; unsupported definitions are never activated for inspection.

Native role binding retains the immutable AgentSpec it resolved after fallback.
Shared role selection returns that snapshot to CLI execution and consult
narrowing; conflicting explicit agent files refuse before activation. The spec
is runtime-only, excluded from role records/repr. Consult tool ceilings remain.

Standalone CLI runs refuse a non-local workspace kind for a selected ACP role
before dispatch, unless the role's configured pre-start chain supplies a
native entry. Only that chain may change its harness. If the selected harness fails to start, the run reports the failure
and retains the ACP session segment.

Native role admission compares an explicitly selected model id with the
agent’s declared/inherited binding through the trusted global alias table.
Contradictory reasoning model ids or missing aliases refuse before activation;
ordinary model-factory precedence and ACP native-only refusals are unchanged.

ACP role projection reads structural instruction replacement intent from the
shared agent resolver. Explicit/inherited replacement refuses before launch,
regardless of text equality with the native base. Native assembly stays unchanged;
ACP accepts appended instructions only as labelled task context.

The optional language service (`garuda/lsp/`, #381) is wired once in
`agents/setup.py::activate_agent_plan`, so CLI, SDK, web, serve and role
workers share it. Activation reads `language_servers:` from the global settings
file and constructs unstarted servers; nothing launches during setup,
`garuda lsp list` or the tool's `status`. The first `lsp` request starts the
server in the local workspace root (other workspace kinds are refused), and the
run's teardown closes it through `OwnedRunResources`, which takes the place of
the MCP manager only on runs that have a language service. Diagnostics carry
the document version Garuda sent and are labelled current, stale, unversioned
or none. ACP harnesses keep their own tooling; subagents spawned by
`invoke_subagent` build their toolkit without it.

Rename and code-action edits (#382) use two separate tools: `lsp` requests a
read-only preview and `lsp_apply` is mutating. `lsp` survives any profile `tools:`
allowlist; `lsp_apply` is added only when that allowlist is unrestricted or names
a file-writing tool (`write_file`, `edit`, `multi_edit`), so a read-only or
`none` preset never gains it. A preview lists every replacement
with 1-based character ranges, a full-content SHA-256 digest and the exact client
version sent for each file. Initially unopened targets are discovered, read
through the Environment, synced and requested again; a discovery response never
authorizes writes. Explicit server versions must match the request snapshot;
unversioned edits are bound to that snapshot rather than assigned a guessed
server version. Stale server snapshots are refreshed and requested again;
changes to the source or an already observed target refuse the preview.

The run owns at most four previews, each limited to 32 files, 256 edits,
4 MiB of original/result text each and 12,000 output bytes (or the smaller live inline allowance). Oversized previews
are refused rather than truncated into applicable tokens. Tokens are scoped to
the run, session and workspace, and consumed before the first write attempt.
Only existing, direct workspace files are supported: resource operations,
symlink aliases, overlapping/ambiguous edits, commands, unresolved code actions
and confirmation annotations are refused. Server-initiated `workspace/applyEdit`
continues to be refused; there is no raw request or execute-command tool.

Apply evaluates `lsp_apply` through the ordinary permission engine for every
stored path, then checks every original digest before writing through the
Environment. Each write is read back, and successful edits are synced back to the server
so later refactors see the applied documents. On failure or cancellation, every attempted
file (including a possibly partial failed write) is restored from its exact
original text and read back, with explicit per-file results. Cancellation waits
for outstanding writes and restoration and retains the result in its exception
cause. Failed restoration is reported and tracked in the side-effect ledger;
it is never presented as atomic success. This is compensating rollback, without
filesystem transactions or protection against concurrent external writers.
Existing Docker/remote behavior stays unchanged; this local language-service
slice introduces no interpreter requirement inside workspace environments.
Diagnostics remain advisory; authorized candidate-bound checks establish
verification independently.

## Conventions

- **`.agent/` is the project home.** Custom tools, MCP servers, skills, agent
  profiles, and `AGENTS.md` memory are discovered there (`.garuda/` still works).
  All discovery goes through `config/agent_home.py` — do not re-derive paths.
- **Fail closed on anything security-shaped.** An unresolvable host, an
  unparseable address, an unclear verifier verdict: refuse. Several existing
  comments explain a specific fail-closed choice; keep that habit.
- **Agent HTTP diagnostics exclude source text.** Setup projects definition and
  prompt-inspection failures to fixed messages and registry-validated codes.
  Legacy warnings also use source-free messages. Detailed errors/warnings remain
  available through authorized local agent inspection.
- **Prompt attribution follows recorded executions.** Native run preparation
  snapshots the compiled agent identity and a fresh execution id; the actual
  outbound system-message measurement includes that binding. Dashboard grouping
  uses recorded bindings, including inner runs, and leaves historical unbound
  measurements unattributed. Current session metadata is not historical evidence.
  ACP adapters similarly record a sending execution id and the optional bound
  role definition passed through the common catalog factories. ACP measurements
  cover attempted host request text, while the external internal system prompt
  remains unknown. Both kinds use source-free metadata; their execution ids do
  not replace runtime handoff segments. Shared observability helpers snapshot the
  active neutral tenure only when it matches the sender, then validate the full
  recorded index/reference during projection. Missing or inconsistent references
  stay unassociated; a tenure without measurements has unknown prompt provenance.
  This metadata is observational evidence, not launch or ownership authority.
- **Session names do not confer ownership.** Shared capacity reservations are
  bound to process identity and epoch. Reusing a holder id cannot replace a
  live or unknown owner; exact live-owner retries are idempotent. Ordinary
  slots remain allocated after parent death until explicit matched release.
  Queue-bound slots stay protected until the coordinator durably releases them.
  Workspace lease acquisition also refuses an existing session id. Mutation
  requires the issuing store instance/process and complete retained owner,
  workspace and mode, not a copied epoch or an inspected record. Unknown creator
  identity refuses acquisition; forked and ambiguous handles refuse mutation.
  Ordinary workspace holders remain recorded after parent death/expiry without
  descendant-cleanup receipts. Read-only registration preserves those bindings;
  expired mutating holders continue to block new mutation. Recovery-facing
  inspection also includes expired/dead-parent holders, so session and project-key
  recovery refuse before changes while descendant cleanup is unproved. Borrowed capability
  creation/use revalidates the parent's complete issuing-store authority under
  the lease lock without renewal; copied flags cannot authorize released,
  missing, changed, unknown or fork-inherited parent bindings.
- **Ownership inspection is not authority (#376).** `core/ownership_read_model.py`
  joins one session's recorded owner liveness (as the row already derived it),
  retained workspace leases, queue entry or claim, capacity slots across runtime
  keys, recorded runtime children, pending approvals and quota recovery into the
  `ownership` field of `garuda sessions show --json` and `/api/sessions/<id>`.
  It takes no lock, writes nothing, probes no further process and never calls
  recovery. An unreadable lease, queue or capacity record makes reconciliation
  `unknown`; a lease retained by a live, unknown or quarantining owner, a
  quarantined or retained queue claim, or quota `blocked`/`uncertain` state
  makes it `blocked`. Only a dead owner with none of those is `eligible`, and
  then it names the existing `garuda runtime recover` path, which re-proves every
  prerequisite. A lease or ordinary capacity slot (flow-step slots
  `<flow>:<step>:<attempt>` included) still held by the session's own dead,
  unquarantined owner is listed under `path.releases`. Children are reported as recorded
  with an unknown process, and progress recorded after owner death never makes
  the owner alive.
- **Quarantine retains ownership through teardown.** The shared run guard
  stops renewal but retains its workspace lease and runtime reservation. Later
  release/finalizer calls cannot undo quarantine. A borrowed flow step also
  quarantines its parent and retains its own slot; revocation gives no cleanup
  authority. Ordinary reaped completion still releases normally. Quarantine is
  recorded on the lease and the ordinary slot (`quarantined: true`), so it
  survives the owner's exit.
- **A dead owner's ownership is reclaimed only on proof (#676, #703).** An
  owner stamps a lineage token (a hash of its pid and start identity) into
  `GARUDA_OWNER_LINEAGE` when it takes ownership. Every child launched from its
  environment inherits the token, and ACP's minimal child environment passes it
  on explicitly. `garuda runtime recover` (`recover(release_dead_owner=True)`)
  refuses while any lease owner is alive, unknown or quarantining. It then
  reaps the recorded children of the session and of its flow-step sessions.
  `LeaseStore.reclaim_dead` and `CapacityStore.reclaim_dead` remove a holder
  only under their lock and only when four things hold: the record is
  unchanged, the owner is confirmed dead by identity (and the group it led is
  empty), the holder is not quarantined, and no same-user process carries the
  token. Queue and loan slots stay with their coordinators. On Linux the scan
  reads `/proc`. On macOS (#1157) it reads one `ps -A -E -ww` snapshot under
  C/UTC for an owner with a `ps:` identity: same-user rows only, zombies
  skipped, a line that is not a row continues the previous row's command. It
  refuses when `ps` is missing or fails, when output starts with an
  unparseable line or lists a pid twice, when the owner's start time cannot
  be read, and when a live process shown as `(name)` did not start (nor a
  live ancestor below launchd) strictly before the owner's start second.
  Other platforms without `/proc`, and an identity recorded on the other
  kind of host, refuse; every refusal names the next step. A process that
  has wholly exited (a zombie or dead process whose every thread has exited)
  runs no code and is skipped (#731). A live same-user process whose
  environment is unreadable (non-dumpable) is ruled out only when it, or a
  live ancestor below init, started before the owner; otherwise the refusal
  names its pid. A child
  that scrubbed its environment, or a non-dumpable orphan adopted by an older
  subreaper, is outside the scan. A tmux pane and a docker or remote container
  run under the tmux server or the Docker daemon, outside the owner's tree and
  lineage, so each is recorded beside the leases before it starts
  (`workspace/executors.py`) and removed only after a clean stop. Lease reclaim
  also refuses while any record for the workspace remains whose executor is not
  proved gone: tmux must answer "can't find session" on the recorded socket (a
  silent socket counts only when no tmux server of the user runs at all), and
  docker must answer "no such object" from the recorded endpoint. The refusal
  says how to stop it (#730). Plain `recover()` (resume
  paths) still refuses on any retained lease, and acquisition never reclaims.
- **Queue ids bind admitted work.** Enqueue retries match the exact scope,
  user, harness, session and configuration digest of a waiting entry or claim.
  Exact retries preserve the durable sequence; conflicts refuse under the
  queue lock before any write.
  Dispatch-ready entries also match the scope formed from their declared user
  and harness. Enqueue and ticket creation both enforce this, so a scope alias
  cannot create another FIFO lane for the same pair. Preexisting mismatches
  refuse selection without rebinding or reserving capacity.
  Direct dispatch also checks full committed adoption; a failed release intent
  cannot resurrect an old claimant handle. Ordinary capacity activation checks
  adoption under its lock and after publication before granting launch authority,
  retaining the protected slot if adoption was revoked during publication.
  Ordinary reservations also remain counted after owner death: their records
  lack descendant cleanup evidence. Neither foreground callers nor queue
  selection delete them to admit replacement work. Explicit matched releases
  remain coordinator cleanup assertions; receipt-based recovery is separate work.
  Background admission resolves runtime aliases through the shared trusted
  catalog and queues under the canonical runtime id, retaining the original
  launch reference for downstream capability resolution. Shared setup resolves
  effective roles before admission and preserves default roles explicitly in
  launch arguments. Workers recheck the effective garuda.yaml digest before
  selection; background dynamic role fallback refuses until its runtime
  decision can be persisted. Explicit ACP role agent selections also bind the
  resolved definition digest at admission and recheck it at dispatch. Other
  referenced files and later configuration changes are outside this check.
  A worker verifies the lane, session and serialized launch digest before
  publishing identity or selecting work. Alias retargeting or changed launch
  arguments refuse without rebinding.
- **Recovered project usage uses committed aliases.** Recovery publishes a
  versioned source-free alias manifest bound to the committed local key epoch.
  The shared identity reader locks publication and refuses unfinished,
  mismatched or ambiguous evidence. Usage grouping merges only verified ids;
  ledger and export rows retain their original opaque ids and totals. Repeated
  recovery carries aliases only through projects verified in the current plan.
- **Queue mutations require claimant authority.** Heartbeat, release and
  workspace requeue compare the complete persisted process identity and epoch.
  Implicit mutations use only the claiming instance's retained owner in the
  claiming process; opening a store or forking does not grant that authority.
- **Queue inspection is read-only from construction onward.** `entries()` and
  `snapshot()` read the atomically published document without a writer lock,
  initialization, permission changes, migration publication or backup files.
  Historical records are projected in memory; unsupported records refuse.
- **Queue selection precedes activation.** Version 3 journals queue intent,
  protected shared-capacity reservation and selection commit. Only the successful
  claiming process can activate a fully bound ticket, after publishing activation
  in capacity version 2. Release fences captured adoption tickets in capacity
  before publishing claim removal, then removes the slot. The fence retains
  whether the reservation was activated.
  Dead owners permit reconciliation before activation; activated or ambiguous
  dispatch remains quarantined and is never automatically replayed.
- **Legacy queue work cannot supply admission authority.** Version 1 jobs lack
  user/session/configuration bindings and refuse mutation, even for dead owners.
  Empty records and fully bound, ordered version 2 waiters migrate after an
  exact durable source backup. Version 2 claims lack activation evidence and
  refuse migration. Nonempty capacity version 1 records lack reservation origin
  evidence and also refuse mutation; empty ones archive before upgrading.
  Ambiguous backups remain intact and refuse. Legacy queue ceilings are discarded.
- **Comments explain *why*, especially the non-obvious.** The codebase leans on
  this heavily — a fix whose reason isn't recorded gets re-broken.
- **Tests are per mechanism.** `tests/` mirrors the module under test; live
  Docker and Seatbelt checks are opt-in so CI stays deterministic.

## Bounded workspace text inspection

`workspace/text_reads.py` defines the optional `BoundedTextEnvironment` capability
and immutable `TextPage` result. Local reads resolve through the ordinary path
policy and settle their worker thread before propagating cancellation; sandbox
reads additionally keep the existing real-path check. Docker/remote adapters
explicitly refuse this capability. The file tool may use their legacy whole-file
read only when bounded I/O was not required. Unknown totals are never inferred
from a displayed page. See [bounded inspection](use-cases/automate.md#read-a-bounded-file-page-or-tail)
for encoding, scan/output limits and supported backends.
